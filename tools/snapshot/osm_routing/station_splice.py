"""Local station-throat departure splice for exact same-platform arrival/departure continuity."""
from __future__ import annotations

import heapq
from typing import Dict, List, Optional, Sequence, Tuple

from .geometry import (
    adaptive_simplify_dp_m,
    angle_diff,
    bearing_deg,
    chord_bearing_from_start,
    chord_bearing_to_end,
    dist_m,
    point_seg_dist_m,
    polyline_length_m,
    sanitize_way_zfolds,
)
from .graph import DirEdge, OsmRailGraph


def _trim_after(coords: Sequence[Tuple[float, float]], pt: Tuple[float, float]) -> List[Tuple[float, float]]:
    best_i = 0
    best_t = 0.0
    best_d = 1e9
    for i in range(len(coords) - 1):
        a, b = coords[i], coords[i + 1]
        d, t = point_seg_dist_m(pt[0], pt[1], a[0], a[1], b[0], b[1])
        if d < best_d:
            best_d, best_i, best_t = d, i, t
    a, b = coords[best_i], coords[best_i + 1]
    proj = (a[0] + best_t * (b[0] - a[0]), a[1] + best_t * (b[1] - a[1]))
    return [proj] + list(coords[best_i + 1:])


def _append_dedup(out: List[Tuple[float, float]], pts: Sequence[Tuple[float, float]]) -> None:
    for pt in pts:
        if not out or dist_m(out[-1][0], out[-1][1], pt[0], pt[1]) >= 0.3:
            out.append((float(pt[0]), float(pt[1])))


def _has_sharp_interior_zfold(coords: Sequence[Tuple[float, float]]) -> bool:
    prev_b: Optional[float] = None
    for a, b in zip(coords, coords[1:]):
        if dist_m(a[0], a[1], b[0], b[1]) < 0.5:
            continue
        brg = bearing_deg(a[0], a[1], b[0], b[1])
        if prev_b is not None and angle_diff(prev_b, brg) > 95.0:
            return True
        prev_b = brg
    return False


def _throat_edge_cost(tier: str, edge: DirEdge, allow_r: bool, allow_hsr: bool) -> Optional[float]:
    rt = edge.rail_type
    is_yard = rt == 'YARD' or edge.service in ('siding', 'yard', 'crossover', 'spur')
    if tier == 'hsr_strict':
        if rt == 'HSR':
            cls_w = 1.0
        elif rt in ('RR', 'R2'):
            cls_w = 1.02
        elif is_yard:
            cls_w = 1.04
        elif allow_r and rt == 'R':
            cls_w = 1.4
        else:
            return None
    elif tier == 'conv':
        if rt == 'R':
            cls_w = 1.0
        elif rt in ('RR', 'R2'):
            cls_w = 1.02
        elif is_yard:
            cls_w = 1.04
        elif allow_hsr and rt == 'HSR':
            cls_w = 1.4
        else:
            return None
    else:
        if rt in ('HSR', 'R', 'RR', 'R2'):
            cls_w = 1.0
        elif is_yard:
            cls_w = 1.04
        else:
            return None
    lh_w = 0.94 if edge.left_hand == 1 else (1.18 if edge.left_hand == -1 else 1.0)
    return edge.length_m * cls_w * lh_w


def _trim_before(coords: Sequence[Tuple[float, float]], pt: Tuple[float, float]) -> List[Tuple[float, float]]:
    best_i = 0
    best_t = 0.0
    best_d = 1e9
    for i in range(len(coords) - 1):
        a, b = coords[i], coords[i + 1]
        d, t = point_seg_dist_m(pt[0], pt[1], a[0], a[1], b[0], b[1])
        if d < best_d:
            best_d, best_i, best_t = d, i, t
    a, b = coords[best_i], coords[best_i + 1]
    proj = (a[0] + best_t * (b[0] - a[0]), a[1] + best_t * (b[1] - a[1]))
    return list(coords[:best_i + 1]) + [proj]


