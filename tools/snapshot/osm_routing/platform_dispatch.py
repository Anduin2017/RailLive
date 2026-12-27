"""Offline virtual platform dispatcher via OSM throat topology and interval graph coloring."""
from __future__ import annotations

import collections
from contextlib import closing
import heapq
import math
from pathlib import Path
import sqlite3
import time
from typing import Dict, List, Optional, Sequence, Tuple

from .geometry import (
    FLAG_OSM_ROUTED,
    adaptive_simplify_dp_m,
    angle_diff,
    bearing_deg,
    chord_bearing_from_start,
    chord_bearing_to_end,
    dist_m,
    meters_xy,
    point_seg_dist_m,
    polyline_cum_m,
    polyline_length_m,
    sanitize_way_zfolds,
    unpack_blob,
)
from .graph import OsmRailGraph
from .station_splice import _append_dedup, _has_sharp_interior_zfold, _throat_edge_cost, _trim_after, _trim_before

MAX_PLATFORMS_PER_CORRIDOR = 12
PLATFORM_LATERAL_DEDUP_M = 3.8
PLATFORM_LONG_DEDUP_M = 230.0
THROAT_SEARCH_CAP_M = 4600.0
MAX_DETOUR_M = 350.0


def _build_rev_turn_adj(graph: OsmRailGraph) -> List[List[Tuple[int, float]]]:
    rev: List[List[Tuple[int, float]]] = [[] for _ in range(len(graph.edges))]
    for u_eid, adjs in enumerate(graph.turn_adj):
        for v_eid, tp in adjs:
            rev[v_eid].append((u_eid, tp))
    return rev


def _nearest_directed_edge(
    graph: OsmRailGraph,
    pt: Tuple[float, float],
    brg: float,
    max_dist_m: float = 12.0,
) -> Optional[int]:
    best: Optional[Tuple[float, int]] = None
    for _, _, eid in graph.nearby_edges(pt[0], pt[1], max_dist_m + 6.0):
        e = graph.edges[eid]
        if angle_diff(e.out_bearing, brg) > 35.0 and angle_diff(e.in_bearing, brg) > 35.0:
            continue
        bd = 1e9
        for a, b in zip(e.coords, e.coords[1:]):
            d, _ = point_seg_dist_m(pt[0], pt[1], a[0], a[1], b[0], b[1])
            if d < bd:
                bd = d
        if bd <= max_dist_m and (best is None or bd < best[0]):
            best = (bd, eid)
    return best[1] if best is not None else None


