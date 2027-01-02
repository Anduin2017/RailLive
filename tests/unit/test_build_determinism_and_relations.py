"""Regression tests for deterministic snapshot builds, parallel relations, and HTTP hardening."""
from contextlib import closing
import gzip
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))
from prepare import prepare


def _write_synthetic_snapshot_inputs(snapshot: Path) -> None:
    data = snapshot / 'data'
    poi_dir = data / 'cnrail-source/poi'
    feat_dir = data / 'cnrail-source/feature'
    tiles_dir = snapshot / 'map/tiles/8/213'
    for folder in (poi_dir, feat_dir, tiles_dir, snapshot / 'space-time'):
        folder.mkdir(parents=True, exist_ok=True)

    # 3 stations along a straight ~100 km corridor (A -> B -> C).
    stations = [
        ('AAA', '甲站', 31.00000, 120.00000, '00000000000000000000000000000001'),
        ('BBB', '乙站', 31.00000, 120.50000, '00000000000000000000000000000002'),
        ('CCC', '丙站', 31.00000, 121.00000, '00000000000000000000000000000003'),
    ]

    stops_csv = ['stop_id,stop_name,stop_lat,stop_lon']
    coords_csv = ['station_name,lon,lat']
    for code, name, lat, lon, kid in stations:
        stops_csv.append(f'{code},{name},{lat:.5f},{lon:.5f}')
        coords_csv.append(f'{name},{lon:.5f},{lat:.5f}')
        (poi_dir / f'{kid}.json').write_text(
            json.dumps({
                'kid': kid,
                'name': name,
                'exd': [{'view': 'station', 'data': {'name': name, 'tele_code': code, 'connection': []}}],
            }, ensure_ascii=False),
            encoding='utf-8',
        )

    coords_bytes = ('\n'.join(coords_csv) + '\n').encode('utf-8')
    (data / 'gtfs-coordinates.csv').write_bytes(coords_bytes)
    (data / 'gtfs-release.json').write_text(json.dumps({'tag_name': 'gtfs-test-20270102'}), encoding='utf-8')
    (data / 'gtfs-coordinates.reference.json').write_text(
        json.dumps({'tag': 'gtfs-test-20270102', 'sha256': hashlib.sha256(coords_bytes).hexdigest()}),
        encoding='utf-8',
    )
    (data / 'cnrail-source/collection-report.json').write_text(
        json.dumps({'state': 'completed', 'status': 'completed', 'discovery': True, 'discovered': 3, 'errors': {}}),
        encoding='utf-8',
    )
    (data / 'cnrail-source/discovered-ids.json').write_text(
        json.dumps([['poi', kid] for *_, kid in stations]),
        encoding='utf-8',
    )
    (data / 'lines.json').write_text(json.dumps({}), encoding='utf-8')
    (data / 'line-facts.json').write_text(json.dumps({}), encoding='utf-8')
    (data / 'cnrail-lines.json').write_text(json.dumps({}), encoding='utf-8')
    (data / 'osm-rail.json').write_text(
        json.dumps({'version': 'test', 'filename': 'test.ndjson.xz', 'sha256': '0' * 64}),
        encoding='utf-8',
    )

    (snapshot / 'map/coverage.json').write_text(json.dumps({'dataset': 'test-20270102'}), encoding='utf-8')
    (snapshot / 'map/rail-detail.geojson').write_text(
        json.dumps({'type': 'FeatureCollection', 'features': []}),
        encoding='utf-8',
    )
    (snapshot / 'map/rail-extra-points.json').write_text(json.dumps({}), encoding='utf-8')

    # 6 mapped trips (2 shapes) + 1 unmapped trip (G999) eligible for infer_routes donor recovery.
    trips_csv = ['trip_id,trip_short_name,service_id,shape_id']
    stop_times_csv = ['trip_id,stop_id,stop_sequence,arrival_time,departure_time']
    for idx in range(1, 7):
        tid = f'T{idx:03d}'
        num = f'G{100 + idx}'
        shape_id = 'S_AB' if idx % 2 else 'S_BC'
        trips_csv.append(f'{tid},{num},SVC1,{shape_id}')
        base_h = 7 + idx
        stop_times_csv.append(f'{tid},AAA,1,{base_h:02d}:00:00,{base_h:02d}:00:00')
        stop_times_csv.append(f'{tid},BBB,2,{base_h:02d}:20:00,{base_h:02d}:22:00')
        stop_times_csv.append(f'{tid},CCC,3,{base_h:02d}:42:00,{base_h:02d}:42:00')

    # Unmapped trip with empty shape_id so infer_routes must run serially after scheduled profiles.
    trips_csv.append('T999,G999,SVC1,')
    stop_times_csv.append('T999,AAA,1,15:00:00,15:00:00')
    stop_times_csv.append('T999,BBB,2,15:20:00,15:22:00')
    stop_times_csv.append('T999,CCC,3,15:42:00,15:42:00')

    shapes_csv = ['shape_id,shape_pt_sequence,shape_pt_lat,shape_pt_lon']
    for sid in ('S_AB', 'S_BC'):
        for seq, lon in enumerate((120.0, 120.25, 120.5, 120.75, 121.0), 1):
            shapes_csv.append(f'{sid},{seq},31.00000,{lon:.5f}')

    with zipfile.ZipFile(data / 'output_gtfs.zip', 'w') as archive:
        archive.writestr('stops.txt', '\n'.join(stops_csv) + '\n')
        archive.writestr('trips.txt', '\n'.join(trips_csv) + '\n')
        archive.writestr('stop_times.txt', '\n'.join(stop_times_csv) + '\n')
        archive.writestr('calendar_dates.txt', 'service_id,date,exception_type\nSVC1,20270102,1\n')
        archive.writestr('shapes.txt', '\n'.join(shapes_csv) + '\n')
        archive.writestr('translations.txt', 'table_name,field_name,language,record_id,translation\n')
        archive.writestr(
            'feed_info.txt',
            'feed_publisher_name,feed_publisher_url,feed_lang,feed_start_date,feed_end_date,feed_version\n'
            'Test,https://example.org,zh,20270102,20270131,20270102\n',
        )


