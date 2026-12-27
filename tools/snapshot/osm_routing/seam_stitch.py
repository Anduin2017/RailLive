"""Unified bidirectional station-seam stitching across shape_routes and display_routes."""
from __future__ import annotations

import collections
from contextlib import closing
import heapq
from pathlib import Path
import sqlite3
import time
from typing import Dict, List, Optional, Sequence, Tuple

from .geometry import (
    FLAG_OSM_ROUTED,
    angle_diff,
    chord_bearing_from_start,
    chord_bearing_to_end,
    dist_m,
    polyline_length_m,
    unpack_blob,
)
from .graph import OsmRailGraph
from .platform_dispatch import (
    _build_half_poly,
    _find_vertex_at_d,
    _local_bearing,
    _nearest_directed_edge,
    _project_point,
    _reconstruct_edge_seq,
    _reparam_segment,
    _step_toward,
)
from .station_splice import _has_sharp_interior_zfold, _throat_edge_cost

SEAM_MIN_GAP_M = 1.5
SEAM_MAX_GAP_M = 500.0
SEAM_MAX_ANGLE_DEG = 70.0
SEAM_TIERS: Tuple[Tuple[float, float], ...] = ((2200.0, 4800.0), (5500.0, 9500.0))


def _dijkstra_bounded(
    graph: OsmRailGraph,
    adj: Sequence[Sequence[Tuple[int, float]]],
    start_eid: int,
    tier: str,
    allow_r: bool,
    allow_hsr: bool,
    cap_m: float,
    max_visits: int = 2600,
    target_eid: Optional[int] = None,
) -> Tuple[Dict[int, float], Dict[int, Optional[int]]]:
    dist: Dict[int, float] = {start_eid: 0.0}
    parent: Dict[int, Optional[int]] = {start_eid: None}
    heap: List[Tuple[float, int]] = [(0.0, start_eid)]
    visited = 0
    while heap and visited < max_visits:
        c, eid = heapq.heappop(heap)
        if c > dist.get(eid, 1e18) + 1e-6 or c > cap_m:
            continue
        if target_eid is not None and eid == target_eid:
            break
        visited += 1
        for nxt_id, tp in adj[eid]:
            ec = _throat_edge_cost(tier, graph.edges[nxt_id], allow_r, allow_hsr)
            if ec is None:
                continue
            nc = c + tp + ec
            if nc < dist.get(nxt_id, 1e18) and nc <= cap_m:
                dist[nxt_id] = nc
                parent[nxt_id] = eid
                heapq.heappush(heap, (nc, nxt_id))
    return dist, parent


def _allow_flags(graph: OsmRailGraph, tier: str, eids: Sequence[int]) -> Tuple[bool, bool]:
    allow_r = tier != 'hsr_strict'
    allow_hsr = tier != 'conv'
    for eid in eids:
        rt = graph.edges[eid].rail_type
        allow_r = allow_r or rt == 'R'
        allow_hsr = allow_hsr or rt == 'HSR'
    return allow_r, allow_hsr


def _validate_half(
    poly: Optional[List[Tuple[float, float]]],
    orig_len: float,
    ref_brg: float,
    ctx_pt: Tuple[float, float],
    is_in: bool,
    extra_detour_m: float,
) -> bool:
    if poly is None or len(poly) < 2:
        return False
    plen = polyline_length_m(poly)
    if plen < 50.0 or abs(plen - orig_len) > max(extra_detour_m, 0.25 * orig_len):
        return False
    chk_brg = chord_bearing_from_start(poly, target_m=min(80.0, plen)) if is_in else chord_bearing_to_end(poly, target_m=min(80.0, plen))
    if angle_diff(ref_brg, chk_brg) > 60.0:
        return False
    chk_pts = [ctx_pt, *poly] if is_in else [*poly, ctx_pt]
    return not _has_sharp_interior_zfold(chk_pts)


def _solve_direct_bend(
    graph: OsmRailGraph,
    adj: Sequence[Sequence[Tuple[int, float]]],
    start_eid: int,
    target_eid: int,
    start_pt: Tuple[float, float],
    end_pt: Tuple[float, float],
    ctx_pt: Tuple[float, float],
    ref_brg: float,
    target_brg: float,
    orig_len: float,
    st_pt: Tuple[float, float],
    tier: str,
    cap_m: float,
    is_in: bool,
    cache: Dict[Tuple, Optional[List[Tuple[float, float]]]],
) -> Optional[List[Tuple[float, float]]]:
    ckey = (
        'in' if is_in else 'out', start_eid, target_eid,
        round(start_pt[0], 5), round(start_pt[1], 5),
        round(end_pt[0], 5), round(end_pt[1], 5), tier, int(cap_m),
    )
    if ckey in cache:
        return cache[ckey]
    allow_r, allow_hsr = _allow_flags(graph, tier, (start_eid, target_eid))
    dist, parent = _dijkstra_bounded(graph, adj, start_eid, tier, allow_r, allow_hsr, cap_m, target_eid=target_eid)
    poly: Optional[List[Tuple[float, float]]] = None
    if target_eid in dist:
        seq = _reconstruct_edge_seq(parent, target_eid, reverse_out=not is_in)
        cand = _build_half_poly(graph, seq, start_pt, end_pt, [st_pt])
        if _validate_half(cand, orig_len, ref_brg, ctx_pt, is_in, 450.0 if is_in else 600.0):
            assert cand is not None
            clen = polyline_length_m(cand)
            end_b = chord_bearing_to_end(cand, target_m=min(80.0, clen)) if is_in else chord_bearing_from_start(cand, target_m=min(80.0, clen))
            if angle_diff(end_b, target_brg) <= 60.0:
                poly = cand
    cache[ckey] = poly
    return poly


