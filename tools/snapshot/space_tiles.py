"""Compile rail motion into date-independent five-minute static tiles."""
import argparse
from bisect import bisect_left, bisect_right
from collections import defaultdict
from contextlib import closing
from datetime import date
from functools import lru_cache
import gzip
import hashlib
import json
import math
from pathlib import Path
import sqlite3
from array import array
import sys
from tempfile import TemporaryDirectory
import time

from departure_paths import geographic
from line_live import departure_anchors, indexed_profile, label_stops
from osm_route_tracks import OSM_ROUTES, flags_for_range, has_trip_route, load_display_route, load_shape_route
from region_live import INDEX, DAY, WINDOW, board_windows, slice_window, station_locations, timetable, trip_number_changes, shape_path, unpack
from train_relations import inferred_route

ROOT = Path(__file__).resolve().parent
DELTA = (118, 29, 123, 33)


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode()


def write_gzip(path, value):
    path.write_bytes(gzip.compress(encode(value), compresslevel=6, mtime=0))


def _is_reversal_at_join(coords, a0, a1, b0, b1):
    """Detect >104 deg U-turn reversals at a shared span boundary vertex."""
    px, py = coords[a1]
    cos_lat = max(0.15, math.cos(math.radians(py)))
    in_pt = None
    for k in range(a1 - 1, a0 - 1, -1):
        if coords[k][0] != px or coords[k][1] != py:
            in_pt = coords[k]
            break
    out_pt = None
    for k in range(b0 + 1, b1 + 1):
        if coords[k][0] != px or coords[k][1] != py:
            out_pt = coords[k]
            break
    if in_pt is None or out_pt is None:
        return False
    ix, iy = (px - in_pt[0]) * cos_lat, py - in_pt[1]
    ox, oy = (out_pt[0] - px) * cos_lat, out_pt[1] - py
    il, ol = math.hypot(ix, iy), math.hypot(ox, oy)
    return il > 1e-10 and ol > 1e-10 and (ix * ox + iy * oy) / (il * ol) < -0.25


def _continuous_runs(coords, spans=None, inferred_legs=None):
    """Merge consecutive vertex spans into maximal continuous, non-reversing runs."""
    n = len(coords)
    if n < 2:
        return []
    raw = []
    if spans:
        for s in spans:
            if not s:
                continue
            i0, i1 = max(0, int(s[0])), min(n - 1, int(s[1]))
            if i1 > i0:
                raw.append((i0, i1))
    elif inferred_legs is not None:
        for leg in inferred_legs:
            if not leg:
                continue
            i0, i1 = max(0, int(leg[0])), min(n - 1, int(leg[1]))
            if i1 > i0:
                raw.append((i0, i1))
    else:
        raw.append((0, n - 1))
    if not raw:
        return [(0, n - 1)]
    runs = []
    for i0, i1 in raw:
        if runs and runs[-1][1] == i0 and not _is_reversal_at_join(coords, runs[-1][0], runs[-1][1], i0, i1):
            runs[-1] = (runs[-1][0], i1)
        else:
            runs.append((i0, i1))
    return runs


def _slice_refs(blocks, first_idx, last_idx):
    """Select all compiled geometry blocks overlapping vertex range [first_idx, last_idx]."""
    starts, ends, refs_all = blocks
    if not refs_all:
        return []
    lo = bisect_right(ends, first_idx)
    hi = bisect_left(starts, last_idx)
    if lo < hi:
        return refs_all[lo:hi]
    idx = min(len(refs_all) - 1, max(0, bisect_left(ends, first_idx)))
    return refs_all[idx:idx + 1]


def _endpoint_pose(ds, blocks, spans, at, lookback=240.0, lookahead=60.0):
    """Build a compact [at, refs, flags] pose for origin/terminal high-zoom platform dwell."""
    if at is None or not ds:
        return None
    lo_d = max(ds[0], at - lookback)
    hi_d = min(ds[-1], at + lookahead)
    i0 = max(0, bisect_right(ds, lo_d) - 1)
    i1 = min(len(ds) - 1, bisect_left(ds, hi_d) + 1)
    refs = _slice_refs(blocks, i0, max(i0, i1))
    if not refs:
        return None
    flags = flags_for_range(spans, lo_d, hi_d) if spans else 0
    return [round(float(at), 2), refs, flags]


