"""Build the versioned, offline indexes for same-direction train comparisons."""
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import subprocess
import zlib

ROOT = Path(__file__).resolve().parent
DB = ROOT / 'data/trains.sqlite'
PROFILE_BATCH_SIZE = 250


def pack(value):
    return zlib.compress(json.dumps(value,separators=(',',':')).encode(),1)


def _resolve_workers(workers=None):
    if workers is None:
        env_val = os.environ.get('RAILLIVE_RELATIONS_WORKERS', '').strip()
        workers = int(env_val) if env_val else (os.cpu_count() or 1)
    return max(1, min(8, int(workers)))


def _resolve_batch_size(batch_size=None):
    if batch_size is None:
        env_val = os.environ.get('RAILLIVE_RELATIONS_BATCH_SIZE', '').strip()
        batch_size = int(env_val) if env_val else PROFILE_BATCH_SIZE
    return max(1, int(batch_size))


def _profile_batch(args):
    script_path, trips, payload_lines = args
    proc = subprocess.run(
        ['node', script_path],
        input='\n'.join(payload_lines) + '\n',
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f'trajectory build failed ({proc.returncode}): {proc.stderr.strip()}')
    output_lines = proc.stdout.splitlines()
    if len(output_lines) != len(trips):
        raise RuntimeError(
            f'trajectory build output mismatch: expected {len(trips)} lines, got {len(output_lines)}'
        )
    results = []
    for trip, raw in zip(trips, output_lines):
        knots, anchors, metrics = json.loads(raw)
        results.append((trip, pack(knots), pack(anchors), metrics))
    return results


def _write_profile_batch(out, batch_results):
    for trip, packed_knots, packed_anchors, metrics in batch_results:
        out.executemany('INSERT INTO leg_metrics VALUES(?,?,?,?)', ((trip, *leg) for leg in metrics))
        out.execute('INSERT INTO profiles VALUES(?,?,?)', (trip, packed_knots, packed_anchors))