def _solve_common_platform(
    graph: OsmRailGraph,
    rev_adj: Sequence[Sequence[Tuple[int, float]]],
    in_ctx: Tuple[int, Tuple[float, float], Tuple[float, float], float, float],
    out_ctx: Tuple[int, Tuple[float, float], Tuple[float, float], float, float],
    st_pt: Tuple[float, float],
    mid_stop_pt: Tuple[float, float],
    base_brg: float,
    tier: str,
    cap_m: float,
    cache: Dict[Tuple, Optional[Tuple[List[Tuple[float, float]], List[Tuple[float, float]]]]],
) -> Optional[Tuple[List[Tuple[float, float]], List[Tuple[float, float]]]]:
    in_eid, in_pt, in_prev, in_brg, orig_in_len = in_ctx
    out_eid, out_pt, out_next, out_brg, orig_out_len = out_ctx
    ckey = (
        in_eid, out_eid,
        round(in_pt[0], 5), round(in_pt[1], 5),
        round(out_pt[0], 5), round(out_pt[1], 5),
        round(st_pt[0], 4), round(st_pt[1], 4), tier, int(cap_m),
    )
    if ckey in cache:
        return cache[ckey]

    allow_r, allow_hsr = _allow_flags(graph, tier, (in_eid, out_eid))
    fwd_d, fwd_p = _dijkstra_bounded(graph, graph.turn_adj, in_eid, tier, allow_r, allow_hsr, cap_m)
    bwd_d, bwd_p = _dijkstra_bounded(graph, rev_adj, out_eid, tier, allow_r, allow_hsr, cap_m)

    candidates: List[Tuple[int, float, int, Tuple[float, float]]] = []
    for eid in fwd_d:
        if eid not in bwd_d:
            continue
        e = graph.edges[eid]
        if angle_diff(e.out_bearing, base_brg) > 55.0:
            continue
        if _project_point(e.coords, st_pt)[0] > 650.0:
            continue
        _, stop_pt = _project_point(e.coords, mid_stop_pt)
        if dist_m(stop_pt[0], stop_pt[1], st_pt[0], st_pt[1]) > 550.0:
            continue
        candidates.append((0 if e.is_platform else 1, fwd_d[eid] + bwd_d[eid], eid, (round(stop_pt[0], 6), round(stop_pt[1], 6))))

    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    result: Optional[Tuple[List[Tuple[float, float]], List[Tuple[float, float]]]] = None
    for _, _, eid, stop_pt in candidates[:12]:
        in_seq = _reconstruct_edge_seq(fwd_p, eid, reverse_out=False)
        out_seq = _reconstruct_edge_seq(bwd_p, eid, reverse_out=True)
        in_poly = _build_half_poly(graph, in_seq, in_pt, stop_pt, [st_pt])
        if not _validate_half(in_poly, orig_in_len, in_brg, in_prev, True, 500.0):
            continue
        out_poly = _build_half_poly(graph, out_seq, stop_pt, out_pt, [st_pt])
        if not _validate_half(out_poly, orig_out_len, out_brg, out_next, False, 650.0):
            continue
        assert in_poly is not None and out_poly is not None
        b_in_e = chord_bearing_to_end(in_poly, target_m=min(80.0, polyline_length_m(in_poly)))
        b_out_s = chord_bearing_from_start(out_poly, target_m=min(80.0, polyline_length_m(out_poly)))
        if angle_diff(b_in_e, b_out_s) > 55.0:
            continue
        if _has_sharp_interior_zfold([*in_poly[-4:], *out_poly[1:5]]):
            continue
        result = (in_poly, out_poly)
        break
    cache[ckey] = result
    return result


def _check_stitch_safe(
    coords: Sequence[Tuple[float, float]],
    ds: Sequence[float],
    rep_start: int,
    rep_end: int,
    new_coords: Sequence[Tuple[float, float]],
    new_ds: Sequence[float],
) -> bool:
    lo = max(0, rep_start - 2)
    hi = min(len(coords), rep_end + 3)
    chk_c = list(coords[lo:rep_start]) + list(new_coords) + list(coords[rep_end + 1:hi])
    chk_d = list(ds[lo:rep_start]) + list(new_ds) + list(ds[rep_end + 1:hi])
    for a_c, b_c, a_d, b_d in zip(chk_c, chk_c[1:], chk_d, chk_d[1:]):
        if b_d - a_d <= 0.001 and dist_m(a_c[0], a_c[1], b_c[0], b_c[1]) > 1.8:
            return False
    return not _has_sharp_interior_zfold(chk_c)