def _project_point(coords: Sequence[Tuple[float, float]], pt: Tuple[float, float]) -> Tuple[float, Tuple[float, float]]:
    best_d = 1e9
    best_pt = coords[0]
    for a, b in zip(coords, coords[1:]):
        d, t = point_seg_dist_m(pt[0], pt[1], a[0], a[1], b[0], b[1])
        if d < best_d:
            best_d = d
            best_pt = (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
    return best_d, best_pt


def _same_physical_track(
    pt_a: Tuple[float, float],
    pt_b: Tuple[float, float],
    brg_deg: float,
) -> bool:
    dx, dy = meters_xy(pt_a[0], pt_a[1], pt_b[0], pt_b[1])
    rad = math.radians(brg_deg)
    ux, uy = math.sin(rad), math.cos(rad)
    along = abs(dx * ux + dy * uy)
    cross = abs(dx * (-uy) + dy * ux)
    return cross < PLATFORM_LATERAL_DEDUP_M and along < PLATFORM_LONG_DEDUP_M


def _throat_dijkstra(
    graph: OsmRailGraph,
    adj: Sequence[Sequence[Tuple[int, float]]],
    start_eid: int,
    tier: str,
    allow_r: bool,
    allow_hsr: bool,
) -> Tuple[Dict[int, float], Dict[int, Optional[int]]]:
    dist: Dict[int, float] = {start_eid: 0.0}
    parent: Dict[int, Optional[int]] = {start_eid: None}
    heap: List[Tuple[float, int]] = [(0.0, start_eid)]
    visited = 0
    while heap and visited < 1200:
        c, eid = heapq.heappop(heap)
        if c > dist.get(eid, 1e18) + 1e-6 or c > THROAT_SEARCH_CAP_M:
            continue
        visited += 1
        for nxt_id, tp in adj[eid]:
            ec = _throat_edge_cost(tier, graph.edges[nxt_id], allow_r, allow_hsr)
            if ec is None:
                continue
            nc = c + tp + ec
            if nc < dist.get(nxt_id, 1e18) and nc <= THROAT_SEARCH_CAP_M:
                dist[nxt_id] = nc
                parent[nxt_id] = eid
                heapq.heappush(heap, (nc, nxt_id))
    return dist, parent


def _reconstruct_edge_seq(parent: Dict[int, Optional[int]], end_eid: int, reverse_out: bool) -> List[int]:
    seq: List[int] = []
    cur: Optional[int] = end_eid
    while cur is not None:
        seq.append(cur)
        cur = parent.get(cur)
    if not reverse_out:
        seq.reverse()
    return seq


def _build_half_poly(
    graph: OsmRailGraph,
    seq: Sequence[int],
    start_pt: Tuple[float, float],
    end_pt: Tuple[float, float],
    stop_coords: Sequence[Tuple[float, float]],
) -> Optional[List[Tuple[float, float]]]:
    if not seq:
        return None
    pts: List[Tuple[float, float]] = [start_pt]
    for idx, eid in enumerate(seq):
        c: Sequence[Tuple[float, float]] = graph.edges[eid].coords
        if idx == 0 and len(seq) == 1:
            c = _trim_before(_trim_after(c, start_pt), end_pt)
        elif idx == 0:
            c = _trim_after(c, start_pt)
        elif idx == len(seq) - 1:
            c = _trim_before(c, end_pt)
        _append_dedup(pts, c)
    if dist_m(pts[-1][0], pts[-1][1], end_pt[0], end_pt[1]) >= 0.3:
        pts.append(end_pt)
    else:
        pts[-1] = end_pt
    if len(pts) < 2:
        return None
    pts = sanitize_way_zfolds(pts)
    pts = adaptive_simplify_dp_m(pts, stop_coords, hub_tol_m=1.2, main_tol_m=4.5, hub_radius_m=1200.0)
    if len(pts) < 2:
        return None
    pts[0] = start_pt
    pts[-1] = end_pt
    return [(round(x, 6), round(y, 6)) for x, y in pts]


def _build_corridor_bank(
    graph: OsmRailGraph,
    rev_adj: Sequence[Sequence[Tuple[int, float]]],
    kind: str,
    tier: str,
    st_pt: Tuple[float, float],
    base_stop_pt: Tuple[float, float],
    base_brg: float,
    in_ctx: Optional[Tuple[int, Tuple[float, float], Tuple[float, float], float, float]],
    out_ctx: Optional[Tuple[int, Tuple[float, float], Tuple[float, float], float, float]],
) -> List[dict]:
    """Discover up to MAX_PLATFORMS_PER_CORRIDOR physically connected parallel platforms."""
    allow_r = tier != 'hsr_strict'
    allow_hsr = tier != 'conv'
    if in_ctx is not None:
        rt = graph.edges[in_ctx[0]].rail_type
        allow_r = allow_r or rt == 'R'
        allow_hsr = allow_hsr or rt == 'HSR'
    if out_ctx is not None:
        rt = graph.edges[out_ctx[0]].rail_type
        allow_r = allow_r or rt == 'R'
        allow_hsr = allow_hsr or rt == 'HSR'

    fwd_d, fwd_p = _throat_dijkstra(graph, graph.turn_adj, in_ctx[0], tier, allow_r, allow_hsr) if in_ctx else ({}, {})
    bwd_d, bwd_p = _throat_dijkstra(graph, rev_adj, out_ctx[0], tier, allow_r, allow_hsr) if out_ctx else ({}, {})

    if kind == 'through':
        raw_ids = [eid for eid in fwd_d if eid in bwd_d]
    elif kind == 'origin':
        raw_ids = list(bwd_d.keys())
    else:
        raw_ids = list(fwd_d.keys())

    scored: List[Tuple[float, int, Tuple[float, float]]] = []
    for eid in raw_ids:
        e = graph.edges[eid]
        if not e.is_platform or _project_point(e.coords, st_pt)[0] > 650.0:
            continue
        if angle_diff(e.out_bearing, base_brg) > 45.0:
            continue
        _, stop_pt = _project_point(e.coords, base_stop_pt)
        if dist_m(stop_pt[0], stop_pt[1], st_pt[0], st_pt[1]) > 450.0:
            continue
        dx, dy = meters_xy(base_stop_pt[0], base_stop_pt[1], stop_pt[0], stop_pt[1])
        rad = math.radians(base_brg)
        if abs(dx * math.sin(rad) + dy * math.cos(rad)) > 260.0:
            continue
        cost = (fwd_d.get(eid, 0.0) if in_ctx else 0.0) + (bwd_d.get(eid, 0.0) if out_ctx else 0.0)
        scored.append((cost, eid, (round(stop_pt[0], 6), round(stop_pt[1], 6))))

    scored.sort(key=lambda item: (item[0], item[1]))
    bank: List[dict] = []
    for cost, eid, stop_pt in scored:
        if any(_same_physical_track(stop_pt, item['stopPt'], base_brg) for item in bank):
            continue
        in_poly = out_poly = None
        if in_ctx is not None:
            in_eid, in_pt, prev_pt, in_brg, base_in_len = in_ctx
            in_seq = _reconstruct_edge_seq(fwd_p, eid, reverse_out=False)
            in_poly = _build_half_poly(graph, in_seq, in_pt, stop_pt, [st_pt])
            if in_poly is None:
                continue
            in_len = polyline_length_m(in_poly)
            if in_len < 120.0 or abs(in_len - base_in_len) > MAX_DETOUR_M:
                continue
            if angle_diff(in_brg, chord_bearing_from_start(in_poly, target_m=min(80.0, in_len))) > 55.0:
                continue
            if _has_sharp_interior_zfold([prev_pt, *in_poly]):
                continue
        if out_ctx is not None:
            out_eid, out_pt, next_pt, out_brg, base_out_len = out_ctx
            out_seq = _reconstruct_edge_seq(bwd_p, eid, reverse_out=True)
            out_poly = _build_half_poly(graph, out_seq, stop_pt, out_pt, [st_pt])
            if out_poly is None:
                continue
            out_len = polyline_length_m(out_poly)
            if out_len < 120.0 or abs(out_len - base_out_len) > MAX_DETOUR_M:
                continue
            if angle_diff(out_brg, chord_bearing_to_end(out_poly, target_m=min(80.0, out_len))) > 55.0:
                continue
            if _has_sharp_interior_zfold([*out_poly, next_pt]):
                continue
        if in_poly is not None and out_poly is not None:
            b_in_end = chord_bearing_to_end(in_poly, target_m=min(80.0, polyline_length_m(in_poly)))
            b_out_st = chord_bearing_from_start(out_poly, target_m=min(80.0, polyline_length_m(out_poly)))
            if angle_diff(b_in_end, b_out_st) > 45.0:
                continue
            if _has_sharp_interior_zfold([*in_poly[-4:], *out_poly[1:5]]):
                continue
        bank.append({
            'eid': eid,
            'stopPt': stop_pt,
            'cost': cost,
            'inPoly': in_poly,
            'outPoly': out_poly,
        })
        if len(bank) >= MAX_PLATFORMS_PER_CORRIDOR:
            break
    return bank


def _find_vertex_at_d(ds: Sequence[float], target_d: float, i0: int, i1: int) -> int:
    lo, hi = i0, i1
    while lo < hi:
        mid = (lo + hi) // 2
        if ds[mid] < target_d:
            lo = mid + 1
        else:
            hi = mid
    if lo > i0 and abs(ds[lo - 1] - target_d) < abs(ds[lo] - target_d):
        return lo - 1
    return lo


def _local_bearing(coords: Sequence[Tuple[float, float]], idx: int, forward: bool) -> Optional[float]:
    n = len(coords)
    if forward:
        for k in range(idx + 1, min(n, idx + 8)):
            if dist_m(coords[idx][0], coords[idx][1], coords[k][0], coords[k][1]) >= 10.0:
                return bearing_deg(coords[idx][0], coords[idx][1], coords[k][0], coords[k][1])
    else:
        for k in range(idx - 1, max(-1, idx - 8), -1):
            if dist_m(coords[k][0], coords[k][1], coords[idx][0], coords[idx][1]) >= 10.0:
                return bearing_deg(coords[k][0], coords[k][1], coords[idx][0], coords[idx][1])
    return None


def _reparam_segment(pts: Sequence[Tuple[float, float]], d_start: float, d_end: float) -> List[float]:
    cum = polyline_cum_m(pts)
    tot = cum[-1]
    if tot <= 1e-6 or len(pts) <= 1:
        n = max(1, len(pts) - 1)
        return [round(d_start + (d_end - d_start) * k / n, 2) for k in range(len(pts))]
    out = [round(d_start + (d_end - d_start) * (c / tot), 2) for c in cum]
    out[0] = round(d_start, 2)
    out[-1] = round(d_end, 2)
    for i in range(1, len(out)):
        if out[i] < out[i - 1]:
            out[i] = out[i - 1]
    return out


def _apply_platform_splice(
    ds: List[float],
    coords: List[Tuple[float, float]],
    spans: List[List],
    legs: Optional[List[Optional[List[int]]]],
    v_in: Optional[int],
    v_stop: int,
    v_out: Optional[int],
    in_poly: Optional[List[Tuple[float, float]]],
    out_poly: Optional[List[Tuple[float, float]]],
) -> bool:
    """Splice replacement half-polylines into (ds, coords, spans, legs) preserving exact stop ds."""
    rep_start = v_in if v_in is not None else v_stop
    rep_end = v_out if v_out is not None else v_stop
    if rep_end <= rep_start:
        return False

    new_coords: List[Tuple[float, float]] = []
    new_ds: List[float] = []
    new_stop_rel = 0
    if in_poly is not None and v_in is not None:
        in_ds = _reparam_segment(in_poly, ds[v_in], ds[v_stop])
        new_coords.extend(in_poly)
        new_ds.extend(in_ds)
        new_stop_rel = len(new_coords) - 1
    if out_poly is not None and v_out is not None:
        out_ds = _reparam_segment(out_poly, ds[v_stop], ds[v_out])
        if new_coords:
            new_coords.extend(out_poly[1:])
            new_ds.extend(out_ds[1:])
        else:
            new_coords.extend(out_poly)
            new_ds.extend(out_ds)
            new_stop_rel = 0
    if len(new_coords) < 2:
        return False

    # Validate zero-dd jumps and interior Z-folds across stitch boundaries before mutating.
    lo_chk = max(0, rep_start - 2)
    hi_chk = min(len(coords), rep_end + 3)
    chk_coords = coords[lo_chk:rep_start] + new_coords + coords[rep_end + 1:hi_chk]
    chk_ds = ds[lo_chk:rep_start] + new_ds + ds[rep_end + 1:hi_chk]
    for a_c, b_c, a_d, b_d in zip(chk_coords, chk_coords[1:], chk_ds, chk_ds[1:]):
        if b_d - a_d <= 0.001 and dist_m(a_c[0], a_c[1], b_c[0], b_c[1]) > 1.8:
            return False
    if _has_sharp_interior_zfold(chk_coords):
        return False

    new_stop_idx = rep_start + new_stop_rel
    delta_total = len(new_coords) - (rep_end - rep_start + 1)

    def remap(idx: int) -> int:
        if idx <= rep_start:
            return idx
        if idx == v_stop:
            return new_stop_idx
        if idx >= rep_end:
            return idx + delta_total
        return new_stop_idx

    coords[rep_start:rep_end + 1] = new_coords
    ds[rep_start:rep_end + 1] = new_ds
    for sp in spans:
        sp[0] = remap(sp[0])
        sp[1] = remap(sp[1])
    if legs is not None:
        for leg in legs:
            if leg is not None:
                leg[0] = remap(leg[0])
                leg[1] = remap(leg[1])
    return True


def _overlap_seconds(intervals: Sequence[Tuple[int, int, int]], start: int, end: int, day_mask: int) -> Tuple[int, int]:
    ov_sec = 0
    ov_cnt = 0
    for s, e, m in intervals:
        if not (m & day_mask):
            continue
        ov = min(e, end) - max(s, start)
        if ov > 0:
            ov_sec += ov
            ov_cnt += 1
    return ov_sec, ov_cnt


def _parse_sec(text: Optional[str]) -> Optional[int]:
    if not text:
        return None
    parts = text.split(':')
    if len(parts) != 3:
        return None
    return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])