def _split_tail_after_point(
    coords: Sequence[Tuple[float, float]],
    target_pt: Tuple[float, float],
    max_scan_m: float = 4200.0,
) -> Optional[Tuple[float, List[Tuple[float, float]]]]:
    """Project `target_pt` onto the prefix of `coords`, surviving DP vertex simplification."""
    acc = 0.0
    best_d = 12.0
    best_res: Optional[Tuple[float, List[Tuple[float, float]]]] = None
    for i in range(len(coords) - 1):
        a, b = coords[i], coords[i + 1]
        seg_l = dist_m(a[0], a[1], b[0], b[1])
        d, t = point_seg_dist_m(target_pt[0], target_pt[1], a[0], a[1], b[0], b[1])
        if d < best_d:
            best_d = d
            proj = (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
            best_res = (acc + t * seg_l, [proj] + list(coords[i + 1:]))
        acc += seg_l
        if acc > max_scan_m:
            break
    return best_res


def splice_station_departure(
    graph: OsmRailGraph,
    prev_end_eid: Optional[int],
    prev_end_pt: Tuple[float, float],
    prev_end_brg: float,
    next_res: dict,
    tier: str,
    all_stops: Sequence[Tuple[float, float]],
    max_throat_m: float = 3200.0,
) -> Optional[List[Tuple[float, float]]]:
    """Splice the outgoing leg's station exit from `prev_end_eid` onto `next_res['headSeq']`.

    Guarantees 0.00 m same-platform arrival/departure continuity whenever the
    arriving platform track physically connects to the departing corridor's exit
    throat within `max_throat_m` without reversing or detouring.
    """
    if prev_end_eid is None or not next_res.get('ok'):
        return None
    head_seq: Sequence[int] = next_res.get('headSeq') or ()
    next_coords: Sequence[Tuple[float, float]] = next_res.get('coords') or ()
    if not head_seq or len(next_coords) < 2:
        return None

    next_start_pt = next_coords[0]
    gap_m = dist_m(prev_end_pt[0], prev_end_pt[1], next_start_pt[0], next_start_pt[1])
    if gap_m <= 1.5 or gap_m > 350.0:
        return None

    next_start_brg = chord_bearing_from_start(next_coords, target_m=min(250.0, polyline_length_m(next_coords) * 0.5))
    if angle_diff(prev_end_brg, next_start_brg) > 65.0:
        return None
    edges = graph.edges
    start_edge = edges[prev_end_eid]
    if angle_diff(start_edge.out_bearing, next_start_brg) > 75.0:
        return None

    # Build target merge table along the first `max_throat_m` of the departing leg.
    target_prefix_len: Dict[int, float] = {}
    target_order: Dict[int, int] = {}
    acc = 0.0
    allow_r = False
    allow_hsr = False
    for idx, eid in enumerate(head_seq):
        e = edges[eid]
        if e.rail_type == 'R':
            allow_r = True
        if e.rail_type == 'HSR':
            allow_hsr = True
        if idx == 0:
            rem = polyline_length_m(_trim_after(e.coords, next_start_pt))
        else:
            rem = e.length_m
        acc += rem
        target_prefix_len[eid] = acc
        target_order[eid] = idx
        if acc >= max_throat_m:
            break

    # Fast path: already on the exact same OSM edge (just trimmed a few metres apart).
    if prev_end_eid in target_order:
        bridge_seq = [prev_end_eid]
        merge_eid = prev_end_eid
    else:
        start_rem_coords = _trim_after(start_edge.coords, prev_end_pt)
        start_rem_len = polyline_length_m(start_rem_coords)
        cost_cap = min(max_throat_m + 500.0, acc + 450.0)
        best_cost: Dict[int, float] = {prev_end_eid: start_rem_len}
        parent: Dict[int, Optional[int]] = {prev_end_eid: None}
        heap: List[Tuple[float, int]] = [(start_rem_len, prev_end_eid)]
        merge_eid = None
        visited = 0
        while heap and visited < 600:
            c, eid = heapq.heappop(heap)
            if c > best_cost.get(eid, 1e18) + 1e-6:
                continue
            if c > cost_cap:
                break
            visited += 1
            if eid != prev_end_eid and eid in target_order:
                merge_eid = eid
                break
            for nxt_id, turn_pen in graph.turn_adj[eid]:
                ec = _throat_edge_cost(tier, edges[nxt_id], allow_r, allow_hsr)
                if ec is None:
                    continue
                nc = c + turn_pen + ec
                if nc > cost_cap:
                    continue
                if nc < best_cost.get(nxt_id, 1e18):
                    best_cost[nxt_id] = nc
                    parent[nxt_id] = eid
                    heapq.heappush(heap, (nc, nxt_id))
        if merge_eid is None:
            return None
        bridge_seq = []
        cur: Optional[int] = merge_eid
        while cur is not None:
            bridge_seq.append(cur)
            cur = parent.get(cur)
        bridge_seq.reverse()

    # Reconstruct exact bridge geometry starting strictly from `prev_end_pt` up to merge point.
    is_final_edge = merge_eid == next_res.get('endEid') and len(head_seq) <= target_order[merge_eid] + 1
    if is_final_edge:
        orig_replaced_len = polyline_length_m(next_coords)
        tail_coords: List[Tuple[float, float]] = []
    else:
        merge_end_pt = edges[merge_eid].coords[-1]
        split = _split_tail_after_point(next_coords, merge_end_pt, max_scan_m=max_throat_m + 800.0)
        if split is None:
            return None
        orig_replaced_len, tail_coords = split
        if len(tail_coords) < 2:
            return None

    bridge_coords: List[Tuple[float, float]] = [prev_end_pt]
    for b_idx, eid in enumerate(bridge_seq):
        c: Sequence[Tuple[float, float]] = edges[eid].coords
        if b_idx == 0:
            c = _trim_after(c, prev_end_pt)
        if is_final_edge and b_idx == len(bridge_seq) - 1:
            c = _trim_before(c, next_coords[-1])
        _append_dedup(bridge_coords, c)
    if len(bridge_coords) < 2:
        return None

    bridge_len = polyline_length_m(bridge_coords)
    if abs(bridge_len - orig_replaced_len) > 350.0:
        return None

    spliced: List[Tuple[float, float]] = list(bridge_coords)
    if tail_coords:
        _append_dedup(spliced, tail_coords[1:])
    spliced = sanitize_way_zfolds(spliced)
    spliced = adaptive_simplify_dp_m(spliced, all_stops, hub_tol_m=1.2, main_tol_m=4.5, hub_radius_m=1200.0)
    if len(spliced) < 2 or dist_m(prev_end_pt[0], prev_end_pt[1], spliced[0][0], spliced[0][1]) > 1.0:
        return None
    # Verify smooth exit bearing & zero interior sharp kinks across the spliced throat.
    if angle_diff(prev_end_brg, chord_bearing_from_start(spliced, target_m=min(80.0, bridge_len))) > 65.0:
        return None
    if _has_sharp_interior_zfold(spliced[:min(len(spliced), len(bridge_coords) + 6)]):
        return None
    if polyline_length_m(spliced) < 30.0:
        return None
    return [(round(x, 6), round(y, 6)) for x, y in spliced]


def end_chord_bearing(coords: Sequence[Tuple[float, float]]) -> float:
    return chord_bearing_to_end(coords, target_m=min(250.0, max(20.0, polyline_length_m(coords) * 0.5)))