def _apply_range_replace(
    ds: List[float],
    coords: List[Tuple[float, float]],
    spans: List[List],
    legs: Optional[List[Optional[List[int]]]],
    rep_start: int,
    rep_end: int,
    new_coords: List[Tuple[float, float]],
    new_ds: List[float],
    pivot_old_set: Sequence[int],
    pivot_new_idx: int,
) -> bool:
    if rep_end <= rep_start or len(new_coords) < 2:
        return False
    if not _check_stitch_safe(coords, ds, rep_start, rep_end, new_coords, new_ds):
        return False
    delta = len(new_coords) - (rep_end - rep_start + 1)
    pivots = set(pivot_old_set)

    def remap(idx: int) -> int:
        if idx in pivots:
            return pivot_new_idx
        if idx <= rep_start:
            return idx
        if idx >= rep_end:
            return idx + delta
        return pivot_new_idx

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


def _apply_tail_splice(
    ds: List[float],
    coords: List[Tuple[float, float]],
    spans: List[List],
    legs: Optional[List[Optional[List[int]]]],
    v_in: int,
    v_stop: int,
    in_poly: Sequence[Tuple[float, float]],
) -> bool:
    pinned = [coords[v_in], *in_poly[1:]]
    new_ds = _reparam_segment(pinned, ds[v_in], ds[v_stop])
    return _apply_range_replace(ds, coords, spans, legs, v_in, v_stop, pinned, new_ds, (v_stop,), v_in + len(pinned) - 1)


def _apply_head_splice(
    ds: List[float],
    coords: List[Tuple[float, float]],
    spans: List[List],
    legs: Optional[List[Optional[List[int]]]],
    v_stop: int,
    v_out: int,
    out_poly: Sequence[Tuple[float, float]],
) -> bool:
    pinned = [*out_poly[:-1], coords[v_out]]
    new_ds = _reparam_segment(pinned, ds[v_stop], ds[v_out])
    return _apply_range_replace(ds, coords, spans, legs, v_stop, v_out, pinned, new_ds, (v_stop,), v_stop)


def _apply_disjoint_bridge(
    ds: List[float],
    coords: List[Tuple[float, float]],
    spans: List[List],
    legs: Optional[List[Optional[List[int]]]],
    v_in: int,
    v_a: int,
    v_b: int,
    v_out: int,
    in_poly: Sequence[Tuple[float, float]],
    out_poly: Sequence[Tuple[float, float]],
) -> bool:
    in_p = [coords[v_in], *in_poly[1:]]
    out_p = [*out_poly[:-1], coords[v_out]]
    in_ds = _reparam_segment(in_p, ds[v_in], ds[v_a])
    out_ds = _reparam_segment(out_p, ds[v_b], ds[v_out])
    merged_c = in_p + out_p[1:]
    merged_d = in_ds + out_ds[1:]
    new_stop = v_in + len(in_p) - 1
    return _apply_range_replace(ds, coords, spans, legs, v_in, v_out, merged_c, merged_d, (v_a, v_b), new_stop)


def _make_in_ctx(
    graph: OsmRailGraph,
    ds: Sequence[float],
    coords: Sequence[Tuple[float, float]],
    i0: int,
    v_stop: int,
    min_d: float,
    off_m: float,
) -> Optional[Tuple[int, Tuple[int, Tuple[float, float], Tuple[float, float], float, float]]]:
    avail = ds[v_stop] - max(ds[i0], min_d)
    use_off = min(off_m, avail * 0.40)
    if use_off < 300.0:
        return None
    v_in = _find_vertex_at_d(ds, ds[v_stop] - use_off, i0, v_stop)
    if v_in <= i0 or v_in >= v_stop:
        return None
    in_brg = _local_bearing(coords, v_in, forward=True)
    if in_brg is None:
        return None
    in_eid = _nearest_directed_edge(graph, _step_toward(coords[v_in], coords[v_in - 1], 5.0), in_brg, max_dist_m=15.0)
    if in_eid is None:
        return None
    return v_in, (in_eid, coords[v_in], coords[v_in - 1], in_brg, polyline_length_m(coords[v_in:v_stop + 1]))


def _make_out_ctx(
    graph: OsmRailGraph,
    ds: Sequence[float],
    coords: Sequence[Tuple[float, float]],
    v_stop: int,
    i1: int,
    max_d: float,
    off_m: float,
) -> Optional[Tuple[int, Tuple[int, Tuple[float, float], Tuple[float, float], float, float]]]:
    avail = min(ds[i1], max_d) - ds[v_stop]
    use_off = min(off_m, avail * 0.40)
    if use_off < 300.0:
        return None
    v_out = _find_vertex_at_d(ds, ds[v_stop] + use_off, v_stop, i1)
    if v_out <= v_stop or v_out >= i1:
        return None
    out_brg = _local_bearing(coords, v_out, forward=False)
    if out_brg is None:
        return None
    out_eid = _nearest_directed_edge(graph, _step_toward(coords[v_out], coords[v_out + 1], 5.0), out_brg, max_dist_m=15.0)
    if out_eid is None:
        return None
    return v_out, (out_eid, coords[v_out], coords[v_out + 1], out_brg, polyline_length_m(coords[v_stop:v_out + 1]))