def _profile_scheduled_trips(src, out, script_path, workers, batch_size=None):
    """Profile all trips with direct shapes in parallel, writing rows strictly in t.id order."""
    from server import load_trip_stops, motion_lines

    node_workers = _resolve_workers(workers)
    limit = _resolve_batch_size(batch_size)
    batch_trips = []
    batch_lines = []
    seen = 0
    written = 0
    next_log = 0

    def iter_batches():
        nonlocal batch_trips, batch_lines, seen
        query = 'SELECT t.id,number,path FROM trips t JOIN shapes ON shapes.id=t.shape ORDER BY t.id'
        for trip, number, blob in src.execute(query):
            seen += 1
            geometry = json.loads(gzip.decompress(blob))
            stops, _ = load_trip_stops(src, trip, number)
            if len(geometry) < 2 or len(stops) < 2:
                continue
            record = dict(
                number=number,
                geometry=geometry,
                inferredLegs=None,
                stops=stops,
                motionLines=motion_lines(src, trip),
            )
            batch_trips.append(trip)
            batch_lines.append(json.dumps(record, separators=(',', ':')))
            if len(batch_trips) >= limit:
                yield (script_path, batch_trips, batch_lines)
                batch_trips, batch_lines = [], []
        if batch_trips:
            yield (script_path, batch_trips, batch_lines)

    if node_workers == 1:
        for batch in iter_batches():
            res = _profile_batch(batch)
            _write_profile_batch(out, res)
            written += len(res)
            if written >= next_log:
                print('profiles', written, flush=True)
                next_log = ((written // 2000) + 1) * 2000
        return

    max_in_flight = node_workers * 2
    pending = deque()
    with ProcessPoolExecutor(max_workers=node_workers) as executor:
        for batch in iter_batches():
            pending.append(executor.submit(_profile_batch, batch))
            if len(pending) >= max_in_flight:
                res = pending.popleft().result()
                _write_profile_batch(out, res)
                written += len(res)
                if written >= next_log:
                    print('profiles', written, flush=True)
                    next_log = ((written // 2000) + 1) * 2000
        while pending:
            res = pending.popleft().result()
            _write_profile_batch(out, res)
            written += len(res)
            if written >= next_log:
                print('profiles', written, flush=True)
                next_log = ((written // 2000) + 1) * 2000


def _profile_inferred_trips(src, out, script_path):
    """Run infer_routes serially after scheduled profiles are persisted in out."""
    from infer_routes import infer_routes
    from server import load_trip_stops, motion_lines

    worker = subprocess.Popen(
        ['node', script_path],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        for trip, number, geometry, legs in infer_routes(src, out):
            out.execute('INSERT INTO inferred VALUES(?,?,?)', (trip, pack(geometry), pack(legs)))
            stops, _ = load_trip_stops(src, trip, number)
            if len(geometry) < 2 or len(stops) < 2:
                continue
            record = dict(
                number=number,
                geometry=geometry,
                inferredLegs=legs,
                stops=stops,
                motionLines=motion_lines(src, trip),
            )
            worker.stdin.write(json.dumps(record, separators=(',', ':')) + '\n')
            worker.stdin.flush()
            raw = worker.stdout.readline()
            if not raw:
                raise RuntimeError('trajectory build failed')
            knots, anchors, metrics = json.loads(raw)
            out.executemany('INSERT INTO leg_metrics VALUES(?,?,?,?)', ((trip, *leg) for leg in metrics))
            out.execute('INSERT INTO profiles VALUES(?,?,?)', (trip, pack(knots), pack(anchors)))
        worker.stdin.close()
        if worker.wait():
            raise RuntimeError('trajectory build failed')
    finally:
        worker.kill()
        worker.wait()


def fingerprint():
    h=hashlib.sha256()
    for path in [DB, ROOT/'data/cnrail-graph.json.gz', ROOT/'data/line-facts.json', ROOT/'server.py',
                 ROOT/'catalog.py', ROOT/'train-motion.js', ROOT/'geo.js', ROOT/'relation-profile.cjs', ROOT/'infer_routes.py',
                 ROOT/'departure_paths.py', ROOT/'departure_fallbacks.py', ROOT/'corridor_paths.py', ROOT/'shape_excursions.py',
                 ROOT/'train_classes.py', ROOT/'index_rail_map.py', Path(__file__)]:
        h.update(hashlib.sha256(path.read_bytes()).digest())
    # Donor eligibility also depends on the track classes in the source tiles.
    tiles = ROOT/'map/tiles/8'
    for tile in sorted(tiles.glob('*/*.pbf')):
        h.update(tile.relative_to(tiles).as_posix().encode() + b'\0')
        h.update(hashlib.sha256(tile.read_bytes()).digest())
    return h.hexdigest()


def main(workers=None):
    target=DB.with_name('relations.sqlite')
    tmp=target.with_suffix('.building')
    tmp.unlink(missing_ok=True)
    with closing(sqlite3.connect(DB)) as src, closing(sqlite3.connect(tmp)) as out:
        src.row_factory=sqlite3.Row
        out.executescript("""
          CREATE TABLE meta(signature TEXT);
          CREATE TABLE inferred(trip TEXT PRIMARY KEY, path BLOB, legs BLOB);
          CREATE TABLE blocks(shape TEXT, block INTEGER, start REAL, end REAL);
          CREATE TABLE leg_metrics(trip TEXT, seq INTEGER, metres REAL, peak_kmh REAL, PRIMARY KEY(trip,seq));
          CREATE TABLE profiles(trip TEXT PRIMARY KEY, knots BLOB, anchors BLOB);
        """)
        def geometries():
            for row in src.execute('SELECT id,path FROM shapes ORDER BY id'):
                yield row[0],[tuple(p) for p in json.loads(gzip.decompress(row[1]))]
        # Split at graph junctions and shape endpoints. A block ID describes the
        # entire ordered vertex sequence, so opposite tracks/directions cannot match.
        vertices={}
        neighbors={}
        ends=set()
        def ids(points):
            return [vertices.setdefault(p,len(vertices)) for p in points]
        for _,points in geometries():
            path=ids(points)
            if not path: continue
            ends.update((path[0],path[-1]))
            for a,b in zip(path,path[1:]):
                neighbors.setdefault(a,set()).add(b)
                neighbors.setdefault(b,set()).add(a)
        ends.update(k for k,v in neighbors.items() if len(v)!=2)
        blocks={}
        for shape,points in geometries():
            path=ids(points); start=0; distance=last=0
            for i,((x,y),(u,v)) in enumerate(zip(points,points[1:]),1):
                distance+=math.pi*6371008.8/180*math.hypot((u-x)*math.cos((v+y)*math.pi/360),v-y)
                if path[i] in ends or (i+1<len(path) and path[i+1]==path[i-1]):
                    block=tuple(path[start:i+1])
                    key=blocks.setdefault(block,len(blocks))
                    out.execute("INSERT INTO blocks VALUES(?,?,?,?)",(shape,key,last,distance))
                    start=i; last=distance
        out.execute('CREATE INDEX by_shape ON blocks(shape,start)')
        out.execute('CREATE INDEX by_block ON blocks(block)')
        out.commit()
        print('Indexed directed track blocks',len(blocks),flush=True)
        script_path = str(ROOT/'relation-profile.cjs')
        _profile_scheduled_trips(src, out, script_path, workers)
        _profile_inferred_trips(src, out, script_path)
        out.execute('INSERT INTO meta VALUES(?)',(fingerprint(),)); out.commit()
    tmp.replace(target)


if __name__=='__main__': main()
