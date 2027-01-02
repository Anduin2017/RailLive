"""Build pipeline, caching, SQLite persistence, and runtime read helpers for OSM routing."""
from __future__ import annotations

import argparse
import collections
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
import gzip
import hashlib
import json
import multiprocessing as mp
import os
from pathlib import Path
import shutil
import sqlite3
import ssl
import time
from typing import Dict, List, Optional, Sequence, Tuple
import urllib.request

from .geometry import (
    ALGO_VERSION,
    FLAG_DIRECTED,
    FLAG_OSM_ROUTED,
    OSM_ROUTES,
    ROOT,
    classify_train_tier,
    detect_reversals,
    dist_m,
    inject_stops_into_polyline,
    pack_json_raw,
    pack_track_arrays,
    polyline_cum_m,
    polyline_length_m,
    reparameterize_chunk_with_stops,
    unpack_blob,
    unpack_json_raw,
)
from .diagram_lines import compute_diagram_exclusions
from .graph import OsmRailGraph
from .metrics import _build_osm_trip_metrics, _compute_metrics_batch  # noqa: F401
from .platform_dispatch import _build_rev_turn_adj, dispatch_hub_platforms
from .runtime import (  # noqa: F401
    _dispatched_trip_keys,
    _osm_routes_enabled,
    flags_for_range,
    has_trip_route,
    load_diagram_exclusions,
    load_display_route,
    load_osm_route_summary,
    load_shape_route,
    load_trip_route,
)
from .seam_stitch import stitch_display_seams, stitch_shape_internal_seams
from .station_splice import end_chord_bearing, splice_station_departure

_SCHEMA_SQL = """
    CREATE TABLE meta(signature TEXT, cache_key TEXT, enabled INTEGER);
    CREATE TABLE summary(json TEXT);
    CREATE TABLE shape_routes(
        shape TEXT PRIMARY KEY, track BLOB, spans BLOB,
        inferred_legs BLOB, directed INTEGER, osm_routed INTEGER
    );
    CREATE TABLE display_routes(
        trip TEXT, seq INTEGER, track BLOB, spans BLOB,
        directed INTEGER, osm_routed INTEGER, PRIMARY KEY(trip, seq)
    );
    CREATE TABLE trip_metrics(
        trip TEXT PRIMARY KEY, distance_km REAL, peak_kmh REAL, peak_seq INTEGER
    );
    CREATE TABLE diagram_exclusions(
        line_name TEXT PRIMARY KEY, json TEXT
    );
"""

_WORKER_GRAPH: Optional[OsmRailGraph] = None


def resolve_osm_archive(manifest_path: Path, cache_dir: Path, data_dir: Path) -> Path:
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    filename = manifest['filename']
    expected_sha = manifest.get('sha256', '')
    allow_unpinned = os.environ.get('RAILLIVE_OSM_ALLOW_UNPINNED') == '1'
    for candidate in (cache_dir / filename, data_dir / filename):
        if candidate.is_file():
            if expected_sha and not allow_unpinned:
                with candidate.open('rb') as f:
                    actual = hashlib.file_digest(f, 'sha256').hexdigest()
                if actual != expected_sha:
                    raise ValueError(f'{candidate} SHA-256 mismatch: expected {expected_sha}, got {actual}')
            return candidate
    urls = [u for u in (manifest.get('url', ''), manifest.get('mirrorUrl', '')) if u]
    if not urls:
        raise FileNotFoundError(f'Missing OSM rail archive {filename} in {cache_dir}')
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_dir / filename
    tmp = cache_dir / (filename + '.tmp')
    last_err = None
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'RailLive-Builder/1.0'})
            with urllib.request.urlopen(req, context=ssl.create_default_context(), timeout=180) as resp, tmp.open('wb') as out:
                shutil.copyfileobj(resp, out)
            with tmp.open('rb') as f:
                actual = hashlib.file_digest(f, 'sha256').hexdigest()
            if expected_sha and actual != expected_sha:
                tmp.unlink(missing_ok=True)
                raise ValueError(f'Downloaded {url} failed SHA-256 check')
            tmp.replace(target)
            return target
        except Exception as err:
            tmp.unlink(missing_ok=True)
            last_err = err
    raise last_err


def _match_chunk_worker(task):
    key, coords, train_class, stop_coords, source_kind, duration_s = task
    return key, _WORKER_GRAPH.match_corridor(
        coords,
        train_class=train_class,
        stop_coords=stop_coords,
        source_kind=source_kind,
        duration_s=duration_s,
    )