def stitch_shape_internal_seams(
    graph: OsmRailGraph,
    rev_adj: Sequence[Sequence[Tuple[int, float]]],
    shape_tiers: Dict[str, str],
    shape_stops: Dict[str, Sequence[Tuple[float, float]]],
    shape_full_routes: Dict[str, Tuple[List[float], List[Tuple[float, float]], List[List], Optional[List], int, int]],
) -> dict:
    """Bridge remaining disjoint same-d station seams inside shape_routes via bidirectional throat search."""
    t0 = time.monotonic()
    bridge_cache: Dict[Tuple, Optional[Tuple[List[Tuple[float, float]], List[Tuple[float, float]]]]] = {}
    candidates = fixed = 0

    for sid, route in list(shape_full_routes.items()):
        ds, coords, spans, legs, dflag, oflag = route
        if not oflag or len(spans) < 2:
            continue
        tier = shape_tiers.get(sid, 'conv')
        stops = shape_stops.get(sid, ())
        ods = list(ds)
        ocoords = list(coords)
        ospans = [list(sp) for sp in spans]
        olegs = [list(lg) if lg is not None else None for lg in legs] if legs is not None else None
        changed = False

        # Process disjoint same-d seams in reverse order so earlier indices stay valid.
        for sp_idx in range(len(ospans) - 2, -1, -1):
            sp_a, sp_b = ospans[sp_idx], ospans[sp_idx + 1]
            if not (sp_a[4] & FLAG_OSM_ROUTED) or not (sp_b[4] & FLAG_OSM_ROUTED):
                continue
            if sp_a[1] + 1 != sp_b[0] or abs(sp_a[3] - sp_b[2]) > 0.15:
                continue
            v_a, v_b = sp_a[1], sp_b[0]
            gap = dist_m(ocoords[v_a][0], ocoords[v_a][1], ocoords[v_b][0], ocoords[v_b][1])
            if gap <= SEAM_MIN_GAP_M or gap > SEAM_MAX_GAP_M:
                continue
            b_in = _local_bearing(ocoords, v_a, forward=False)
            b_out = _local_bearing(ocoords, v_b, forward=True)
            if b_in is None or b_out is None or angle_diff(b_in, b_out) > SEAM_MAX_ANGLE_DEG:
                continue
            candidates += 1
            mid_pt = (0.5 * (ocoords[v_a][0] + ocoords[v_b][0]), 0.5 * (ocoords[v_a][1] + ocoords[v_b][1]))
            st_pt = min(stops, key=lambda p: dist_m(p[0], p[1], mid_pt[0], mid_pt[1])) if stops else mid_pt
            if dist_m(st_pt[0], st_pt[1], mid_pt[0], mid_pt[1]) > 600.0:
                st_pt = mid_pt
            for off_m, cap_m in SEAM_TIERS:
                in_res = _make_in_ctx(graph, ods, ocoords, sp_a[0], v_a, ods[sp_a[0]], off_m)
                out_res = _make_out_ctx(graph, ods, ocoords, v_b, sp_b[1], ods[sp_b[1]], off_m)
                if in_res is None or out_res is None:
                    continue
                v_in, in_ctx = in_res
                v_out, out_ctx = out_res
                solved = _solve_common_platform(graph, rev_adj, in_ctx, out_ctx, st_pt, mid_pt, b_in, tier, cap_m, bridge_cache)
                if solved is not None and _apply_disjoint_bridge(ods, ocoords, ospans, olegs, v_in, v_a, v_b, v_out, solved[0], solved[1]):
                    fixed += 1
                    changed = True
                    break
        if changed:
            shape_full_routes[sid] = (ods, ocoords, ospans, olegs, dflag, oflag)

    return {
        'shapeDisjointSeamsAttempted': candidates,
        'shapeDisjointSeamsBridged': fixed,
        'shapeBridgeSeconds': round(time.monotonic() - t0, 2),
    }


def _load_seam_trip_inputs(trains_db: Path, relations_db: Path):
    with closing(sqlite3.connect(f'{trains_db.as_uri()}?mode=ro', uri=True)) as db:
        stop_pos = {r[0]: (float(r[1]), float(r[2])) for r in db.execute(
            'SELECT id, lon, lat FROM stops WHERE lon IS NOT NULL AND lat IS NOT NULL'
        )}
        trip_shape = {r[0]: r[1] for r in db.execute('SELECT id, shape FROM trips')}
        trip_stops: Dict[str, List[str]] = collections.defaultdict(list)
        for tid, st_id in db.execute('SELECT trip, station FROM times ORDER BY trip, seq'):
            trip_stops[tid].append(st_id)
    trip_anchors: Dict[str, List[Optional[float]]] = {}
    with closing(sqlite3.connect(f'{relations_db.as_uri()}?mode=ro', uri=True)) as rdb:
        for tid, ablob in rdb.execute('SELECT trip, anchors FROM profiles WHERE anchors IS NOT NULL'):
            trip_anchors[tid] = unpack_blob(ablob)
    return stop_pos, trip_shape, trip_stops, trip_anchors