def _load_dispatch_inputs(trains_db: Path, relations_db: Path):
    with closing(sqlite3.connect(f'{trains_db.as_uri()}?mode=ro', uri=True)) as db:
        stop_pos = {r[0]: (float(r[1]), float(r[2])) for r in db.execute(
            'SELECT id, lon, lat FROM stops WHERE lon IS NOT NULL AND lat IS NOT NULL'
        )}
        service_masks: Dict[str, int] = collections.defaultdict(int)
        all_days = sorted({r[0] for r in db.execute('SELECT DISTINCT date FROM dates WHERE kind=1')})
        day_bit = {d: 1 << idx for idx, d in enumerate(all_days)}
        for svc, d in db.execute('SELECT service, date FROM dates WHERE kind=1'):
            service_masks[svc] |= day_bit.get(d, 0)
        trips_meta = {r[0]: (r[1], r[2]) for r in db.execute('SELECT id, service, shape FROM trips')}
        trip_stops: Dict[str, List[Tuple[str, int, int]]] = collections.defaultdict(list)
        for tid, st_id, arr_s, dep_s in db.execute(
            'SELECT trip, station, arrival, departure FROM times ORDER BY trip, seq'
        ):
            a = _parse_sec(arr_s)
            d = _parse_sec(dep_s)
            if a is not None and d is not None:
                trip_stops[tid].append((st_id, a, d))

    trip_anchors: Dict[str, List[Optional[float]]] = {}
    with closing(sqlite3.connect(f'{relations_db.as_uri()}?mode=ro', uri=True)) as rdb:
        for tid, ablob in rdb.execute('SELECT trip, anchors FROM profiles WHERE anchors IS NOT NULL'):
            trip_anchors[tid] = unpack_blob(ablob)
    return stop_pos, service_masks, trips_meta, trip_stops, trip_anchors