def _chunk_key(
    train_class: str,
    coords: Sequence[Tuple[float, float]],
    source_kind: str = 'gtfs',
    duration_s: float = 0.0,
) -> Tuple:
    n = len(coords)
    p0 = coords[0]
    p1 = coords[n // 3]
    p2 = coords[(2 * n) // 3]
    p3 = coords[-1]
    length = polyline_length_m(coords)
    spd_bucket = int(round((length * 3.6 / duration_s) / 25.0)) if duration_s > 60.0 else 0
    return (
        train_class,
        source_kind,
        spd_bucket,
        round(p0[0], 5), round(p0[1], 5),
        round(p1[0], 4), round(p1[1], 4),
        round(p2[0], 4), round(p2[1], 4),
        round(p3[0], 5), round(p3[1], 5),
        int(round(length / 50.0)),
    )


def _write_disabled_db(target: Path, signature: str, cache_key: str) -> None:
    tmp = target.with_suffix('.building')
    tmp.unlink(missing_ok=True)
    with closing(sqlite3.connect(tmp)) as out:
        out.executescript(_SCHEMA_SQL)
        out.execute('INSERT INTO meta VALUES(?,?,0)', (signature, cache_key))
        out.execute('INSERT INTO summary VALUES(?)', (json.dumps({'enabled': False}),))
        out.commit()
    tmp.replace(target)


def compute_cache_key(manifest_path: Path, relations_db: Path, region_db: Path) -> Tuple[str, str]:
    with closing(sqlite3.connect(relations_db)) as db:
        rel_sig = db.execute('SELECT signature FROM meta').fetchone()[0]
    with closing(sqlite3.connect(region_db)) as db:
        reg_sig = db.execute('SELECT signature FROM meta').fetchone()[0]
    h = hashlib.sha256()
    h.update(ALGO_VERSION.encode())
    pkg_dir = Path(__file__).resolve().parent
    for src in sorted(pkg_dir.glob('*.py')):
        h.update(src.name.encode())
        h.update(src.read_bytes())
    for extra in (ROOT / 'osm_route_tracks.py', ROOT / 'train_classes.py', ROOT / 'shape_excursions.py'):
        if extra.is_file():
            h.update(extra.name.encode())
            h.update(extra.read_bytes())
    if manifest_path.is_file():
        h.update(manifest_path.read_bytes())
    h.update(rel_sig.encode())
    h.update(reg_sig.encode())
    return rel_sig, h.hexdigest()


def _try_restore_cache(
    cached_gz: Path,
    output_path: Path,
    rel_sig: str,
    cache_key: str,
    t_total: float,
) -> bool:
    if not cached_gz.is_file():
        return False
    tmp = output_path.with_suffix('.building')
    tmp.unlink(missing_ok=True)
    try:
        with gzip.open(cached_gz, 'rb') as src, tmp.open('wb') as dst:
            shutil.copyfileobj(src, dst)
        with closing(sqlite3.connect(tmp)) as db:
            row = db.execute('SELECT signature, cache_key, enabled FROM meta').fetchone()
            summary = json.loads(db.execute('SELECT json FROM summary').fetchone()[0])
        if row and row[0] == rel_sig and row[1] == cache_key and row[2] == 1:
            tmp.replace(output_path)
            print(
                f"[OSM Route] Cache hit ({cached_gz.name}) in {time.monotonic() - t_total:.2f}s: "
                f"shapes={summary.get('shapesTotal')}, osm_chunk_rate={summary.get('chunkSuccessPct')}%, "
                f"directed_km_pct={summary.get('directedKmPct')}%",
                flush=True,
            )
            return True
    except Exception:
        tmp.unlink(missing_ok=True)
    return False


def _load_build_inputs(trains_db: Path, relations_db: Path, region_db: Path):
    from departure_paths import conventional_trips, high_speed_trips
    from train_relations import seconds as timetable_seconds

    shape_stop_set: Dict[str, Dict[Tuple[int, int], Tuple[float, float]]] = collections.defaultdict(dict)
    shape_class_votes: Dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    trip_stop_coords: Dict[str, List[Tuple[float, float]]] = {}
    trip_leg_durations: Dict[str, List[float]] = {}
    trip_class_map: Dict[str, str] = {}
    tier_trip_counts: collections.Counter = collections.Counter()

    with closing(sqlite3.connect(trains_db)) as tdb:
        high_speed_set = high_speed_trips(tdb)
        ordinary_set = conventional_trips(tdb)
        stops_pos = {
            sid: (lon, lat)
            for sid, lon, lat in tdb.execute('SELECT id, lon, lat FROM stops WHERE lon IS NOT NULL AND lat IS NOT NULL')
        }
        trip_stops_raw: Dict[str, List[Tuple[float, float]]] = collections.defaultdict(list)
        trip_calls_raw: Dict[str, List[Tuple[Optional[int], Optional[int]]]] = collections.defaultdict(list)
        for trip, sid, arr, dep in tdb.execute('SELECT trip, station, arrival, departure FROM times ORDER BY trip, seq'):
            pos = stops_pos.get(sid)
            if pos:
                trip_stops_raw[trip].append(pos)
            trip_calls_raw[trip].append((timetable_seconds(arr) if arr else None, timetable_seconds(dep) if dep else None))
        for trip, calls in trip_calls_raw.items():
            trip_leg_durations[trip] = [
                float(arr - dep) if (dep is not None and arr is not None and arr > dep) else 0.0
                for (_, dep), (arr, _) in zip(calls, calls[1:])
            ]
        gtfs_shapes: Dict[str, List[Tuple[float, float]]] = {}
        for sid, blob in tdb.execute('SELECT id, path FROM shapes'):
            pts = [(float(p[0]), float(p[1])) for p in json.loads(gzip.decompress(blob))]
            if len(pts) >= 2:
                gtfs_shapes[sid] = pts
        for trip, num, shape in tdb.execute('SELECT id, number, shape FROM trips'):
            tier = classify_train_tier(trip, num, high_speed_set, ordinary_set)
            trip_class_map[trip] = tier
            tier_trip_counts[tier] += 1
            sc = trip_stops_raw.get(trip, [])
            trip_stop_coords[trip] = sc
            if shape:
                shape_class_votes[shape][tier] += 1
                smap = shape_stop_set[shape]
                for sx, sy in sc:
                    smap[(int(round(sx * 1e4)), int(round(sy * 1e4)))] = (sx, sy)

    shape_stop_coords = {sid: list(smap.values()) for sid, smap in shape_stop_set.items()}
    inferred_shapes: Dict[str, Tuple[List[Tuple[float, float]], List[Optional[List[int]]]]] = {}
    with closing(sqlite3.connect(relations_db)) as rdb:
        for trip, path_blob, legs_blob in rdb.execute('SELECT trip, path, legs FROM inferred'):
            pts = [(float(p[0]), float(p[1])) for p in unpack_blob(path_blob)]
            legs = unpack_blob(legs_blob)
            if len(pts) >= 2:
                inferred_shapes[f'inferred:{trip}'] = (pts, legs)

    display_items: List[Tuple[str, int, float, List[float], List[Tuple[float, float]]]] = []
    with closing(sqlite3.connect(region_db)) as rgdb:
        for trip, seq, start_s, end_s, path_blob in rgdb.execute(
            'SELECT trip, seq, start, end, path FROM display_legs ORDER BY trip, seq'
        ):
            path = unpack_blob(path_blob)
            if len(path) >= 2:
                dur = float(end_s - start_s) if (end_s is not None and start_s is not None and end_s > start_s) else 0.0
                display_items.append((trip, seq, dur, [float(p[0]) for p in path], [(float(p[1]), float(p[2])) for p in path]))

    return (
        gtfs_shapes, shape_stop_coords, shape_class_votes, inferred_shapes,
        display_items, trip_stop_coords, trip_leg_durations, trip_class_map, tier_trip_counts,
    )


def _pick_shape_tier(votes: Optional[collections.Counter]) -> str:
    if not votes:
        return 'conv'
    return max(votes.items(), key=lambda item: (item[1], item[0] == 'hsr_strict', item[0] == 'mixed_emu'))[0]


def _plan_polyline(
    unique_chunks: dict,
    coords: List[Tuple[float, float]],
    train_class: str,
    stop_coords: List[Tuple[float, float]],
    inferred_legs: Optional[List[Optional[List[int]]]] = None,
    source_kind: str = 'gtfs',
    stop_cuts: Optional[List[int]] = None,
    leg_durations: Optional[Sequence[float]] = None,
):
    raw_spans: List[Tuple[int, int, Optional[int], float]] = []
    if inferred_legs is not None:
        for leg_idx, leg in enumerate(inferred_legs):
            if not leg or leg[1] <= leg[0]:
                continue
            dur = leg_durations[leg_idx] if (leg_durations and leg_idx < len(leg_durations)) else 0.0
            raw_spans.append((leg[0], leg[1], leg_idx, dur))
    elif stop_cuts and len(stop_cuts) >= 2:
        for a, b in zip(stop_cuts, stop_cuts[1:]):
            if b > a:
                raw_spans.append((a, b, None, 0.0))
    else:
        dur = leg_durations[0] if leg_durations else 0.0
        raw_spans.append((0, len(coords) - 1, None, dur))

    planned_spans = []
    reversal_splits = 0
    for s_a, s_b, leg_idx, dur_s in raw_spans:
        sub_cuts = [s_a]
        for i in range(s_a + 1, s_b + 1):
            if dist_m(coords[i - 1][0], coords[i - 1][1], coords[i][0], coords[i][1]) > 150000.0:
                if i - 1 > sub_cuts[-1]:
                    sub_cuts.append(i - 1)
                sub_cuts.append(i)
        if s_b > sub_cuts[-1]:
            sub_cuts.append(s_b)

        pieces = [
            (p_a, p_b)
            for p_a, p_b in zip(sub_cuts, sub_cuts[1:])
            if p_b > p_a and not (
                p_b == p_a + 1 and dist_m(coords[p_a][0], coords[p_a][1], coords[p_b][0], coords[p_b][1]) > 150000.0
            )
        ]
        for p_a, p_b in pieces:
            sub_coords = coords[p_a:p_b + 1]
            if source_kind == 'gtfs':
                revs = [
                    r for r in detect_reversals(sub_coords)
                    if any(
                        abs(sub_coords[r][0] - sx) < 0.03 and abs(sub_coords[r][1] - sy) < 0.025
                        and dist_m(sub_coords[r][0], sub_coords[r][1], sx, sy) <= 2500.0
                        for sx, sy in stop_coords
                    )
                ]
            else:
                revs = []
            reversal_splits += len(revs)
            rev_cuts = [0] + revs + [len(sub_coords) - 1]
            for r_a, r_b in zip(rev_cuts, rev_cuts[1:]):
                if r_b <= r_a:
                    continue
                g_a, g_b = p_a + r_a, p_a + r_b
                c_coords = coords[g_a:g_b + 1]
                leg_dur = dur_s if len(rev_cuts) == 2 and len(pieces) == 1 else 0.0
                ckey = _chunk_key(train_class, c_coords, source_kind=source_kind, duration_s=leg_dur)
                if ckey not in unique_chunks:
                    xs = [p[0] for p in c_coords]
                    ys = [p[1] for p in c_coords]
                    minx, maxx = min(xs) - 0.03, max(xs) + 0.03
                    miny, maxy = min(ys) - 0.03, max(ys) + 0.03
                    local_stops = [s for s in stop_coords if minx <= s[0] <= maxx and miny <= s[1] <= maxy]
                    unique_chunks[ckey] = (c_coords, train_class, local_stops, source_kind, leg_dur)
                planned_spans.append((g_a, g_b, leg_idx, [(g_a, g_b, ckey)]))
    return planned_spans, reversal_splits


def _solve_unique_chunks(graph: OsmRailGraph, unique_chunks: dict, workers: int) -> Tuple[Dict[Tuple, dict], float]:
    t_match = time.monotonic()
    tasks = [(k, v[0], v[1], v[2], v[3], v[4]) for k, v in unique_chunks.items()]
    chunk_results: Dict[Tuple, dict] = {}
    global _WORKER_GRAPH
    _WORKER_GRAPH = graph
    try:
        if workers > 1 and len(tasks) >= 64 and 'fork' in mp.get_all_start_methods():
            ctx = mp.get_context('fork')
            with ProcessPoolExecutor(max_workers=workers, mp_context=ctx) as ex:
                for k, res in ex.map(_match_chunk_worker, tasks, chunksize=max(1, len(tasks) // (workers * 8))):
                    chunk_results[k] = res
        else:
            for task in tasks:
                k, res = _match_chunk_worker(task)
                chunk_results[k] = res
    finally:
        _WORKER_GRAPH = None
    return chunk_results, round(time.monotonic() - t_match, 2)


class _RouteAssembler:
    """Assemble stop-anchored reparameterized trajectories with true denominator accounting."""

    def __init__(self, chunk_results: Dict[Tuple, dict], graph: Optional[OsmRailGraph] = None):
        self.chunk_results = chunk_results
        self.graph = graph
        self.splice_cache: Dict[Tuple, Optional[List[Tuple[float, float]]]] = {}
        self.chunk_ok = 0
        self.chunk_fail_reasons: collections.Counter = collections.Counter()
        self.pass2_hsr_fixes = 0
        self.pass2_conv_fixes = 0
        self.relaxed_bearing_fixes = 0
        self.rescue_split_fixes = 0
        self.station_seams_total = 0
        self.same_platform_seams = 0
        self.throat_splices_applied = 0
        self.platform_arrivals = 0
        self.platform_departures = 0
        self.total_km = 0.0
        self.osm_km = 0.0
        self.directed_km = 0.0
        self.single_track_osm_km = 0.0
        self.fallback_km = 0.0
        self.hsr_on_conv_near_hsr_km = 0.0
        self.conv_on_hsr_near_conv_km = 0.0
        self.orig_verts_total = 0
        self.new_verts_total = 0

    def assemble(self, coords, ds, stop_coords, inferred_legs, planned_spans, tier):
        self.orig_verts_total += len(coords)
        out_ds: List[float] = []
        out_coords: List[Tuple[float, float]] = []
        out_spans: List[List] = []
        new_legs = [None] * len(inferred_legs) if inferred_legs is not None else None
        leg_bounds: Dict[int, List[int]] = {}
        cursor = 0
        shape_osm_m = shape_dir_m = shape_tot_m = 0.0
        prev_ok_end_eid: Optional[int] = None
        prev_ok_end_brg: Optional[float] = None
        prev_ok_end_d: Optional[float] = None

        def append_segment(seg_ds, seg_coords, seg_spans, leg_idx):
            if not seg_coords:
                return
            if not out_coords:
                base_idx = 0
                out_ds.extend(seg_ds)
                out_coords.extend(seg_coords)
            else:
                same_pos = (
                    abs(seg_ds[0] - out_ds[-1]) < 0.05
                    and dist_m(out_coords[-1][0], out_coords[-1][1], seg_coords[0][0], seg_coords[0][1]) <= 1.5
                )
                if same_pos:
                    base_idx = len(out_coords) - 1
                    out_ds.extend(seg_ds[1:])
                    out_coords.extend(seg_coords[1:])
                else:
                    base_idx = len(out_coords)
                    out_ds.extend(seg_ds)
                    out_coords.extend(seg_coords)
            for i0, i1, d0, d1, flg in seg_spans:
                out_spans.append([base_idx + i0, base_idx + i1, round(d0, 2), round(d1, 2), flg])
            if leg_idx is not None:
                end_v = len(out_coords) - 1
                if leg_idx not in leg_bounds:
                    leg_bounds[leg_idx] = [base_idx, end_v]
                else:
                    leg_bounds[leg_idx][1] = end_v

        for g_a, g_b, leg_idx, chunk_refs in planned_spans:
            if inferred_legs is None and g_a > cursor:
                gap_coords = [(round(x, 6), round(y, 6)) for x, y in coords[cursor:g_a + 1]]
                gap_ds = ds[cursor:g_a + 1]
                gap_m = max(0.0, gap_ds[-1] - gap_ds[0])
                shape_tot_m += gap_m
                self.total_km += gap_m / 1000.0
                self.fallback_km += gap_m / 1000.0
                append_segment(gap_ds, gap_coords, [(0, len(gap_coords) - 1, gap_ds[0], gap_ds[-1], 0)], None)
                prev_ok_end_eid = prev_ok_end_brg = prev_ok_end_d = None
            for ca, cb, ckey in chunk_refs:
                c_orig_coords = coords[ca:cb + 1]
                c_orig_ds = ds[ca:cb + 1]
                c_len_m = max(0.0, c_orig_ds[-1] - c_orig_ds[0])
                shape_tot_m += c_len_m
                self.total_km += c_len_m / 1000.0
                res = self.chunk_results[ckey]
                if res['ok']:
                    self.chunk_ok += 1
                    if res.get('passUsed') == 2:
                        if tier == 'hsr_strict':
                            self.pass2_hsr_fixes += 1
                        elif tier == 'conv':
                            self.pass2_conv_fixes += 1
                    if res.get('relaxedBearings'):
                        self.relaxed_bearing_fixes += 1
                    if res.get('rescueSplit'):
                        self.rescue_split_fixes += 1
                    if res.get('endIsPlatform'):
                        self.platform_arrivals += 1
                    if res.get('startIsPlatform'):
                        self.platform_departures += 1
                    flg = res['flags']
                    shape_osm_m += c_len_m
                    self.osm_km += c_len_m / 1000.0
                    if flg & FLAG_DIRECTED:
                        shape_dir_m += c_len_m
                        self.directed_km += c_len_m / 1000.0
                    else:
                        self.single_track_osm_km += c_len_m / 1000.0
                    if tier == 'hsr_strict':
                        self.hsr_on_conv_near_hsr_km += res.get('rNearHsrM', 0.0) / 1000.0
                    elif tier == 'conv':
                        self.conv_on_hsr_near_conv_km += res.get('hsrNearRM', 0.0) / 1000.0
                    matched_coords = res['coords']
                    if (
                        out_coords
                        and prev_ok_end_d is not None
                        and abs(c_orig_ds[0] - prev_ok_end_d) < 0.05
                    ):
                        self.station_seams_total += 1
                        prev_pt = out_coords[-1]
                        seam_gap = dist_m(prev_pt[0], prev_pt[1], matched_coords[0][0], matched_coords[0][1])
                        if seam_gap <= 1.5:
                            self.same_platform_seams += 1
                        elif self.graph is not None and prev_ok_end_eid is not None and prev_ok_end_brg is not None and c_len_m >= 1000.0:
                            skey = (prev_ok_end_eid, round(prev_pt[0], 6), round(prev_pt[1], 6), ckey)
                            if skey not in self.splice_cache:
                                self.splice_cache[skey] = splice_station_departure(
                                    self.graph, prev_ok_end_eid, prev_pt, prev_ok_end_brg, res, tier, stop_coords,
                                )
                            spliced = self.splice_cache[skey]
                            if spliced is not None:
                                matched_coords = spliced
                                self.throat_splices_applied += 1
                                self.same_platform_seams += 1
                    seg_ds, seg_coords, seg_spans = reparameterize_chunk_with_stops(
                        matched_coords, c_orig_ds, c_orig_coords, stop_coords, flg
                    )
                    prev_ok_end_eid = res.get('endEid')
                    prev_ok_end_brg = end_chord_bearing(seg_coords) if len(seg_coords) >= 2 else None
                    prev_ok_end_d = c_orig_ds[-1]
                else:
                    self.chunk_fail_reasons[res['reason']] += 1
                    self.fallback_km += c_len_m / 1000.0
                    seg_coords = [(round(x, 6), round(y, 6)) for x, y in c_orig_coords]
                    seg_ds = list(c_orig_ds)
                    seg_spans = [(0, len(seg_coords) - 1, seg_ds[0], seg_ds[-1], 0)]
                    prev_ok_end_eid = prev_ok_end_brg = prev_ok_end_d = None
                append_segment(seg_ds, seg_coords, seg_spans, leg_idx)
            cursor = g_b

        if inferred_legs is None and cursor < len(coords) - 1:
            tail_coords = [(round(x, 6), round(y, 6)) for x, y in coords[cursor:]]
            tail_ds = ds[cursor:]
            tail_m = max(0.0, tail_ds[-1] - tail_ds[0])
            shape_tot_m += tail_m
            self.total_km += tail_m / 1000.0
            self.fallback_km += tail_m / 1000.0
            append_segment(tail_ds, tail_coords, [(0, len(tail_coords) - 1, tail_ds[0], tail_ds[-1], 0)], None)

        if not out_coords:
            out_coords = [(round(x, 6), round(y, 6)) for x, y in coords]
            out_ds = list(ds)
            out_spans = [[0, len(out_coords) - 1, round(ds[0], 2), round(ds[-1], 2), 0]]
            rem_m = max(0.0, ds[-1] - ds[0]) - shape_tot_m
            if rem_m > 0:
                shape_tot_m += rem_m
                self.total_km += rem_m / 1000.0
                self.fallback_km += rem_m / 1000.0

        for i in range(1, len(out_ds)):
            if out_ds[i] < out_ds[i - 1]:
                out_ds[i] = out_ds[i - 1]
        if new_legs is not None:
            for li, bounds in leg_bounds.items():
                new_legs[li] = bounds

        self.new_verts_total += len(out_coords)
        directed_flag = 1 if (shape_tot_m > 0 and shape_dir_m / shape_tot_m >= 0.45) else 0
        osm_flag = 1 if (shape_tot_m > 0 and shape_osm_m / shape_tot_m >= 0.45) else 0
        return [round(d, 2) for d in out_ds], out_coords, out_spans, new_legs, directed_flag, osm_flag


def _assemble_and_write_routes(
    output_path: Path,
    graph: OsmRailGraph,
    chunk_results: dict,
    shape_plans: dict,
    display_plans: list,
    trains_db: Path,
    relations_db: Path,
    region_db: Path,
    trip_class_map: Dict[str, str],
    tier_trip_counts: collections.Counter,
    unique_chunks: dict,
    reversal_splits: int,
    resolved_archive: Path,
    match_seconds: float,
    t_total: float,
    workers: int,
    rel_sig: str,
    cache_key: str,
) -> dict:
    t_write = time.monotonic()
    assembler = _RouteAssembler(chunk_results, graph=graph)
    shape_full_routes = {}
    shape_tiers = {}
    shape_stops = {}
    shape_osm_count = shape_dir_count = 0
    for sid, (coords, ds, sc, legs, tier, planned) in shape_plans.items():
        ods, ocoords, ospans, olegs, dflag, oflag = assembler.assemble(coords, ds, sc, legs, planned, tier)
        shape_osm_count += oflag
        shape_dir_count += dflag
        shape_full_routes[sid] = (ods, ocoords, ospans, olegs, dflag, oflag)
        shape_tiers[sid] = tier
        shape_stops[sid] = sc

    rev_adj = _build_rev_turn_adj(graph)
    shape_bridge_metrics = stitch_shape_internal_seams(graph, rev_adj, shape_tiers, shape_stops, shape_full_routes)
    trip_overrides, dispatch_metrics = dispatch_hub_platforms(
        graph, trains_db, relations_db, trip_class_map, shape_full_routes,
    )

    display_full_routes = {}
    disp_osm_count = 0
    for trip, seq, coords, ds, sc, tier, planned in display_plans:
        ods, ocoords, ospans, _, dflag, oflag = assembler.assemble(coords, ds, sc, None, planned, tier)
        disp_osm_count += oflag
        display_full_routes[(trip, seq)] = (ods, ocoords, ospans, dflag, oflag)

    display_stitch_metrics = stitch_display_seams(
        graph, rev_adj, trains_db, relations_db, trip_class_map,
        shape_full_routes, trip_overrides, display_full_routes,
    )

    tmp = output_path.with_suffix('.building')
    tmp.unlink(missing_ok=True)
    with closing(sqlite3.connect(tmp)) as out:
        out.executescript(_SCHEMA_SQL)
        shape_outputs = {}
        for sid, (ods, ocoords, ospans, olegs, dflag, oflag) in shape_full_routes.items():
            shape_outputs[sid] = (ocoords, ospans, olegs)
            out.execute(
                'INSERT INTO shape_routes VALUES(?,?,?,?,?,?)',
                (sid, pack_track_arrays(ods, ocoords), pack_json_raw(ospans),
                 pack_json_raw(olegs) if olegs is not None else None, dflag, oflag),
            )
        del shape_full_routes
        for trip_key, (ods, ocoords, ospans, olegs, dflag, oflag) in trip_overrides.items():
            out.execute(
                'INSERT INTO shape_routes VALUES(?,?,?,?,?,?)',
                (trip_key, pack_track_arrays(ods, ocoords), pack_json_raw(ospans),
                 pack_json_raw(olegs) if olegs is not None else None, dflag, oflag),
            )
        del trip_overrides
        for (trip, seq), (ods, ocoords, ospans, dflag, oflag) in display_full_routes.items():
            out.execute(
                'INSERT INTO display_routes VALUES(?,?,?,?,?,?)',
                (trip, seq, pack_track_arrays(ods, ocoords), pack_json_raw(ospans), dflag, oflag),
            )
        del display_full_routes

        t_metrics = time.monotonic()
        metric_rows = _build_osm_trip_metrics(trains_db, region_db, shape_outputs, workers)
        out.executemany('INSERT INTO trip_metrics VALUES(?,?,?,?)', metric_rows)
        metrics_seconds = round(time.monotonic() - t_metrics, 2)

        diagram_excl, diagram_stats = compute_diagram_exclusions(
            trains_db, relations_db, out, resolved_archive, trip_class_map,
        )
        out.executemany(
            'INSERT INTO diagram_exclusions VALUES(?,?)',
            ((lname, json.dumps(tmap, ensure_ascii=False, separators=(',', ':'))) for lname, tmap in diagram_excl.items()),
        )

        total_chunks = assembler.chunk_ok + sum(assembler.chunk_fail_reasons.values())
        summary = {
            'enabled': True,
            'algoVersion': ALGO_VERSION,
            'archive': resolved_archive.name,
            'graphBuildSeconds': graph.build_seconds,
            'matchSeconds': match_seconds,
            'metricsSeconds': metrics_seconds,
            'writeSeconds': round(time.monotonic() - t_write, 2),
            'totalSeconds': round(time.monotonic() - t_total, 2),
            'workers': workers,
            'tierTripCounts': dict(tier_trip_counts),
            'uniqueChunks': len(unique_chunks),
            'chunksTotal': total_chunks,
            'chunksMatched': assembler.chunk_ok,
            'chunkSuccessPct': round(100.0 * assembler.chunk_ok / max(1, total_chunks), 2),
            'pass2HsrFixes': assembler.pass2_hsr_fixes,
            'pass2ConvFixes': assembler.pass2_conv_fixes,
            'relaxedBearingFixes': assembler.relaxed_bearing_fixes,
            'rescueSplitFixes': assembler.rescue_split_fixes,
            'stationSeamsTotal': assembler.station_seams_total,
            'samePlatformSeams': assembler.same_platform_seams,
            'samePlatformPct': round(100.0 * assembler.same_platform_seams / max(1, assembler.station_seams_total), 2),
            'throatSplicesApplied': assembler.throat_splices_applied,
            'platformArrivalPct': round(100.0 * assembler.platform_arrivals / max(1, assembler.chunk_ok), 2),
            'platformDeparturePct': round(100.0 * assembler.platform_departures / max(1, assembler.chunk_ok), 2),
            **shape_bridge_metrics,
            **dispatch_metrics,
            **display_stitch_metrics,
            'diagramLineAttribution': diagram_stats,
            'fallbackReasons': dict(assembler.chunk_fail_reasons.most_common()),
            'reversalSplits': reversal_splits,
            'totalKm': round(assembler.total_km, 1),
            'osmRoutedKm': round(assembler.osm_km, 1),
            'osmRoutedKmPct': round(100.0 * assembler.osm_km / max(1e-6, assembler.total_km), 2),
            'directedKm': round(assembler.directed_km, 1),
            'directedKmPct': round(100.0 * assembler.directed_km / max(1e-6, assembler.total_km), 2),
            'singleTrackOsmKm': round(assembler.single_track_osm_km, 1),
            'singleTrackOsmKmPct': round(100.0 * assembler.single_track_osm_km / max(1e-6, assembler.total_km), 2),
            'fallbackKm': round(assembler.fallback_km, 1),
            'hsrStrictOnConvNearHsrKm': round(assembler.hsr_on_conv_near_hsr_km, 1),
            'convOnHsrNearConvKm': round(assembler.conv_on_hsr_near_conv_km, 1),
            'shapesTotal': len(shape_plans),
            'shapesOsmRouted': shape_osm_count,
            'shapesDirected': shape_dir_count,
            'displayLegsTotal': len(display_plans),
            'displayLegsOsmRouted': disp_osm_count,
            'origVerticesTotal': assembler.orig_verts_total,
            'newVerticesTotal': assembler.new_verts_total,
            'vertexRatio': round(assembler.new_verts_total / max(1, assembler.orig_verts_total), 3),
        }
        out.execute('INSERT INTO meta VALUES(?,?,1)', (rel_sig, cache_key))
        out.execute('INSERT INTO summary VALUES(?)', (json.dumps(summary, ensure_ascii=False),))
        out.commit()
    tmp.replace(output_path)
    return summary


def build(
    manifest_path: Optional[Path] = None,
    archive_path: Optional[Path] = None,
    cache_dir: Optional[Path] = None,
    route_cache_dir: Optional[Path] = None,
    output_path: Optional[Path] = None,
    jobs: Optional[int] = None,
):
    t_total = time.monotonic()
    data_dir = ROOT / 'data'
    trains_db = data_dir / 'trains.sqlite'
    relations_db = data_dir / 'relations.sqlite'
    region_db = data_dir / 'region.sqlite'
    manifest_path = manifest_path or (data_dir / 'osm-rail.json')
    output_path = output_path or OSM_ROUTES
    cache_dir = cache_dir or Path(os.environ.get('RAILLIVE_OSM_CACHE_DIR', str(data_dir)))
    if route_cache_dir is None:
        env_rc = os.environ.get('RAILLIVE_OSM_ROUTE_CACHE_DIR', '').strip()
        route_cache_dir = Path(env_rc) if env_rc else (cache_dir / 'osm-routes')

    rel_sig, cache_key = compute_cache_key(manifest_path, relations_db, region_db)
    if os.environ.get('RAILLIVE_OSM_ROUTE', '1').strip().lower() in ('0', 'false', 'no', 'off'):
        _write_disabled_db(output_path, rel_sig, cache_key)
        print('[OSM Route] Disabled via RAILLIVE_OSM_ROUTE=0; wrote empty pass-through index.', flush=True)
        return

    cached_gz = route_cache_dir / f'osm-routes-{cache_key[:16]}.sqlite.gz'
    if _try_restore_cache(cached_gz, output_path, rel_sig, cache_key, t_total):
        return

    (
        gtfs_shapes, shape_stop_coords, shape_class_votes, inferred_shapes,
        display_items, trip_stop_coords, trip_leg_durations, trip_class_map, tier_trip_counts,
    ) = _load_build_inputs(trains_db, relations_db, region_db)

    unique_chunks: Dict[Tuple, Tuple[List[Tuple[float, float]], str, List[Tuple[float, float]], str, float]] = {}
    reversal_splits = 0
    shape_plans = {}
    for sid, coords in gtfs_shapes.items():
        ds = polyline_cum_m(coords)
        cls = _pick_shape_tier(shape_class_votes.get(sid))
        sc = shape_stop_coords.get(sid, [])
        work_coords, work_ds, stop_cuts = inject_stops_into_polyline(coords, ds, sc)
        planned, revs = _plan_polyline(unique_chunks, work_coords, cls, sc, None, source_kind='gtfs', stop_cuts=stop_cuts)
        reversal_splits += revs
        shape_plans[sid] = (work_coords, work_ds, sc, None, cls, planned)

    for sid, (coords, legs) in inferred_shapes.items():
        trip = sid.removeprefix('inferred:')
        ds = polyline_cum_m(coords)
        cls = trip_class_map.get(trip, 'conv')
        sc = trip_stop_coords.get(trip, [])
        planned, revs = _plan_polyline(unique_chunks, coords, cls, sc, legs, source_kind='inferred', leg_durations=trip_leg_durations.get(trip))
        reversal_splits += revs
        shape_plans[sid] = (coords, ds, sc, legs, cls, planned)

    display_plans = []
    for trip, seq, dur_s, ds, coords in display_items:
        cls = trip_class_map.get(trip, 'conv')
        sc = trip_stop_coords.get(trip, [])
        planned, revs = _plan_polyline(unique_chunks, coords, cls, sc, None, source_kind='display', leg_durations=(dur_s,))
        reversal_splits += revs
        display_plans.append((trip, seq, coords, ds, sc, cls, planned))

    resolved_archive = archive_path or resolve_osm_archive(manifest_path, cache_dir, data_dir)
    graph = OsmRailGraph(resolved_archive)
    workers = jobs or min(12, os.cpu_count() or 4)
    chunk_results, match_seconds = _solve_unique_chunks(graph, unique_chunks, workers)
    summary = _assemble_and_write_routes(
        output_path, graph, chunk_results, shape_plans, display_plans,
        trains_db, relations_db, region_db, trip_class_map, tier_trip_counts,
        unique_chunks, reversal_splits, resolved_archive, match_seconds,
        t_total, workers, rel_sig, cache_key,
    )

    try:
        route_cache_dir.mkdir(parents=True, exist_ok=True)
        for old in route_cache_dir.glob('osm-routes-*.sqlite.gz'):
            if old.name != cached_gz.name:
                old.unlink(missing_ok=True)
        gz_tmp = cached_gz.with_suffix('.tmp')
        with output_path.open('rb') as src, gz_tmp.open('wb') as raw, gzip.GzipFile(
            filename='', mode='wb', fileobj=raw, compresslevel=6, mtime=0
        ) as dst:
            shutil.copyfileobj(src, dst)
        gz_tmp.replace(cached_gz)
    except OSError as exc:
        print(f'[OSM Route] Warning: could not write route cache ({exc})', flush=True)

    print(f'[OSM Route] Done: {json.dumps(summary, ensure_ascii=False)}', flush=True)


def main():
    parser = argparse.ArgumentParser(description='Snap nationwide train trajectories onto real OSM railway topology.')
    parser.add_argument('--archive', type=Path)
    parser.add_argument('--manifest', type=Path)
    parser.add_argument('--cache', type=Path)
    parser.add_argument('--route-cache', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--jobs', type=int)
    args = parser.parse_args()
    build(
        manifest_path=args.manifest,
        archive_path=args.archive,
        cache_dir=args.cache,
        route_cache_dir=args.route_cache,
        output_path=args.output,
        jobs=args.jobs,
    )