def _find_shape_stop_span(spans: Sequence[Sequence], v_stop: int, want_out: bool) -> Optional[Sequence]:
    for sp in spans:
        if not (sp[4] & FLAG_OSM_ROUTED):
            continue
        if want_out and sp[0] <= v_stop < sp[1]:
            return sp
        if not want_out and sp[0] < v_stop <= sp[1]:
            return sp
    return None


def _neighbor_anchor_bound(anchors: Sequence[Optional[float]], s_idx: int, forward: bool, fallback: float) -> float:
    rng = range(s_idx + 1, len(anchors)) if forward else range(s_idx - 1, -1, -1)
    for k in rng:
        if anchors[k] is not None:
            return float(anchors[k])
    return fallback


def _stitch_disp_to_shape(
    graph: OsmRailGraph,
    rev_adj: Sequence[Sequence[Tuple[int, float]]],
    disp_route: list,
    shape_route: list,
    v_stop: int,
    sp_out: Sequence,
    next_anchor_d: float,
    st_pt: Tuple[float, float],
    tier: str,
    direct_cache: dict,
    bridge_cache: dict,
) -> Tuple[bool, bool]:
    """Stitch arriving display leg into departing shape leg. Returns (disp_changed, shape_changed)."""
    d_ds, d_coords, d_spans = disp_route[0], disp_route[1], disp_route[2]
    s_ds, s_coords, s_spans, s_legs = shape_route[0], shape_route[1], shape_route[2], shape_route[3]
    if not d_spans or not (d_spans[-1][4] & FLAG_OSM_ROUTED):
        return False, False
    v_d_end = d_spans[-1][1]
    gap = dist_m(d_coords[v_d_end][0], d_coords[v_d_end][1], s_coords[v_stop][0], s_coords[v_stop][1])
    if gap <= SEAM_MIN_GAP_M or gap > SEAM_MAX_GAP_M:
        return False, False
    b_in = _local_bearing(d_coords, v_d_end, forward=False)
    b_out = _local_bearing(s_coords, v_stop, forward=True)
    if b_in is None or b_out is None or angle_diff(b_in, b_out) > SEAM_MAX_ANGLE_DEG:
        return False, False

    # Case 1: Bend only the arriving display leg directly onto the shape leg's platform track.
    target_pt = s_coords[v_stop]
    target_eid = _nearest_directed_edge(graph, _step_toward(target_pt, s_coords[v_stop + 1], 10.0), b_out, max_dist_m=15.0)
    if target_eid is not None:
        for off_m, cap_m in SEAM_TIERS:
            in_res = _make_in_ctx(graph, d_ds, d_coords, d_spans[-1][0], v_d_end, d_ds[d_spans[-1][0]], off_m)
            if in_res is None:
                continue
            v_in, (in_eid, in_pt, in_prev, in_brg, orig_in_len) = in_res
            poly = _solve_direct_bend(
                graph, graph.turn_adj, in_eid, target_eid, in_pt, target_pt, in_prev,
                in_brg, b_out, orig_in_len, st_pt, tier, cap_m, True, direct_cache,
            )
            if poly is not None and _apply_tail_splice(d_ds, d_coords, d_spans, None, v_in, v_d_end, poly):
                return True, False

    # Case 2: Bidirectional common-platform bridge (e.g., Nanjing South 京沪 -> 京沪场 -> 东联络线 -> 宁杭!).
    mid_pt = (0.5 * (d_coords[v_d_end][0] + target_pt[0]), 0.5 * (d_coords[v_d_end][1] + target_pt[1]))
    for off_m, cap_m in SEAM_TIERS:
        in_res = _make_in_ctx(graph, d_ds, d_coords, d_spans[-1][0], v_d_end, d_ds[d_spans[-1][0]], off_m)
        out_res = _make_out_ctx(graph, s_ds, s_coords, v_stop, sp_out[1], next_anchor_d, off_m)
        if in_res is None or out_res is None:
            continue
        v_in, in_ctx = in_res
        v_out, out_ctx = out_res
        solved = _solve_common_platform(graph, rev_adj, in_ctx, out_ctx, st_pt, mid_pt, b_in, tier, cap_m, bridge_cache)
        if solved is None:
            continue
        in_poly, out_poly = solved
        if not _check_stitch_safe(d_coords, d_ds, v_in, v_d_end, [d_coords[v_in], *in_poly[1:]], _reparam_segment([d_coords[v_in], *in_poly[1:]], d_ds[v_in], d_ds[v_d_end])):
            continue
        if not _check_stitch_safe(s_coords, s_ds, v_stop, v_out, [*out_poly[:-1], s_coords[v_out]], _reparam_segment([*out_poly[:-1], s_coords[v_out]], s_ds[v_stop], s_ds[v_out])):
            continue
        ok_d = _apply_tail_splice(d_ds, d_coords, d_spans, None, v_in, v_d_end, in_poly)
        ok_s = _apply_head_splice(s_ds, s_coords, s_spans, s_legs, v_stop, v_out, out_poly)
        if ok_d and ok_s:
            return True, True
    return False, False