def _find_enclosing_spans(spans: Sequence[Sequence], v_stop: int, kind: str):
    span_in = span_out = None
    for sp in spans:
        i0, i1, _, _, flg = sp
        if not (flg & FLAG_OSM_ROUTED):
            continue
        if kind != 'origin' and i0 < v_stop <= i1:
            span_in = sp
        if kind != 'terminal' and i0 <= v_stop < i1:
            span_out = sp
    if kind == 'through':
        if span_in is None or span_out is None:
            return None, None
        if span_in is not span_out and span_in[1] != span_out[0]:
            return None, None
    elif kind == 'origin' and span_out is None:
        return None, None
    elif kind == 'terminal' and span_in is None:
        return None, None
    return span_in, span_out


def _step_toward(a: Tuple[float, float], b: Tuple[float, float], meters: float = 15.0) -> Tuple[float, float]:
    d = dist_m(a[0], a[1], b[0], b[1])
    if d <= 1e-6:
        return a
    f = min(0.25, meters / d)
    return (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f)


def _collect_station_events(
    graph: OsmRailGraph,
    rev_adj: Sequence[Sequence[Tuple[int, float]]],
    multi_hubs: set,
    stop_pos: Dict[str, Tuple[float, float]],
    service_masks: Dict[str, int],
    trips_meta: Dict[str, Tuple[str, Optional[str]]],
    trip_stops: Dict[str, List[Tuple[str, int, int]]],
    trip_anchors: Dict[str, List[Optional[float]]],
    trip_class_map: Dict[str, str],
    shape_routes: Dict[str, Tuple[List[float], List[Tuple[float, float]], List[List], Optional[List], int, int]],
):
    bank_cache: Dict[Tuple, List[dict]] = {}
    station_events: Dict[str, List[dict]] = collections.defaultdict(list)
    pinned_events: Dict[str, List[Tuple[Tuple[float, float], int, int, int]]] = collections.defaultdict(list)
    station_ref_brg: Dict[str, float] = {}

    for tid, (svc, raw_shape) in trips_meta.items():
        sid = raw_shape or f'inferred:{tid}'
        base = shape_routes.get(sid)
        stops = trip_stops.get(tid)
        anchors = trip_anchors.get(tid)
        day_mask = service_masks.get(svc, 0)
        if not base or not stops or not anchors or not day_mask or len(anchors) != len(stops):
            continue
        ds, coords, spans, _, _, oflag = base
        if not oflag or len(coords) < 4:
            continue
        tier = trip_class_map.get(tid, 'conv')
        n_stops = len(stops)
        for s_idx, (st_id, arr_s, dep_s) in enumerate(stops):
            if st_id not in multi_hubs or anchors[s_idx] is None:
                continue
            kind = 'origin' if s_idx == 0 else ('terminal' if s_idx == n_stops - 1 else 'through')
            if kind == 'through' and dep_s <= arr_s:
                continue
            stop_d = float(anchors[s_idx])
            v_stop = _find_vertex_at_d(ds, stop_d, 0, len(ds) - 1)
            if abs(ds[v_stop] - stop_d) > 4.0:
                continue
            if kind == 'origin':
                occ_s, occ_e, prio = dep_s - 150, dep_s + 60, 0
            elif kind == 'terminal':
                occ_s, occ_e, prio = arr_s - 45, arr_s + 270, 1
            else:
                occ_s, occ_e, prio = arr_s - 45, dep_s + 60, 0
            pin = (coords[v_stop], occ_s, occ_e, day_mask)

            span_in, span_out = _find_enclosing_spans(spans, v_stop, kind)
            if (kind != 'origin' and span_in is None) or (kind != 'terminal' and span_out is None):
                pinned_events[st_id].append(pin)
                continue

            v_in = v_out = None
            in_ctx = out_ctx = None
            if span_in is not None:
                in_off = min(2200.0, (stop_d - ds[span_in[0]]) * 0.42)
                if in_off < 450.0:
                    pinned_events[st_id].append(pin)
                    continue
                v_in = _find_vertex_at_d(ds, stop_d - in_off, span_in[0], v_stop)
                if v_in <= span_in[0] or v_in >= v_stop:
                    pinned_events[st_id].append(pin)
                    continue
                in_brg = _local_bearing(coords, v_in, forward=True)
                in_probe = _step_toward(coords[v_in], coords[v_in - 1], 5.0)
                in_eid = _nearest_directed_edge(graph, in_probe, in_brg) if in_brg is not None else None
                if in_brg is None or in_eid is None:
                    pinned_events[st_id].append(pin)
                    continue
                in_ctx = (in_eid, coords[v_in], coords[v_in - 1], in_brg, polyline_length_m(coords[v_in:v_stop + 1]))

            if span_out is not None:
                out_off = min(2200.0, (ds[span_out[1]] - stop_d) * 0.42)
                if out_off < 450.0:
                    pinned_events[st_id].append(pin)
                    continue
                v_out = _find_vertex_at_d(ds, stop_d + out_off, v_stop, span_out[1])
                if v_out <= v_stop or v_out >= span_out[1]:
                    pinned_events[st_id].append(pin)
                    continue
                out_brg = _local_bearing(coords, v_out, forward=False)
                out_probe = _step_toward(coords[v_out], coords[v_out + 1], 5.0)
                out_eid = _nearest_directed_edge(graph, out_probe, out_brg) if out_brg is not None else None
                if out_brg is None or out_eid is None:
                    pinned_events[st_id].append(pin)
                    continue
                out_ctx = (out_eid, coords[v_out], coords[v_out + 1], out_brg, polyline_length_m(coords[v_stop:v_out + 1]))

            lo_guard = ds[v_in] if v_in is not None else stop_d
            hi_guard = ds[v_out] if v_out is not None else stop_d
            if any(k != s_idx and a is not None and lo_guard + 1.0 < a < hi_guard - 1.0 for k, a in enumerate(anchors)):
                pinned_events[st_id].append(pin)
                continue

            b_in_stop = _local_bearing(coords, v_stop, forward=False) if v_in is not None else None
            b_out_stop = _local_bearing(coords, v_stop, forward=True) if v_out is not None else None
            if b_in_stop is not None and b_out_stop is not None and angle_diff(b_in_stop, b_out_stop) > 65.0:
                pinned_events[st_id].append(pin)
                continue
            base_brg = b_in_stop if b_in_stop is not None else b_out_stop
            if base_brg is None:
                pinned_events[st_id].append(pin)
                continue

            ckey = (
                st_id, tier, kind,
                in_ctx[0] if in_ctx else -1,
                out_ctx[0] if out_ctx else -1,
                round(in_ctx[1][0], 5) if in_ctx else 0,
                round(in_ctx[1][1], 5) if in_ctx else 0,
                round(out_ctx[1][0], 5) if out_ctx else 0,
                round(out_ctx[1][1], 5) if out_ctx else 0,
                int(round(base_brg / 10.0)) % 36,
            )
            if ckey not in bank_cache:
                bank_cache[ckey] = _build_corridor_bank(
                    graph, rev_adj, kind, tier, stop_pos[st_id], coords[v_stop], base_brg, in_ctx, out_ctx,
                )
            bank = bank_cache[ckey]
            if len(bank) < 2:
                pinned_events[st_id].append(pin)
                continue

            station_ref_brg.setdefault(st_id, base_brg)
            station_events[st_id].append({
                'trip': tid, 'shape': sid, 'vIn': v_in, 'vStop': v_stop, 'vOut': v_out,
                'basePt': coords[v_stop], 'baseBrg': base_brg, 'occS': occ_s, 'occE': occ_e,
                'dayMask': day_mask, 'prio': prio, 'bank': bank,
            })
    return bank_cache, station_events, pinned_events, station_ref_brg