class Compiler:
    def __init__(self, directory, db, step, bounds):
        self.directory, self.db, self.step, self.bounds = directory, db, step, bounds
        self.blocks = []
        self.block_ids = {}
        self.used = defaultdict(set)
        db.execute('CREATE TABLE rows(cell TEXT,slot INTEGER,row BLOB)')

    def cells(self, box):
        w,s,e,n = box
        if self.bounds:
            x,y,u,v = self.bounds
            w,s,e,n=max(w,x),max(s,y),min(e,u),min(n,v)
            if w>e or s>n: return
        for x in range(math.floor(w/self.step), math.floor(e/self.step)+1):
            for y in range(math.floor(s/self.step), math.floor(n/self.step)+1):
                yield f'{x}_{y}'

    def axis(self, distances, coords, spans=None, inferred_legs=None):
        # Consecutive chunks within the same continuous run share their boundary vertex.
        # Disjoint span breaks and station reversals always start a fresh block so
        # no phantom cross-station or cross-gap edge is ever emitted.
        refs = []
        starts = []
        ends = []
        for run_start, run_end in _continuous_runs(coords, spans, inferred_legs):
            i = run_start
            for j in range(run_start + 1, run_end + 1):
                x, y = coords[j]
                # Use a geographic landmark to cut identical stretches consistently
                # even when different trips enter the stretch at different offsets.
                landmark = (round(x * 1e5) * 73856093 ^ round(y * 1e5) * 19349663) % 29 == 0
                if not landmark and j - i < 96 and j < run_end:
                    continue
                base = distances[i]
                block = tuple(
                    (round((d - base) * 100), round(p[0] * 1e7), round(p[1] * 1e7))
                    for d, p in zip(distances[i:j + 1], coords[i:j + 1])
                )
                key = self.block_ids.get(block)
                if key is None:
                    key = len(self.blocks)
                    self.block_ids[block] = key
                    self.blocks.append(block)
                refs.append((key, round(base, 2)))
                starts.append(i)
                ends.append(j)
                i = j
        return starts, ends, refs

    def row(self, cells, t, record, refs=()):
        data=encode(record)
        for cell in cells:
            self.db.execute('INSERT INTO rows VALUES(?,?,?)',(cell,t%DAY//WINDOW,data))
            self.used[cell].update(key for key,_ in refs)

    def finish(self):
        self.db.execute('CREATE INDEX bycell ON rows(cell,slot)')
        occupancy={}
        homes=[-1]*len(self.blocks)
        groups=defaultdict(list)
        for key in sorted(set().union(*self.used.values())):
            block=self.blocks[key]
            _,x,y=block[len(block)//2]
            home=math.floor(x/(1e7*self.step))*1024+math.floor(y/(1e7*self.step))
            homes[key]=home
            groups[home].append(key)
        geometry=self.directory/'g'
        geometry.mkdir()
        for home,keys in groups.items():
            vertices={}
            blocks={}
            for key in keys:
                block=[]
                for distance,x,y in self.blocks[key]:
                    idx=vertices.setdefault((x,y),len(vertices))
                    block.extend((idx,distance))
                blocks[key]=block
            # Shared geographic packs can be mapped directly by the browser.
            packed=array('i',[len(vertices)])
            for xy in vertices: packed.extend(xy)
            for key,block in blocks.items():
                packed.extend((key,len(block)))
                packed.extend(block)
            if packed.itemsize!=4: raise RuntimeError('32-bit integer arrays required')
            if sys.byteorder!='little': packed.byteswap()
            (geometry/f'{home}.gz').write_bytes(gzip.compress(packed.tobytes(),compresslevel=6,mtime=0))
        for cell in sorted(self.used):
            folder=self.directory/cell
            folder.mkdir()
            slots=[]; records=[]
            for slot,data in self.db.execute('SELECT slot,row FROM rows WHERE cell=? ORDER BY slot',(cell,)):
                if not slots or slots[-1]!=slot:
                    if records: write_gzip(folder/f'{slots[-1]}.gz',records)
                    slots.append(slot)
                    records=[]
                records.append(json.loads(data))
            if records: write_gzip(folder/f'{slots[-1]}.gz',records)
            bits=sum(1<<slot for slot in slots)
            occupancy[cell]=bits.to_bytes(36,'little').hex()
        return occupancy, homes


def build(output,step,bounds):
    start=time.monotonic()
    output.mkdir(parents=True,exist_ok=True)
    runs,calendar,names=timetable()
    locations=station_locations()
    @lru_cache(maxsize=1)
    def version():
        h=hashlib.sha256()
        inputs = ['data/relations.sqlite','data/trains.sqlite','data/cnrail-graph.json.gz',
                  'space_tiles.py','region_live.py','line_live.py','departure_paths.py',
                  'train_classes.py','railway_graph.py','train_relations.py','osm_route_tracks.py']
        if OSM_ROUTES.is_file():
            inputs.append('data/osm-routes.sqlite')
        osm_pkg = ROOT / 'osm_routing'
        extra_pkg = sorted(osm_pkg.glob('*.py')) if osm_pkg.is_dir() else []
        for f in (INDEX, *(ROOT/name for name in inputs), *extra_pkg):
            with f.open('rb') as stream: h.update(hashlib.file_digest(stream,'sha256').digest())
        h.update(encode([step,bounds]))
        return h.hexdigest()[:20]
    with TemporaryDirectory(dir=output) as temp, closing(sqlite3.connect(INDEX)) as source, closing(sqlite3.connect('')) as scratch:
        folder=Path(temp)/version()
        folder.mkdir()
        compiler=Compiler(folder,scratch,step,bounds)
        # Read the spatial index in trip order, keeping the current geometry hot.
        sql='SELECT trip,offset,bucket,west,south,east,north FROM windows ORDER BY trip,offset,bucket'
        from itertools import groupby
        @lru_cache(maxsize=32)
        def indexed_axis(route_key, fallback_shape):
            routed=load_shape_route(route_key)
            if routed:
                ds,coords,spans,*_=routed
                return ds,coords,spans,compiler.axis(ds,coords,spans=spans)
            ds,coords=shape_path(fallback_shape)
            inferred=inferred_route(fallback_shape.split(':',1)[1])[1] if fallback_shape.startswith('inferred:') else None
            return ds,coords,None,compiler.axis(ds,coords,inferred_legs=inferred)
        origin_poses={}
        terminal_poses={}
        for trip,rows in groupby(source.execute(sql),lambda row:row[0]):
            num,service,shape,stops=runs[trip]
            axis=None
            for _,offset,bucket,w,s,e,n in rows:
                cells=list(compiler.cells((w-.04,s-.025,e+.04,n+.025)))
                if not cells: continue
                if axis is None:
                    route_key=f'trip:{trip}' if has_trip_route(trip) else shape
                    axis=indexed_axis(route_key, shape)
                    curve,times,anchors=indexed_profile(trip)
                    places={dep:locations[code] for code,_,dep in stops}
                    ds,coords,spans,blocks=axis
                    if anchors:
                        if anchors[0] is not None:
                            pose=_endpoint_pose(ds,blocks,spans,anchors[0])
                            if pose is not None: origin_poses[trip]=pose
                        if anchors[-1] is not None:
                            pose=_endpoint_pose(ds,blocks,spans,anchors[-1])
                            if pose is not None: terminal_poses[trip]=pose
                ds,coords,spans,blocks=axis
                t=bucket+offset*DAY
                samples,first,last=slice_window(curve,times,ds,coords,t)
                valid_at=[at for _,at in samples if at is not None]
                flags=flags_for_range(spans,min(valid_at),max(valid_at)) if spans and valid_at else 0
                first=max(0,bisect_right(ds,ds[first]-90000)-1)
                if valid_at:
                    last=max(last,min(len(ds),bisect_left(ds,max(valid_at)+200)+2))
                refs=_slice_refs(blocks,first,last-1)
                deps=departure_anchors(stops,anchors,t,t+WINDOW)
                for dep in deps: dep.extend(places[dep[0]])
                labels=label_stops(stops,names,t,t+WINDOW,anchors)
                calls=[[names[c],a,b,c,*locations[c]] for c,a,b in stops[1:-1] if a<t+WINDOW and b>t and b>a]
                rec=[0,trip,offset,samples,refs,deps,labels['arrivals'],calls]
                if flags: rec.append(flags)
                compiler.row(cells,t,rec,refs)

        sql="""SELECT w.trip,w.seq,w.bucket,w.offset,w.west,w.south,w.east,w.north
                 FROM display_windows w ORDER BY w.trip,w.seq,w.offset,w.bucket"""
        for (trip,seq),rows in groupby(source.execute(sql),lambda r:r[:2]):
            blocks=None
            spans=None
            for _,_,bucket,offset,w,s,e,n in rows:
                cells=list(compiler.cells((w,s,e,n)))
                if not cells: continue
                if blocks is None:
                    dep,arr,kind,blob=source.execute('SELECT start,end,kind,path FROM display_legs WHERE trip=? AND seq=?',(trip,seq)).fetchone()
                    routed_disp=load_display_route(trip,seq)
                    if routed_disp:
                        path,spans,_,_=routed_disp
                    else:
                        path=unpack(blob)
                        spans=None
                    ds=[p[0] for p in path]
                    blocks=compiler.axis(ds,[p[1:] for p in path],spans=spans)
                    trip_stops=runs[trip][3]
                    if seq==0 and trip not in origin_poses:
                        pose=_endpoint_pose(ds,blocks,spans,0.0)
                        if pose is not None: origin_poses[trip]=pose
                    if seq==len(trip_stops)-2 and trip not in terminal_poses:
                        pose=_endpoint_pose(ds,blocks,spans,ds[-1])
                        if pose is not None: terminal_poses[trip]=pose
                t=bucket+offset*DAY
                length=ds[-1]
                ramp=min(60,(arr-dep)/4)
                lo_d=max(0,(t-dep-ramp)/(arr-dep))*length
                hi_d=min(1,(t+WINDOW-dep+ramp)/(arr-dep))*length
                first=max(0,bisect_right(ds,lo_d)-1)
                last=min(len(path),bisect_left(ds,hi_d+200)+2)
                first=max(0,bisect_left(ds,ds[min(first,last-2)]-90000)-1)
                refs=_slice_refs(blocks,first,last-1)
                flags=flags_for_range(spans,lo_d,hi_d) if spans else 0
                rec=[1,trip,offset,seq,dep,arr,kind,length,refs,names[runs[trip][3][seq+1][0]]]
                if flags: rec.append(flags)
                compiler.row(cells,t,rec,refs)

        for trip,(_,_,_,stops) in runs.items():
            for seq,c,visible,end,kind in board_windows(stops):
                position,gtfs=locations[c]
                x,y=geographic(position) if position else gtfs
                cells=list(compiler.cells((x,y,x,y)))
                stop=[names[c],visible,end,c,position,gtfs]
                pose=origin_poses.get(trip) if kind=='origin' else (terminal_poses.get(trip) if kind=='terminal' else None)
                pose_refs=pose[1] if pose is not None else ()
                for t in range(visible//WINDOW*WINDOW,end,WINDOW):
                    row=[2,trip,t//DAY,seq,stop]
                    if kind=='terminal':
                        row.append('terminal')
                    elif pose is not None:
                        row.append(None)
                    if pose is not None:
                        row.append(pose)
                    compiler.row(cells,t,row,pose_refs)
        occupancy,homes=compiler.finish()
        changes=trip_number_changes()
        meta={trip:[num,service,stops[0][2],stops[-1][1],names[stops[-1][0]],*([changes[trip]] if trip in changes else ())]
              for trip,(num,service,_,stops) in runs.items()}
        base=min(min(days) for days in calendar.values())
        active={service:[n-base for n in sorted(days)] for service,days in calendar.items()}
        write_gzip(folder/'catalog.gz',dict(runs=meta,base=date.fromordinal(base).isoformat(),services=active,cells=occupancy,homes=homes))
        manifest=dict(version=version(),step=step,window=WINDOW)
        target=output/version()
        if not target.exists(): folder.rename(target)
        latest=Path(temp)/'manifest.json'
        latest.write_bytes(encode(manifest))
        latest.replace(output/'manifest.json')
        print(dict(manifest=manifest,cells=len(occupancy),blocks=len(compiler.blocks),seconds=round(time.monotonic()-start,2)),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--output',type=Path,default=ROOT/'space-time')
    parser.add_argument('--step',type=float,default=1)
    parser.add_argument('--delta',action='store_true')
    args=parser.parse_args()
    build(args.output,args.step,DELTA if args.delta else None)