def _stitch_shape_to_disp(
    graph: OsmRailGraph,
    rev_adj: Sequence[Sequence[Tuple[int, float]]],
    shape_route: list,
    disp_route: list,
    v_stop: int,
    sp_in: Sequence,
    prev_anchor_d: float,
    st_pt: Tuple[float, float],
    tier: str,
    direct_cache: dict,
    bridge_cache: dict,
) -> Tuple[bool, bool]:
    """Stitch arriving shape leg into departing display leg. Returns (disp_changed, shape_changed)."""
    d_ds, d_coords, d_spans = disp_route[0], disp_route[1], disp_route[2]
    s_ds, s_coords, s_spans, s_legs = shape_route[0], shape_route[1], shape_route[2], shape_route[3]
    if not d_spans or not (d_spans[0][4] & FLAG_OSM_ROUTED):
        return False, False
    v_d_start = d_spans[0][0]
    gap = dist_m(s_coords[v_stop][0], s_coords[v_stop][1], d_coords[v_d_start][0], d_coords[v_d_start][1])
    if gap <= SEAM_MIN_GAP_M or gap > SEAM_MAX_GAP_M:
        return False, False
    b_in = _local_bearing(s_coords, v_stop, forward=False)
    b_out = _local_bearing(d_coords, v_d_start, forward=True)
    if b_in is None or b_out is None or angle_diff(b_in, b_out) > SEAM_MAX_ANGLE_DEG:
        return False, False

    # Case 1: Bend only the departing display leg directly out of the shape leg's arrival platform.
    src_pt = s_coords[v_stop]
    src_eid = _nearest_directed_edge(graph, _step_toward(src_pt, s_coords[v_stop - 1], 10.0), b_in, max_dist_m=15.0)
    if src_eid is not None:
        for off_m, cap_m in SEAM_TIERS:
            out_res = _make_out_ctx(graph, d_ds, d_coords, v_d_start, d_spans[0][1], d_ds[d_spans[0][1]], off_m)
            if out_res is None:
                continue
            v_out, (out_eid, out_pt, out_next, out_brg, orig_out_len) = out_res
            poly = _solve_direct_bend(
                graph, rev_adj, out_eid, src_eid, src_pt, out_pt, out_next,
                out_brg, b_in, orig_out_len, st_pt, tier, cap_m, False, direct_cache,
            )
            if poly is not None and _apply_head_splice(d_ds, d_coords, d_spans, None, v_d_start, v_out, poly):
                return True, False

    # Case 2: Bidirectional common-platform bridge.
    mid_pt = (0.5 * (src_pt[0] + d_coords[v_d_start][0]), 0.5 * (src_pt[1] + d_coords[v_d_start][1]))
    for off_m, cap_m in SEAM_TIERS:
        in_res = _make_in_ctx(graph, s_ds, s_coords, sp_in[0], v_stop, prev_anchor_d, off_m)
        out_res = _make_out_ctx(graph, d_ds, d_coords, v_d_start, d_spans[0][1], d_ds[d_spans[0][1]], off_m)
        if in_res is None or out_res is None:
            continue
        v_in, in_ctx = in_res
        v_out, out_ctx = out_res
        solved = _solve_common_platform(graph, rev_adj, in_ctx, out_ctx, st_pt, mid_pt, b_in, tier, cap_m, bridge_cache)
        if solved is None:
            continue
        in_poly, out_poly = solved
        if not _check_stitch_safe(s_coords, s_ds, v_in, v_stop, [s_coords[v_in], *in_poly[1:]], _reparam_segment([s_coords[v_in], *in_poly[1:]], s_ds[v_in], s_ds[v_stop])):
            continue
        if not _check_stitch_safe(d_coords, d_ds, v_d_start, v_out, [*out_poly[:-1], d_coords[v_out]], _reparam_segment([*out_poly[:-1], d_coords[v_out]], d_ds[v_d_start], d_ds[v_out])):
            continue
        ok_s = _apply_tail_splice(s_ds, s_coords, s_spans, s_legs, v_in, v_stop, in_poly)
        ok_d = _apply_head_splice(d_ds, d_coords, d_spans, None, v_d_start, v_out, out_poly)
        if ok_s and ok_d:
            return True, True
    return False, False