def _color_and_splice_trips(
    station_events: Dict[str, List[dict]],
    pinned_events: Dict[str, List[Tuple[Tuple[float, float], int, int, int]]],
    station_ref_brg: Dict[str, float],
    trips_meta: Dict[str, Tuple[str, Optional[str]]],
    shape_routes: Dict[str, Tuple[List[float], List[Tuple[float, float]], List[List], Optional[List], int, int]],
):
    trip_splices: Dict[str, List[Tuple[Optional[int], int, Optional[int], dict]]] = collections.defaultdict(list)
    conflicts_resolved = visits_reassigned = dispatched_hubs = 0

    for st_id, events in station_events.items():
        ref_brg = station_ref_brg[st_id]
        track_slots: List[Tuple[float, float]] = []

        def slot_for(pt: Tuple[float, float]) -> int:
            for idx, rep in enumerate(track_slots):
                if _same_physical_track(pt, rep, ref_brg):
                    return idx
            track_slots.append(pt)
            return len(track_slots) - 1

        events.sort(key=lambda ev: (ev['occS'], ev['prio'], -(ev['occE'] - ev['occS']), ev['trip']))
        occupied: Dict[int, List[Tuple[int, int, int]]] = collections.defaultdict(list)
        for pin_pt, pin_s, pin_e, pin_mask in pinned_events.get(st_id, ()):
            occupied[slot_for(pin_pt)].append((pin_s, pin_e, pin_mask))
        hub_changed = False

        for ev in events:
            base_slot = slot_for(ev['basePt'])
            base_ov_sec, _ = _overlap_seconds(occupied[base_slot], ev['occS'], ev['occE'], ev['dayMask'])
            if base_ov_sec == 0:
                occupied[base_slot].append((ev['occS'], ev['occE'], ev['dayMask']))
                continue

            best_cand = None
            best_slot = base_slot
            best_score = (base_ov_sec, 999, 1e18)
            for cand in ev['bank']:
                c_slot = slot_for(cand['stopPt'])
                if c_slot == base_slot:
                    continue
                ov_sec, ov_cnt = _overlap_seconds(occupied[c_slot], ev['occS'], ev['occE'], ev['dayMask'])
                score = (ov_sec, ov_cnt, cand['cost'])
                if score < best_score:
                    best_score = score
                    best_cand = cand
                    best_slot = c_slot
                    if ov_sec == 0:
                        break
            occupied[best_slot].append((ev['occS'], ev['occE'], ev['dayMask']))
            if best_cand is not None:
                trip_splices[ev['trip']].append((ev['vIn'], ev['vStop'], ev['vOut'], best_cand))
                visits_reassigned += 1
                hub_changed = True
                if best_score[0] == 0:
                    conflicts_resolved += 1
        if hub_changed:
            dispatched_hubs += 1

    trip_routes: Dict[str, Tuple[List[float], List[Tuple[float, float]], List[List], Optional[List], int, int]] = {}
    splices_applied = 0
    for tid, ops in trip_splices.items():
        sid = trips_meta[tid][1] or f'inferred:{tid}'
        base_ds, base_coords, base_spans, base_legs, dflag, oflag = shape_routes[sid]
        ods = list(base_ds)
        ocoords = list(base_coords)
        ospans = [list(sp) for sp in base_spans]
        olegs = [list(lg) if lg is not None else None for lg in base_legs] if base_legs is not None else None
        applied_any = False
        ops.sort(key=lambda item: item[1], reverse=True)
        prev_lo = len(ocoords) + 1
        for v_in, v_stop, v_out, cand in ops:
            hi = v_out if v_out is not None else v_stop
            lo = v_in if v_in is not None else v_stop
            if hi >= prev_lo:
                continue
            in_poly = [ocoords[v_in], *cand['inPoly'][1:]] if (cand['inPoly'] is not None and v_in is not None) else None
            out_poly = [*cand['outPoly'][:-1], ocoords[v_out]] if (cand['outPoly'] is not None and v_out is not None) else None
            if _apply_platform_splice(ods, ocoords, ospans, olegs, v_in, v_stop, v_out, in_poly, out_poly):
                applied_any = True
                splices_applied += 1
                prev_lo = lo
        if applied_any:
            trip_routes[f'trip:{tid}'] = (ods, ocoords, ospans, olegs, dflag, oflag)
    return trip_routes, dispatched_hubs, visits_reassigned, splices_applied, conflicts_resolved