def _run_pipeline(app: Path, *, workers: int, batch_size: int = 2) -> None:
    env = dict(
        os.environ,
        PYTHONHASHSEED='0',
        RAILLIVE_RELATIONS_WORKERS=str(workers),
        RAILLIVE_RELATIONS_BATCH_SIZE=str(batch_size),
    )
    for stage in (
        'import_gtfs.py',
        'index_rail_map.py',
        'build_cnrail.py',
        'audit_cnrail.py',
        'build_relations.py',
        'region_live.py',
    ):
        subprocess.run([sys.executable, str(app / stage)], check=True, env=env, capture_output=True, text=True)


class BuildDeterminismAndRelationsTest(unittest.TestCase):
    def test_deterministic_artifacts_across_mtime_shift_and_parallel_relations_parity(self):
        with TemporaryDirectory() as scratch:
            base = Path(scratch)
            snap_a, app_a = base / 'snap_a', base / 'app_a'
            snap_b, app_b = base / 'snap_b', base / 'app_b'
            _write_synthetic_snapshot_inputs(snap_a)
            _write_synthetic_snapshot_inputs(snap_b)
            prepare(app_a, snap_a)
            prepare(app_b, snap_b)

            _run_pipeline(app_a, workers=1, batch_size=2)

            # Mutate every cnrail-source file's mtime and cross a full wall-clock second boundary.
            future = time.time() + 7200
            for path in (snap_b / 'data/cnrail-source').rglob('*.json'):
                os.utime(path, (future, future))
            time.sleep(1.1)

            _run_pipeline(app_b, workers=4, batch_size=2)

            # 1. cnrail-graph.json.gz must be 100% byte-identical with mtime=0 and no FNAME flag.
            gz_a = (snap_a / 'data/cnrail-graph.json.gz').read_bytes()
            gz_b = (snap_b / 'data/cnrail-graph.json.gz').read_bytes()
            self.assertEqual(gz_a[:3], b'\x1f\x8b\x08')
            self.assertEqual(gz_a[3] & 0x08, 0, 'cnrail-graph.json.gz must not embed .building filename')
            self.assertEqual(gz_a[4:8], b'\x00\x00\x00\x00', 'cnrail-graph.json.gz must set gzip mtime=0')
            self.assertEqual(
                hashlib.sha256(gz_a).hexdigest(),
                hashlib.sha256(gz_b).hexdigest(),
                'cnrail-graph.json.gz bytes must stay identical across mtime shifts and wall-clock time',
            )
            graph_doc = json.loads(gzip.decompress(gz_a))
            self.assertNotIn('firstRetrieved', graph_doc['collection'])
            self.assertNotIn('lastRetrieved', graph_doc['collection'])
            for key, rec in graph_doc['provenance'].items():
                self.assertEqual(rec[0], 0, f'volatile st_mtime leaked into provenance[{key}]')
                self.assertEqual(len(rec[1]), 64)

            # 2. trains.sqlite must be 100% byte-identical with mtime=0 shape blobs.
            db_a = (snap_a / 'data/trains.sqlite').read_bytes()
            db_b = (snap_b / 'data/trains.sqlite').read_bytes()
            self.assertEqual(
                hashlib.sha256(db_a).hexdigest(),
                hashlib.sha256(db_b).hexdigest(),
                'trains.sqlite must be deterministic across separate builds',
            )
            with closing(sqlite3.connect(snap_a / 'data/trains.sqlite')) as db:
                for (blob,) in db.execute('SELECT path FROM shapes'):
                    self.assertEqual(blob[4:8], b'\x00\x00\x00\x00', 'shape blob must use gzip mtime=0')

            # 3. relations.sqlite (workers=1 vs workers=4) must match row-for-row including serial infer_routes.
            with closing(sqlite3.connect(snap_a / 'data/relations.sqlite')) as ra, closing(
                sqlite3.connect(snap_b / 'data/relations.sqlite')
            ) as rb:
                sig_a = ra.execute('SELECT signature FROM meta').fetchone()[0]
                sig_b = rb.execute('SELECT signature FROM meta').fetchone()[0]
                self.assertEqual(sig_a, sig_b)
                for table in ('blocks', 'leg_metrics', 'profiles', 'inferred'):
                    rows_a = ra.execute(f'SELECT * FROM {table}').fetchall()
                    rows_b = rb.execute(f'SELECT * FROM {table}').fetchall()
                    self.assertEqual(rows_a, rows_b, f'Mismatch in relations.{table} between workers=1 and workers=4')
                self.assertEqual(ra.execute('SELECT count(*) FROM profiles').fetchone()[0], 7)
                self.assertEqual(ra.execute('SELECT count(*) FROM inferred').fetchone()[0], 1)

            # 4. region.sqlite reg_sig and osm_routing.compute_cache_key() must match identically.
            with closing(sqlite3.connect(snap_a / 'data/region.sqlite')) as rga, closing(
                sqlite3.connect(snap_b / 'data/region.sqlite')
            ) as rgb:
                reg_a = rga.execute('SELECT signature FROM meta').fetchone()[0]
                reg_b = rgb.execute('SELECT signature FROM meta').fetchone()[0]
                self.assertEqual(reg_a, sig_a)
                self.assertEqual(reg_b, sig_b)

            key_cmd = (
                'import sys; from pathlib import Path; '
                'sys.path.insert(0, sys.argv[1]); '
                'from osm_routing.pipeline import compute_cache_key; '
                'rel, key = compute_cache_key(Path(sys.argv[1])/"data/osm-rail.json", '
                'Path(sys.argv[1])/"data/relations.sqlite", Path(sys.argv[1])/"data/region.sqlite"); '
                'print(rel, key)'
            )
            out_a = subprocess.run([sys.executable, '-c', key_cmd, str(app_a)], check=True, capture_output=True, text=True).stdout.strip()
            out_b = subprocess.run([sys.executable, '-c', key_cmd, str(app_b)], check=True, capture_output=True, text=True).stdout.strip()
            self.assertEqual(out_a, out_b, 'osm_routing cache key drifted across identical builds')

            # 5. Live HTTP verification: Handler must serve public/ (including LICENSE & THIRD_PARTY.md),
            #    hide backend/data files (server.py, trains.sqlite -> 404), and attach security headers.
            http_check = r"""
import http.client
from http.server import ThreadingHTTPServer
import sys
import threading

sys.path.insert(0, sys.argv[1])
from server import Handler

srv = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
port = srv.server_address[1]
t = threading.Thread(target=srv.serve_forever, daemon=True)
t.start()
try:
    def fetch(path):
        conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
        conn.request('GET', path)
        resp = conn.getresponse()
        body = resp.read()
        headers = {k.lower(): v for k, v in resp.getheaders()}
        conn.close()
        return resp.status, headers, body

    for path in ('/LICENSE', '/THIRD_PARTY.md', '/licenses/CC-BY-SA-4.0.txt', '/api/info'):
        st, hdrs, body = fetch(path)
        assert st == 200, f'Expected 200 for {path}, got {st}'
        assert hdrs.get('x-content-type-options') == 'nosniff', f'Missing nosniff on {path}: {hdrs}'
        assert hdrs.get('referrer-policy') == 'strict-origin-when-cross-origin', f'Bad Referrer-Policy on {path}: {hdrs}'
        assert hdrs.get('x-frame-options') == 'SAMEORIGIN', f'Missing X-Frame-Options on {path}: {hdrs}'
        if path == '/THIRD_PARTY.md':
            text = body.decode('utf-8')
            assert 'vendor/mapbox-gl-LICENSE.txt' in text and 'web/vendor/' not in text

    for forbidden in ('/server.py', '/serve.py', '/data/trains.sqlite', '/data/relations.sqlite'):
        st, hdrs, _ = fetch(forbidden)
        assert st == 404, f'Expected 404 for {forbidden}, got {st}'
        assert hdrs.get('x-content-type-options') == 'nosniff'
finally:
    srv.shutdown()
    srv.server_close()
print('HTTP_OK')
"""
            http_res = subprocess.run(
                [sys.executable, '-c', http_check, str(app_a)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(http_res.returncode, 0, f'HTTP hardening check failed:\n{http_res.stderr}\n{http_res.stdout}')
            self.assertEqual(http_res.stdout.strip(), 'HTTP_OK')


if __name__ == '__main__':
    unittest.main()