def _stitch_disp_to_disp(
    graph: OsmRailGraph,
    rev_adj: Sequence[Sequence[Tuple[int, float]]],
    prev_disp: list,
    next_disp: list,
    st_pt: Tuple[float, float],
    tier: str,
    direct_cache: dict,
    bridge_cache: dict,
) -> bool:
    p_ds, p_coords, p_spans = prev_disp[0], prev_disp[1], prev_disp[2]
    n_ds, n_coords, n_spans = next_disp[0], next_disp[1], next_disp[2]
    if not p_spans or not n_spans or not (p_spans[-1][4] & FLAG_OSM_ROUTED) or not (n_spans[0][4] & FLAG_OSM_ROUTED):
        return False
    v_pe, v_ns = p_spans[-1][1], n_spans[0][0]
    gap = dist_m(p_coords[v_pe][0], p_coords[v_pe][1], n_coords[v_ns][0], n_coords[v_ns][1])
    if gap <= SEAM_MIN_GAP_M or gap > SEAM_MAX_GAP_M:
        return False
    b_in = _local_bearing(p_coords, v_pe, forward=False)
    b_out = _local_bearing(n_coords, v_ns, forward=True)
    if b_in is None or b_out is None or angle_diff(b_in, b_out) > SEAM_MAX_ANGLE_DEG:
        return False

    # Try bending departing display leg directly out of arriving display leg's platform.
    src_pt = p_coords[v_pe]
    src_eid = _nearest_directed_edge(graph, _step_toward(src_pt, p_coords[v_pe - 1], 10.0), b_in, max_dist_m=15.0)
    if src_eid is not None:
        for off_m, cap_m in SEAM_TIERS:
            out_res = _make_out_ctx(graph, n_ds, n_coords, v_ns, n_spans[0][1], n_ds[n_spans[0][1]], off_m)
            if out_res is None:
                continue
            v_out, (out_eid, out_pt, out_next, out_brg, orig_out_len) = out_res
            poly = _solve_direct_bend(
                graph, rev_adj, out_eid, src_eid, src_pt, out_pt, out_next,
                out_brg, b_in, orig_out_len, st_pt, tier, cap_m, False, direct_cache,
            )
            if poly is not None and _apply_head_splice(n_ds, n_coords, n_spans, None, v_ns, v_out, poly):
                return True

    # Bidirectional common-platform bridge between consecutive display legs.
    mid_pt = (0.5 * (src_pt[0] + n_coords[v_ns][0]), 0.5 * (src_pt[1] + n_coords[v_ns][1]))
    for off_m, cap_m in SEAM_TIERS:
        in_res = _make_in_ctx(graph, p_ds, p_coords, p_spans[-1][0], v_pe, p_ds[p_spans[-1][0]], off_m)
        out_res = _make_out_ctx(graph, n_ds, n_coords, v_ns, n_spans[0][1], n_ds[n_spans[0][1]], off_m)
        if in_res is None or out_res is None:
            continue
        v_in, in_ctx = in_res
        v_out, out_ctx = out_res
        solved = _solve_common_platform(graph, rev_adj, in_ctx, out_ctx, st_pt, mid_pt, b_in, tier, cap_m, bridge_cache)
        if solved is None:
            continue
        in_poly, out_poly = solved
        if not _check_stitch_safe(p_coords, p_ds, v_in, v_pe, [p_coords[v_in], *in_poly[1:]], _reparam_segment([p_coords[v_in], *in_poly[1:]], p_ds[v_in], p_ds[v_pe])):
            continue
        if not _check_stitch_safe(n_coords, n_ds, v_ns, v_out, [*out_poly[:-1], n_coords[v_out]], _reparam_segment([*out_poly[:-1], n_coords[v_out]], n_ds[v_ns], n_ds[v_out])):
            continue
        if _apply_tail_splice(p_ds, p_coords, p_spans, None, v_in, v_pe, in_poly) and _apply_head_splice(n_ds, n_coords, n_spans, None, v_ns, v_out, out_poly):
            return True
    return False