def dispatch_hub_platforms(
    graph: OsmRailGraph,
    trains_db: Path,
    relations_db: Path,
    trip_class_map: Dict[str, str],
    shape_routes: Dict[str, Tuple[List[float], List[Tuple[float, float]], List[List], Optional[List], int, int]],
) -> Tuple[Dict[str, Tuple[List[float], List[Tuple[float, float]], List[List], Optional[List], int, int]], dict]:
    """Spread time-overlapping trains at multi-platform hubs across physically connected OSM platforms."""
    t0 = time.monotonic()
    stop_pos, service_masks, trips_meta, trip_stops, trip_anchors = _load_dispatch_inputs(trains_db, relations_db)
    multi_hubs = {
        st_id for st_id, (slon, slat) in stop_pos.items()
        if len({
            eid // 2
            for _, _, eid in graph.nearby_edges(slon, slat, 650.0)
            if graph.edges[eid].is_platform and _project_point(graph.edges[eid].coords, (slon, slat))[0] <= 650.0
        }) >= 2
    }
    rev_adj = _build_rev_turn_adj(graph)
    bank_cache, station_events, pinned_events, station_ref_brg = _collect_station_events(
        graph, rev_adj, multi_hubs, stop_pos, service_masks, trips_meta,
        trip_stops, trip_anchors, trip_class_map, shape_routes,
    )
    trip_routes, dispatched_hubs, visits_reassigned, splices_applied, conflicts_resolved = _color_and_splice_trips(
        station_events, pinned_events, station_ref_brg, trips_meta, shape_routes,
    )
    metrics = {
        'dispatchHubs': dispatched_hubs,
        'dispatchCorridors': len(bank_cache),
        'dispatchVisitsReassigned': visits_reassigned,
        'dispatchSplicesApplied': splices_applied,
        'dispatchConflictsResolved': conflicts_resolved,
        'dispatchTripsOverridden': len(trip_routes),
        'dispatchSeconds': round(time.monotonic() - t0, 2),
    }
    return trip_routes, metrics