def stitch_display_seams(
    graph: OsmRailGraph,
    rev_adj: Sequence[Sequence[Tuple[int, float]]],
    trains_db: Path,
    relations_db: Path,
    trip_class_map: Dict[str, str],
    shape_full_routes: Dict[str, Tuple[List[float], List[Tuple[float, float]], List[List], Optional[List], int, int]],
    trip_overrides: Dict[str, Tuple[List[float], List[Tuple[float, float]], List[List], Optional[List], int, int]],
    display_full_routes: Dict[Tuple[str, int], Tuple[List[float], List[Tuple[float, float]], List[List], int, int]],
) -> dict:
    """Unify display_routes endpoints with adjacent shape_routes/display_routes at shared stations."""
    t0 = time.monotonic()
    stop_pos, trip_shape, trip_stops, trip_anchors = _load_seam_trip_inputs(trains_db, relations_db)
    disp_by_trip: Dict[str, List[int]] = collections.defaultdict(list)
    for tid, seq in display_full_routes:
        disp_by_trip[tid].append(seq)

    direct_cache: dict = {}
    bridge_cache: dict = {}
    stitched_direct = stitched_bridge = stitched_d2d = shape_overrides_added = 0

    for tid, seqs in disp_by_trip.items():
        seqs.sort(reverse=True)
        stops = trip_stops.get(tid, ())
        anchors = trip_anchors.get(tid)
        tier = trip_class_map.get(tid, 'conv')
        sid = trip_shape.get(tid) or f'inferred:{tid}'
        base_shape = trip_overrides.get(f'trip:{tid}') or shape_full_routes.get(sid)
        shape_mut: Optional[list] = None
        shape_dirty = False
        disp_mut: Dict[int, list] = {}

        def get_disp(sq: int) -> list:
            if sq not in disp_mut:
                ds, coords, spans, dflag, oflag = display_full_routes[(tid, sq)]
                disp_mut[sq] = [list(ds), list(coords), [list(sp) for sp in spans], dflag, oflag]
            return disp_mut[sq]

        def get_shape() -> Optional[list]:
            nonlocal shape_mut
            if shape_mut is None and base_shape is not None and base_shape[5]:
                ds, coords, spans, legs, dflag, oflag = base_shape
                shape_mut = [
                    list(ds), list(coords), [list(sp) for sp in spans],
                    [list(lg) if lg is not None else None for lg in legs] if legs is not None else None,
                    dflag, oflag,
                ]
            return shape_mut

        seq_set = set(seqs)
        for sq in seqs:
            if not display_full_routes[(tid, sq)][4]:
                continue
            # 1) End of disp[sq] (station sq + 1) -> either disp[sq + 1] or shape_route.
            s_end = sq + 1
            st_end = stop_pos.get(stops[s_end]) if s_end < len(stops) else None
            if s_end in seq_set and display_full_routes[(tid, s_end)][4]:
                p_m, n_m = get_disp(sq), get_disp(s_end)
                pt = st_end or p_m[1][-1]
                if _stitch_disp_to_disp(graph, rev_adj, p_m, n_m, pt, tier, direct_cache, bridge_cache):
                    stitched_d2d += 1
            elif anchors and s_end < len(anchors) and anchors[s_end] is not None:
                sm = get_shape()
                if sm is not None:
                    v_stop = _find_vertex_at_d(sm[0], float(anchors[s_end]), 0, len(sm[0]) - 1)
                    sp_out = _find_shape_stop_span(sm[2], v_stop, want_out=True) if abs(sm[0][v_stop] - float(anchors[s_end])) <= 4.0 else None
                    if sp_out is not None:
                        nxt_d = _neighbor_anchor_bound(anchors, s_end, True, sm[0][sp_out[1]])
                        dm = get_disp(sq)
                        pt = st_end or sm[1][v_stop]
                        d_chg, s_chg = _stitch_disp_to_shape(
                            graph, rev_adj, dm, sm, v_stop, sp_out, nxt_d, pt, tier, direct_cache, bridge_cache,
                        )
                        if d_chg:
                            if s_chg:
                                stitched_bridge += 1
                                shape_dirty = True
                            else:
                                stitched_direct += 1

            # 2) Start of disp[sq] (station sq) <- shape_route (when sq - 1 is not a display leg).
            if (sq - 1) not in seq_set and anchors and sq < len(anchors) and anchors[sq] is not None:
                sm = get_shape()
                if sm is not None:
                    v_stop = _find_vertex_at_d(sm[0], float(anchors[sq]), 0, len(sm[0]) - 1)
                    sp_in = _find_shape_stop_span(sm[2], v_stop, want_out=False) if abs(sm[0][v_stop] - float(anchors[sq])) <= 4.0 else None
                    if sp_in is not None:
                        prv_d = _neighbor_anchor_bound(anchors, sq, False, sm[0][sp_in[0]])
                        dm = get_disp(sq)
                        st_start = stop_pos.get(stops[sq]) if sq < len(stops) else None
                        pt = st_start or sm[1][v_stop]
                        d_chg, s_chg = _stitch_shape_to_disp(
                            graph, rev_adj, sm, dm, v_stop, sp_in, prv_d, pt, tier, direct_cache, bridge_cache,
                        )
                        if d_chg:
                            if s_chg:
                                stitched_bridge += 1
                                shape_dirty = True
                            else:
                                stitched_direct += 1

        for sq, dm in disp_mut.items():
            display_full_routes[(tid, sq)] = (dm[0], dm[1], dm[2], dm[3], dm[4])
        if shape_dirty and shape_mut is not None:
            key = f'trip:{tid}'
            if key not in trip_overrides:
                shape_overrides_added += 1
            trip_overrides[key] = (shape_mut[0], shape_mut[1], shape_mut[2], shape_mut[3], shape_mut[4], shape_mut[5])

    return {
        'displaySeamsDirectStitched': stitched_direct,
        'displaySeamsBidirectionalBridged': stitched_bridge,
        'displayToDisplayStitched': stitched_d2d,
        'displayBridgeShapeOverrides': shape_overrides_added,
        'displayStitchSeconds': round(time.monotonic() - t0, 2),
    }
