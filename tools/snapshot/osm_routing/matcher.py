"""Corridor-guided A* map-matching and guarded Pass 2 class-isolation solvers."""
from __future__ import annotations

import collections
from dataclasses import dataclass
import heapq
import math
from typing import Dict, List, Optional, Sequence, Tuple

from .geometry import (
    FLAG_DIRECTED,
    FLAG_OSM_ROUTED,
    MIXED_CONV_ON_HSR_LINES,
    adaptive_simplify_dp_m,
    angle_diff,
    bearing_deg,
    chord_bearing_from_start,
    chord_bearing_to_end,
    dist_m,
    meters_xy,
    normalize_train_tier,
    point_seg_dist_m,
    polyline_cum_m,
    polyline_length_m,
    sanitize_way_zfolds,
    strip_endpoint_hooks,
)
from .graph import DirEdge, OsmRailGraph

REF_CELL = 0.012


def _load_prune_hairpins():
    try:
        from shape_excursions import prune_hairpin_excursions
        return prune_hairpin_excursions
    except ImportError:
        return None


def _trim_edge(coords: List[Tuple[float, float]], pt: Tuple[float, float], keep_after: bool) -> List[Tuple[float, float]]:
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
    if keep_after:
        return [proj] + coords[best_i + 1:]
    return coords[:best_i + 1] + [proj]


ENDPOINT_ALONG_WEIGHT = 4.0
ENDPOINT_CROSS_WEIGHT = 1.2
NON_PLATFORM_STOP_PENALTY = 150.0


def _apply_platform_preference(
    ctx: '_CorridorContext',
    cands: List[Tuple[float, float, float, int]],
) -> List[Tuple[float, float, float, int]]:
    """Symmetrically prefer passenger platform tracks at stopping endpoints when available."""
    edges = ctx.graph.edges
    if not any(edges[eid].is_platform and ctx.tier_rank(eid) <= 1 for _, _, _, eid in cands):
        return cands
    return [
        (pen + (0.0 if edges[eid].is_platform else NON_PLATFORM_STOP_PENALTY), d, frac, eid)
        for pen, d, frac, eid in cands
    ]


def _project_point_on_edge(
    edge: DirEdge,
    target_pt: Tuple[float, float],
) -> Tuple[float, float, Tuple[float, float]]:
    """Return (dist_m, frac_along_edge, proj_pt) from target_pt onto edge."""
    best_d = 1e9
    best_s = 0.0
    best_pt = edge.coords[0]
    acc = 0.0
    for a, b in zip(edge.coords, edge.coords[1:]):
        seg_l = dist_m(a[0], a[1], b[0], b[1])
        d, t = point_seg_dist_m(target_pt[0], target_pt[1], a[0], a[1], b[0], b[1])
        if d < best_d:
            best_d = d
            best_s = acc + t * seg_l
            best_pt = (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
        acc += seg_l
    return best_d, best_s / max(1e-6, edge.length_m), best_pt


def _endpoint_penalty(
    proj_pt: Tuple[float, float],
    target_pt: Tuple[float, float],
    brg_deg: float,
    along_w: float = ENDPOINT_ALONG_WEIGHT,
    cross_w: float = ENDPOINT_CROSS_WEIGHT,
) -> float:
    """Penalize longitudinal shortfall >> station track cost while keeping lateral offset mild."""
    dx, dy = meters_xy(target_pt[0], target_pt[1], proj_pt[0], proj_pt[1])
    rad = math.radians(brg_deg)
    ux, uy = math.sin(rad), math.cos(rad)
    along = abs(dx * ux + dy * uy)
    cross = abs(dx * (-uy) + dy * ux)
    return along * along_w + cross * cross_w


def _pass1_class_weight(tier: str, edge: DirEdge, at_stop: bool) -> float:
    is_yard = edge.rail_type == 'YARD' or edge.service in ('siding', 'yard', 'crossover', 'spur')
    if tier == 'hsr_strict':
        if edge.rail_type == 'HSR':
            return 1.0
        if edge.rail_type in ('RR', 'R2'):
            return 1.02
        if is_yard:
            return 1.04 if (at_stop or edge.is_platform) else 4.5
        return 4.5 if edge.rail_type == 'R' else 6.0
    if tier == 'mixed_emu':
        if edge.rail_type == 'HSR':
            return 1.0
        if edge.rail_type in ('RR', 'R2'):
            return 1.05
        if is_yard:
            return 1.04 if (at_stop or edge.is_platform) else 4.0
        return 1.35 if edge.rail_type == 'R' else 5.0
    if edge.rail_type == 'R':
        return 1.0
    if edge.rail_type in ('RR', 'R2'):
        return 1.02
    if is_yard:
        return 1.04 if (at_stop or edge.is_platform) else 3.8
    return 5.5


def _clean_reference_corridor(gtfs_coords: Sequence[Tuple[float, float]], source_kind: str = 'gtfs'):
    orig_start = (float(gtfs_coords[0][0]), float(gtfs_coords[0][1]))
    orig_end = (float(gtfs_coords[-1][0]), float(gtfs_coords[-1][1]))
    hook_free, head_stripped, tail_stripped = strip_endpoint_hooks(gtfs_coords)

    # Strip short (<160 m) sharp (>55 deg) interior GTFS station dog-legs.
    clean_ref: List[Tuple[float, float]] = [hook_free[0]]
    for i in range(1, len(hook_free) - 1):
        prev = clean_ref[-1]
        cur = hook_free[i]
        nxt = hook_free[i + 1]
        d1 = dist_m(prev[0], prev[1], cur[0], cur[1])
        d2 = dist_m(cur[0], cur[1], nxt[0], nxt[1])
        ang = angle_diff(bearing_deg(prev[0], prev[1], cur[0], cur[1]), bearing_deg(cur[0], cur[1], nxt[0], nxt[1]))
        if ang > 55.0 and min(d1, d2) < 160.0:
            continue
        clean_ref.append(cur)
    clean_ref.append(hook_free[-1])
    if len(clean_ref) < 2:
        clean_ref = [hook_free[0], hook_free[-1]]

    prune_hairpins = _load_prune_hairpins()
    hairpin_pruned = False
    orig_len = polyline_length_m(gtfs_coords)
    gtfs_len = orig_len
    if prune_hairpins is not None and len(clean_ref) >= 4:
        pruned_ref, removed_macro = prune_hairpins(clean_ref, min_arm_m=1000.0, max_sep_m=650.0)
        pruned_ref, removed_micro = prune_hairpins(pruned_ref, min_arm_m=250.0, max_sep_m=450.0)
        pruned_len = polyline_length_m(pruned_ref) if len(pruned_ref) >= 2 else 0.0
        # For GTFS/inferred chunks whose arc-length axis is locked to build_relations profiles,
        # never prune away >28% of a chunk: genuine mountain spirals (e.g. Chengkun Naituo
        # spiral 7.6 km -> 2.0 km) otherwise bypass OSM's real spiral and compress carriage
        # spacing below 0.5x during reparameterization onto orig_ds.
        allow_prune = source_kind == 'display' or pruned_len >= 0.72 * orig_len
        if (removed_macro + removed_micro) >= 400.0 and len(pruned_ref) >= 2 and allow_prune:
            clean_ref = pruned_ref
            gtfs_len = pruned_len
            hairpin_pruned = True

    return orig_start, orig_end, head_stripped, tail_stripped, clean_ref, gtfs_len, orig_len, hairpin_pruned


def _sample_corridor(clean_ref: Sequence[Tuple[float, float]], clean_len: float, start_brg: float, end_brg: float):
    ref_samples: List[Tuple[float, float, float, float]] = []
    acc = 0.0
    for a, b in zip(clean_ref, clean_ref[1:]):
        seg_l = dist_m(a[0], a[1], b[0], b[1])
        if seg_l < 1.0:
            continue
        brg = bearing_deg(a[0], a[1], b[0], b[1])
        if seg_l < 180.0 and acc < 250.0 and angle_diff(brg, start_brg) > 45.0:
            brg = start_brg
        elif seg_l < 180.0 and (clean_len - (acc + seg_l)) < 250.0 and angle_diff(brg, end_brg) > 45.0:
            brg = end_brg
        steps = max(1, int(math.ceil(seg_l / 100.0)))
        for k in range(steps):
            f = k / steps
            ref_samples.append((a[0] + f * (b[0] - a[0]), a[1] + f * (b[1] - a[1]), acc + f * seg_l, brg))
        acc += seg_l
    if ref_samples:
        ref_samples.append((clean_ref[-1][0], clean_ref[-1][1], acc, end_brg))
    ref_grid: Dict[Tuple[int, int], List[int]] = collections.defaultdict(list)
    for idx, (rx, ry, _, _) in enumerate(ref_samples):
        ref_grid[(math.floor(rx / REF_CELL), math.floor(ry / REF_CELL))].append(idx)
    return ref_samples, ref_grid


@dataclass
class _CorridorContext:
    graph: OsmRailGraph
    tier: str
    source_kind: str
    duration_s: float
    corridor_radius_m: float
    gtfs_len: float
    orig_gtfs_len: float
    clean_ref: List[Tuple[float, float]]
    hairpin_pruned: bool
    start_pt: Tuple[float, float]
    end_pt: Tuple[float, float]
    start_alt_pt: Optional[Tuple[float, float]]
    end_alt_pt: Optional[Tuple[float, float]]
    start_brg: float
    end_brg: float
    all_stops: List[Tuple[float, float]]
    ref_samples: List[Tuple[float, float, float, float]]
    ref_grid: Dict[Tuple[int, int], List[int]]

    def corridor_info(self, lon: float, lat: float) -> Tuple[float, float, float]:
        gx, gy = math.floor(lon / REF_CELL), math.floor(lat / REF_CELL)
        best_d = 1e9
        best_s = 0.0
        best_b = 0.0
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for idx in self.ref_grid.get((gx + dx, gy + dy), ()):
                    rx, ry, rs, rb = self.ref_samples[idx]
                    d = dist_m(lon, lat, rx, ry)
                    if d < best_d:
                        best_d, best_s, best_b = d, rs, rb
        return best_d, best_s, best_b

    def exact_corridor_dist(self, lon: float, lat: float) -> float:
        d_fast = self.corridor_info(lon, lat)[0]
        if d_fast < 1e8:
            return d_fast
        best_d = 1e9
        for a, b in zip(self.clean_ref, self.clean_ref[1:]):
            d, _ = point_seg_dist_m(lon, lat, a[0], a[1], b[0], b[1])
            if d < best_d:
                best_d = d
        return best_d

    def near_any_stop(self, lon: float, lat: float, rad: float = 1800.0) -> bool:
        for sx, sy in self.all_stops:
            if abs(lon - sx) < 0.025 and abs(lat - sy) < 0.022 and dist_m(lon, lat, sx, sy) <= rad:
                return True
        return False

    def endpoint_nearby_edges(
        self,
        primary: Tuple[float, float],
        secondary: Optional[Tuple[float, float]],
        brg_deg: float,
        radius_m: float,
    ) -> List[Tuple[float, float, float, int]]:
        """Collect candidate edges near primary (plus fallback secondary), always scored against primary."""
        eids = {eid for _, _, eid in self.graph.nearby_edges(primary[0], primary[1], radius_m)}
        if secondary is not None:
            for _, _, eid in self.graph.nearby_edges(secondary[0], secondary[1], radius_m):
                eids.add(eid)
        out: List[Tuple[float, float, float, int]] = []
        for eid in eids:
            d, frac, proj_pt = _project_point_on_edge(self.graph.edges[eid], primary)
            pen = _endpoint_penalty(proj_pt, primary, brg_deg)
            out.append((pen, d, frac, eid))
        return out

    def tier_rank(self, eid: int) -> int:
        rt = self.graph.edges[eid].rail_type
        if self.tier == 'hsr_strict':
            return 0 if rt == 'HSR' else (1 if rt in ('RR', 'R2', 'YARD') else 2)
        if self.tier == 'mixed_emu':
            return 0 if rt in ('HSR', 'RR', 'R2') else (1 if rt in ('R', 'YARD') else 2)
        return 0 if rt in ('R', 'RR', 'R2') else (1 if rt == 'YARD' else 2)

    def has_wye_loop_recede(self, path_coords: Sequence[Tuple[float, float]], matched_len: float) -> bool:
        """Detect reverse-departure / overshoot wye-triangle loops near endpoints."""
        check_m = min(3500.0, matched_len * 0.25)
        if check_m < 400.0 or len(path_coords) < 3:
            return False
        s_rad = math.radians(self.start_brg)
        sx_u, sy_u = math.sin(s_rad), math.cos(s_rad)
        acc_s = 0.0
        for i in range(1, len(path_coords)):
            acc_s += dist_m(path_coords[i - 1][0], path_coords[i - 1][1], path_coords[i][0], path_coords[i][1])
            dx, dy = meters_xy(self.start_pt[0], self.start_pt[1], path_coords[i][0], path_coords[i][1])
            if (dx * sx_u + dy * sy_u) < -800.0:
                return True
            if acc_s >= check_m:
                break
        e_rad = math.radians(self.end_brg)
        ex_u, ey_u = math.sin(e_rad), math.cos(e_rad)
        acc_e = 0.0
        for i in range(len(path_coords) - 2, -1, -1):
            acc_e += dist_m(path_coords[i][0], path_coords[i][1], path_coords[i + 1][0], path_coords[i + 1][1])
            dx, dy = meters_xy(self.end_pt[0], self.end_pt[1], path_coords[i][0], path_coords[i][1])
            if (dx * ex_u + dy * ey_u) > 800.0:
                return True
            if acc_e >= check_m:
                break
        return False

    def build_path_result(self, seq: List[int], pass_used: int, check_corridor: bool) -> dict:
        out_coords: List[Tuple[float, float]] = []
        for idx, eid in enumerate(seq):
            c = self.graph.edges[eid].coords
            if idx == 0 and len(seq) == 1:
                c = _trim_edge(_trim_edge(c, self.start_pt, True), self.end_pt, False)
            elif idx == 0:
                c = _trim_edge(c, self.start_pt, True)
            elif idx == len(seq) - 1:
                c = _trim_edge(c, self.end_pt, False)
            for pt in c:
                if not out_coords or dist_m(out_coords[-1][0], out_coords[-1][1], pt[0], pt[1]) >= 0.3:
                    out_coords.append(pt)

        out_coords = sanitize_way_zfolds(out_coords)
        out_coords = adaptive_simplify_dp_m(out_coords, self.all_stops, hub_tol_m=1.2, main_tol_m=4.5, hub_radius_m=1200.0)
        matched_len = polyline_length_m(out_coords)
        if len(out_coords) < 2 or matched_len < 30.0:
            return {'ok': False, 'reason': 'degenerate'}

        len_ratio = matched_len / max(1.0, self.gtfs_len)
        len_diff = abs(matched_len - self.gtfs_len)
        if pass_used == 1:
            if self.gtfs_len >= 10000.0:
                if not (0.93 <= len_ratio <= 1.07):
                    return {'ok': False, 'reason': 'len_circuit_breaker'}
            elif self.gtfs_len >= 1000.0:
                if len_diff > 500.0 or not (0.85 <= len_ratio <= 1.15):
                    return {'ok': False, 'reason': 'len_circuit_breaker'}
            elif len_diff > 250.0 or (self.gtfs_len >= 300.0 and not (0.62 <= len_ratio <= 1.38)):
                return {'ok': False, 'reason': 'len_circuit_breaker'}
        if self.source_kind != 'display' and self.orig_gtfs_len >= 300.0 and not (0.60 <= (matched_len / self.orig_gtfs_len) <= 1.40):
            return {'ok': False, 'reason': 'orig_len_ratio_guard'}

        devs = sorted(
            self.corridor_info(x, y)[0] if check_corridor else self.exact_corridor_dist(x, y)
            for x, y in out_coords
        )
        med_dev = devs[len(devs) // 2]
        p90_dev = devs[int(len(devs) * 0.90)]
        p95_dev = devs[int(len(devs) * 0.95)]
        if check_corridor and (med_dev > 340.0 or p95_dev > 760.0):
            return {'ok': False, 'reason': 'corridor_deviation'}

        hsr_m = conv_m = dbl_len = tot_edge_len = mixed_hsr_m = 0.0
        r_near_hsr_m = hsr_near_r_m = 0.0
        for eid in seq:
            e = self.graph.edges[eid]
            el = e.length_m
            tot_edge_len += el
            if e.is_double_track:
                dbl_len += el
            if e.rail_type == 'HSR':
                hsr_m += el
                if e.name in MIXED_CONV_ON_HSR_LINES:
                    mixed_hsr_m += el
                if self.tier == 'conv' and self.graph.has_rail_type_near(e.mid_lon, e.mid_lat, ('R',), 600.0):
                    hsr_near_r_m += el
            elif e.rail_type == 'R':
                conv_m += el
                if self.tier == 'hsr_strict' and self.graph.has_rail_type_near(e.mid_lon, e.mid_lat, ('HSR',), 600.0):
                    r_near_hsr_m += el

        dbl_ratio = dbl_len / max(1.0, tot_edge_len)
        directed = dbl_ratio >= 0.45
        head_seq: List[int] = []
        head_acc = 0.0
        for eid in seq:
            head_seq.append(eid)
            head_acc += self.graph.edges[eid].length_m
            if head_acc >= 3500.0 and len(head_seq) >= 2:
                break
        return {
            'ok': True,
            'coords': [(round(x, 6), round(y, 6)) for x, y in out_coords],
            'directed': directed,
            'doubleTrackRatio': round(dbl_ratio, 3),
            'flags': FLAG_OSM_ROUTED | (FLAG_DIRECTED if directed else 0),
            'passUsed': pass_used,
            'matchedLen': matched_len,
            'medDev': med_dev,
            'p90Dev': p90_dev,
            'hsrM': hsr_m,
            'convM': conv_m,
            'mixedHsrM': mixed_hsr_m,
            'rNearHsrM': r_near_hsr_m,
            'hsrNearRM': hsr_near_r_m,
            'hairpinPruned': self.hairpin_pruned,
            'startEid': seq[0],
            'endEid': seq[-1],
            'startIsPlatform': self.graph.edges[seq[0]].is_platform,
            'endIsPlatform': self.graph.edges[seq[-1]].is_platform,
            'headSeq': head_seq,
            'endPt': self.end_pt,
        }


def _reconstruct_seq(parent: Dict[int, Optional[int]], goal_eid: int) -> List[int]:
    seq: List[int] = []
    cur: Optional[int] = goal_eid
    while cur is not None:
        seq.append(cur)
        cur = parent.get(cur)
    seq.reverse()
    return seq


def _run_pass1(ctx: _CorridorContext) -> dict:
    edges = ctx.graph.edges
    ep_rad = 600.0 if ctx.gtfs_len >= 1000.0 else 400.0
    raw_starts = [
        (pen, d, frac, eid)
        for pen, d, frac, eid in ctx.endpoint_nearby_edges(ctx.start_pt, ctx.start_alt_pt, ctx.start_brg, ep_rad)
        if angle_diff(edges[eid].out_bearing, ctx.start_brg) <= 80.0
    ]
    raw_goals = [
        (pen, d, frac, eid)
        for pen, d, frac, eid in ctx.endpoint_nearby_edges(ctx.end_pt, ctx.end_alt_pt, ctx.end_brg, ep_rad)
        if angle_diff(edges[eid].in_bearing, ctx.end_brg) <= 80.0
    ]
    if not raw_starts or not raw_goals:
        return {'ok': False, 'reason': 'no_endpoints'}

    raw_starts = _apply_platform_preference(ctx, raw_starts)
    raw_goals = _apply_platform_preference(ctx, raw_goals)
    raw_starts.sort(key=lambda item: (0 if edges[item[3]].is_platform and ctx.tier_rank(item[3]) <= 1 else ctx.tier_rank(item[3]), item[0]))
    raw_goals.sort(key=lambda item: (0 if edges[item[3]].is_platform and ctx.tier_rank(item[3]) <= 1 else ctx.tier_rank(item[3]), item[0]))
    start_cands = raw_starts[:96]
    goal_cands = {eid: (pen, frac) for pen, _, frac, eid in raw_goals[:120]}
    start_cand_map = {eid: (pen, frac) for pen, _, frac, eid in start_cands}
    edge_cache: Dict[int, Optional[Tuple[float, float]]] = {}

    def cached_edge_cost(eid: int) -> Optional[Tuple[float, float]]:
        if eid in edge_cache:
            return edge_cache[eid]
        e = edges[eid]
        if eid in goal_cands:
            cdist, cs, _ = ctx.corridor_info(e.coords[0][0], e.coords[0][1])
            d_end, s_end, _ = ctx.corridor_info(ctx.end_pt[0], ctx.end_pt[1])
            if d_end < cdist:
                cdist, cs = d_end, s_end
            cbrg, e_brg = ctx.end_brg, e.in_bearing
        elif eid in start_cand_map:
            cdist, cs, _ = ctx.corridor_info(e.coords[-1][0], e.coords[-1][1])
            d_st, s_st, _ = ctx.corridor_info(ctx.start_pt[0], ctx.start_pt[1])
            if d_st < cdist:
                cdist, cs = d_st, s_st
            cbrg, e_brg = ctx.start_brg, e.out_bearing
        else:
            cdist, cs, cbrg = ctx.corridor_info(e.mid_lon, e.mid_lat)
            e_brg = bearing_deg(e.coords[0][0], e.coords[0][1], e.coords[-1][0], e.coords[-1][1])
        if cdist > ctx.corridor_radius_m:
            edge_cache[eid] = None
            return None
        hdiff = angle_diff(e_brg, cbrg)
        if hdiff > 95.0:
            edge_cache[eid] = None
            return None

        cls_w = _pass1_class_weight(ctx.tier, e, ctx.near_any_stop(e.mid_lon, e.mid_lat, 1800.0))
        lh_w = 0.94 if e.left_hand == 1 else (1.18 if e.left_hand == -1 else 1.0)
        if cdist <= 450.0:
            dev_w = 1.0 + 0.45 * ((cdist / 450.0) ** 1.3)
        else:
            dev_w = 1.45 + 0.40 * min(1.0, (cdist - 450.0) / 450.0)
        hdg_w = 1.0 + (0.0 if hdiff <= 25.0 else ((hdiff - 25.0) / 70.0) ** 1.5 * 0.5)
        val = (e.length_m * cls_w * lh_w * dev_w * hdg_w, cs)
        edge_cache[eid] = val
        return val

    best_cost: Dict[int, float] = {}
    parent: Dict[int, Optional[int]] = {}
    heap: List[Tuple[float, float, int]] = []
    goal_best = 1e18
    goal_eid = None

    def _try_goal(eid: int, c_val: float, ec_cost: float) -> None:
        nonlocal goal_best, goal_eid
        gc = goal_cands.get(eid)
        if gc is None:
            return
        gpen, gfrac = gc
        tot = c_val - ec_cost * (1.0 - gfrac) + gpen
        if tot < goal_best:
            goal_best, goal_eid = tot, eid

    for pen, _, frac, eid in start_cands:
        ec = cached_edge_cost(eid)
        if ec is None:
            continue
        init_c = pen + ec[0] * max(0.05, 1.0 - frac)
        if init_c < best_cost.get(eid, 1e18):
            best_cost[eid] = init_c
            parent[eid] = None
            _try_goal(eid, init_c, ec[0])
            ee = edges[eid]
            h = 0.92 * dist_m(ee.coords[-1][0], ee.coords[-1][1], ctx.end_pt[0], ctx.end_pt[1])
            heapq.heappush(heap, (init_c + h, init_c, eid))

    visited = 0
    max_visits = min(150000, max(12000, int(ctx.gtfs_len * 0.12)))
    while heap and visited < max_visits:
        f, c, eid = heapq.heappop(heap)
        if c > best_cost.get(eid, 1e18) + 1e-6:
            continue
        if f > goal_best:
            break
        visited += 1
        for nxt_id, turn_pen in ctx.graph.turn_adj[eid]:
            nec = cached_edge_cost(nxt_id)
            if nec is None:
                continue
            nc = c + turn_pen + nec[0]
            if nc < best_cost.get(nxt_id, 1e18):
                best_cost[nxt_id] = nc
                parent[nxt_id] = eid
                _try_goal(nxt_id, nc, nec[0])
                ne = edges[nxt_id]
                h = 0.92 * dist_m(ne.coords[-1][0], ne.coords[-1][1], ctx.end_pt[0], ctx.end_pt[1])
                if nc + h < goal_best:
                    heapq.heappush(heap, (nc + h, nc, nxt_id))

    if goal_eid is None:
        return {'ok': False, 'reason': 'disconnected'}
    return ctx.build_path_result(_reconstruct_seq(parent, goal_eid), pass_used=1, check_corridor=True)


def _run_pass2_pure(
    ctx: _CorridorContext,
    allowed_types: frozenset,
    throat_type: Optional[str],
    max_ratio: float,
    min_ratio: float,
    max_med_dev: float,
    max_speed_kmh: float,
    relax_bearings: bool = False,
) -> dict:
    """Stop-anchored pure-subgraph A* (no corridor radius wall, strict station & physics guards)."""
    edges = ctx.graph.edges
    throat_rad = min(5000.0, ctx.gtfs_len * 0.15) if throat_type else 0.0

    def edge_allowed(e: DirEdge) -> bool:
        if e.rail_type in allowed_types:
            return True
        if throat_type and e.rail_type == throat_type and throat_rad >= 300.0:
            return (
                dist_m(e.mid_lon, e.mid_lat, ctx.start_pt[0], ctx.start_pt[1]) <= throat_rad
                or dist_m(e.mid_lon, e.mid_lat, ctx.end_pt[0], ctx.end_pt[1]) <= throat_rad
            )
        return False

    raw_starts = [
        (pen, d, frac, eid)
        for pen, d, frac, eid in ctx.endpoint_nearby_edges(ctx.start_pt, ctx.start_alt_pt, ctx.start_brg, 600.0)
        if edge_allowed(edges[eid])
        and (relax_bearings or angle_diff(edges[eid].out_bearing, ctx.start_brg) <= 95.0)
    ]
    raw_goals = [
        (pen, d, frac, eid)
        for pen, d, frac, eid in ctx.endpoint_nearby_edges(ctx.end_pt, ctx.end_alt_pt, ctx.end_brg, 600.0)
        if edge_allowed(edges[eid])
        and (relax_bearings or angle_diff(edges[eid].in_bearing, ctx.end_brg) <= 95.0)
    ]
    if not raw_starts or not raw_goals:
        return {'ok': False, 'reason': 'no_pure_endpoints'}

    raw_starts = _apply_platform_preference(ctx, raw_starts)
    raw_goals = _apply_platform_preference(ctx, raw_goals)
    raw_starts.sort(key=lambda item: (
        0 if edges[item[3]].is_platform and ctx.tier_rank(item[3]) <= 1 else ctx.tier_rank(item[3]),
        0 if angle_diff(edges[item[3]].out_bearing, ctx.start_brg) <= 95.0 else 1,
        item[0],
    ))
    raw_goals.sort(key=lambda item: (
        0 if edges[item[3]].is_platform and ctx.tier_rank(item[3]) <= 1 else ctx.tier_rank(item[3]),
        0 if angle_diff(edges[item[3]].in_bearing, ctx.end_brg) <= 95.0 else 1,
        item[0],
    ))
    start_cands = raw_starts[:96]
    goal_cands = {eid: (pen, frac) for pen, _, frac, eid in raw_goals[:120]}

    eff_max_ratio = min(max_ratio, 1.15) if relax_bearings else max_ratio
    cost_cap = ctx.gtfs_len * eff_max_ratio * 1.35 + 6000.0
    best_cost: Dict[int, float] = {}
    parent: Dict[int, Optional[int]] = {}
    heap: List[Tuple[float, float, int]] = []
    edge_w_cache: Dict[int, float] = {}

    def pure_edge_cost(eid: int) -> float:
        cached = edge_w_cache.get(eid)
        if cached is not None:
            return cached
        e = edges[eid]
        at_stop = ctx.near_any_stop(e.mid_lon, e.mid_lat, 1800.0)
        if e.rail_type in allowed_types:
            if e.rail_type in ('HSR', 'R'):
                cls_w = 1.0
            elif e.rail_type in ('RR', 'R2'):
                cls_w = 1.02
            elif e.rail_type == 'YARD' or e.service in ('siding', 'yard', 'crossover', 'spur'):
                cls_w = 1.05 if (at_stop or e.is_platform) else 4.5
            else:
                cls_w = 3.0
        else:
            cls_w = 2.8
        lh_w = 0.94 if e.left_hand == 1 else (1.18 if e.left_hand == -1 else 1.0)
        cdist = ctx.corridor_info(e.mid_lon, e.mid_lat)[0]
        dev_w = 1.0 + 0.22 * min(1.0, cdist / 1500.0)
        w = e.length_m * cls_w * lh_w * dev_w
        edge_w_cache[eid] = w
        return w

    goal_best = 1e18
    goal_eid = None

    def _try_pure_goal(eid: int, c_val: float, w_val: float) -> None:
        nonlocal goal_best, goal_eid
        gc = goal_cands.get(eid)
        if gc is None:
            return
        gpen, gfrac = gc
        g_rev_pen = 600.0 if (relax_bearings and angle_diff(edges[eid].in_bearing, ctx.end_brg) > 95.0) else 0.0
        tot = c_val - w_val * (1.0 - gfrac) + gpen + g_rev_pen
        if tot < goal_best:
            goal_best, goal_eid = tot, eid

    for pen, _, frac, eid in start_cands:
        w = pure_edge_cost(eid)
        ee = edges[eid]
        rev_pen = 600.0 if (relax_bearings and angle_diff(ee.out_bearing, ctx.start_brg) > 95.0) else 0.0
        init_c = pen + rev_pen + w * max(0.05, 1.0 - frac)
        if init_c < best_cost.get(eid, 1e18):
            best_cost[eid] = init_c
            parent[eid] = None
            _try_pure_goal(eid, init_c, w)
            h = 0.92 * dist_m(ee.coords[-1][0], ee.coords[-1][1], ctx.end_pt[0], ctx.end_pt[1])
            heapq.heappush(heap, (init_c + h, init_c, eid))

    visited = 0
    max_visits = min(100000, max(12000, int(ctx.gtfs_len * 0.10)))
    while heap and visited < max_visits:
        f, c, eid = heapq.heappop(heap)
        if c > best_cost.get(eid, 1e18) + 1e-6:
            continue
        if f > goal_best or f > cost_cap:
            break
        visited += 1
        for nxt_id, turn_pen in ctx.graph.turn_adj[eid]:
            ne = edges[nxt_id]
            if not edge_allowed(ne):
                continue
            nw = pure_edge_cost(nxt_id)
            nc = c + turn_pen + nw
            if nc > cost_cap:
                continue
            if nc < best_cost.get(nxt_id, 1e18):
                best_cost[nxt_id] = nc
                parent[nxt_id] = eid
                _try_pure_goal(nxt_id, nc, nw)
                h = 0.92 * dist_m(ne.coords[-1][0], ne.coords[-1][1], ctx.end_pt[0], ctx.end_pt[1])
                if nc + h < goal_best and nc + h <= cost_cap:
                    heapq.heappush(heap, (nc + h, nc, nxt_id))

    if goal_eid is None:
        return {'ok': False, 'reason': 'disconnected_pure'}
    res = ctx.build_path_result(_reconstruct_seq(parent, goal_eid), pass_used=2, check_corridor=False)
    if not res['ok']:
        return res
    ratio = res['matchedLen'] / max(1.0, ctx.gtfs_len)
    if not (min_ratio <= ratio <= eff_max_ratio):
        return {'ok': False, 'reason': 'pass2_len_guard'}
    if res['medDev'] > max_med_dev:
        return {'ok': False, 'reason': 'pass2_corridor_guard'}
    if ctx.duration_s > 60.0 and (res['matchedLen'] * 3.6 / ctx.duration_s) > max_speed_kmh:
        return {'ok': False, 'reason': 'pass2_speed_guard'}
    if relax_bearings and ctx.has_wye_loop_recede(res['coords'], res['matchedLen']):
        return {'ok': False, 'reason': 'pass2_wye_loop_guard'}
    if relax_bearings:
        res['relaxedBearings'] = True
    return res


def _run_pass2_with_relax(ctx: _CorridorContext, *args, **kwargs) -> dict:
    res_strict = _run_pass2_pure(ctx, *args, relax_bearings=False, **kwargs)
    if res_strict['ok'] or res_strict.get('reason') not in ('disconnected_pure', 'no_pure_endpoints'):
        return res_strict
    return _run_pass2_pure(ctx, *args, relax_bearings=True, **kwargs)


def _try_pass2(ctx: _CorridorContext, res1: dict) -> Optional[dict]:
    if ctx.gtfs_len < 2000.0:
        return None
    retryable = ('disconnected', 'no_endpoints', 'corridor_deviation', 'len_circuit_breaker')

    if ctx.tier == 'hsr_strict':
        need_p2 = False
        if res1['ok']:
            conv_share = res1['convM'] / max(1.0, res1['matchedLen'])
            need_p2 = res1['convM'] >= 3000.0 or conv_share >= 0.15
        elif res1.get('reason') in retryable:
            need_p2 = True
        if need_p2:
            hsr_max_ratio = 1.15 if ctx.source_kind == 'display' else 1.08
            res2 = _run_pass2_with_relax(
                ctx, frozenset(('HSR', 'YARD', 'RR', 'R2')), throat_type='R',
                max_ratio=hsr_max_ratio, min_ratio=0.80, max_med_dev=8000.0, max_speed_kmh=380.0,
            )
            if res2['ok'] and (res2['hsrM'] + res2['matchedLen'] - res2['convM']) >= 0.70 * res2['matchedLen']:
                if not res1['ok'] or (res2['convM'] < res1['convM'] - 500.0 and res2['hsrM'] >= 0.55 * res2['matchedLen']):
                    return res2
        return None

    if ctx.tier == 'conv':
        need_p2 = False
        protected_mixed = False
        tight_gtfs_hsr = False
        if res1['ok']:
            hsr_share = res1['hsrM'] / max(1.0, res1['matchedLen'])
            if res1['hsrM'] >= 3000.0 or hsr_share >= 0.15:
                if res1['mixedHsrM'] >= 0.55 * res1['hsrM'] and res1['medDev'] <= 200.0:
                    protected_mixed = True
                else:
                    need_p2 = True
                    if ctx.source_kind == 'gtfs' and res1['medDev'] <= 80.0 and res1['p90Dev'] <= 160.0:
                        tight_gtfs_hsr = True
        elif res1.get('reason') in retryable:
            mid_pt = ctx.clean_ref[len(ctx.clean_ref) // 2]
            if ctx.source_kind in ('display', 'inferred') or ctx.graph.has_rail_type_near(mid_pt[0], mid_pt[1], ('HSR',), 1200.0):
                need_p2 = True
        if need_p2 and not protected_mixed:
            med_cap = 2500.0 if tight_gtfs_hsr else 12000.0
            res2 = _run_pass2_with_relax(
                ctx, frozenset(('R', 'YARD', 'RR', 'R2')), throat_type='HSR',
                max_ratio=1.28, min_ratio=0.85, max_med_dev=med_cap, max_speed_kmh=155.0,
            )
            if res2['ok'] and (res2['matchedLen'] - res2['hsrM']) >= 0.70 * res2['matchedLen']:
                if not res1['ok'] or (res2['hsrM'] < res1['hsrM'] - 500.0 and res2['convM'] >= 0.55 * res2['matchedLen']):
                    return res2
        return None

    if ctx.tier == 'mixed_emu' and ctx.source_kind in ('display', 'inferred') and not res1['ok'] and res1.get('reason') in retryable:
        res2 = _run_pass2_with_relax(
            ctx, frozenset(('HSR', 'R', 'YARD', 'RR', 'R2')), throat_type=None,
            max_ratio=1.20, min_ratio=0.80, max_med_dev=6000.0, max_speed_kmh=250.0,
        )
        if res2['ok']:
            return res2
    return None


def _try_rescue_split(
    ctx: _CorridorContext,
    gtfs_coords: Sequence[Tuple[float, float]],
    stop_coords: Sequence[Tuple[float, float]],
) -> Optional[dict]:
    cum = polyline_cum_m(gtfs_coords)
    opp_types = ('R',) if ctx.tier == 'hsr_strict' else (('HSR',) if ctx.tier == 'conv' else ())
    own_types = ('HSR', 'RR', 'R2') if ctx.tier == 'hsr_strict' else (('R', 'RR', 'R2') if ctx.tier == 'conv' else ('HSR', 'R', 'RR', 'R2'))
    best_mid = -1
    best_score = 1e18
    for i in range(2, len(gtfs_coords) - 2):
        frac = cum[i] / ctx.gtfs_len
        if not (0.28 <= frac <= 0.72):
            continue
        px, py = gtfs_coords[i]
        if not ctx.graph.has_rail_type_near(px, py, own_types, 250.0):
            continue
        if opp_types and ctx.graph.has_rail_type_near(px, py, opp_types, 1500.0):
            continue
        score = abs(frac - 0.5)
        if score < best_score:
            best_score, best_mid = score, i
    if best_mid <= 0:
        return None
    left_r = match_corridor(
        ctx.graph, gtfs_coords[:best_mid + 1], train_class=ctx.tier, stop_coords=stop_coords,
        corridor_radius_m=ctx.corridor_radius_m, source_kind=ctx.source_kind,
        duration_s=ctx.duration_s * (cum[best_mid] / ctx.gtfs_len) if ctx.duration_s > 0 else 0.0,
        allow_rescue_split=False,
    )
    right_r = match_corridor(
        ctx.graph, gtfs_coords[best_mid:], train_class=ctx.tier, stop_coords=stop_coords,
        corridor_radius_m=ctx.corridor_radius_m, source_kind=ctx.source_kind,
        duration_s=ctx.duration_s * (1.0 - cum[best_mid] / ctx.gtfs_len) if ctx.duration_s > 0 else 0.0,
        allow_rescue_split=False,
    )
    if not (left_r['ok'] and right_r['ok']):
        return None
    merged = list(left_r['coords'])
    r_pts = right_r['coords']
    if merged and r_pts and dist_m(merged[-1][0], merged[-1][1], r_pts[0][0], r_pts[0][1]) <= 25.0:
        merged.extend(r_pts[1:])
    else:
        merged.extend(r_pts)
    tot_l = left_r['matchedLen'] + right_r['matchedLen']
    dbl_ratio = (
        left_r['doubleTrackRatio'] * left_r['matchedLen']
        + right_r['doubleTrackRatio'] * right_r['matchedLen']
    ) / max(1.0, tot_l)
    directed = dbl_ratio >= 0.45
    return {
        'ok': True,
        'coords': merged,
        'directed': directed,
        'doubleTrackRatio': round(dbl_ratio, 3),
        'flags': FLAG_OSM_ROUTED | (FLAG_DIRECTED if directed else 0),
        'passUsed': max(left_r.get('passUsed', 1), right_r.get('passUsed', 1)),
        'rescueSplit': True,
        'matchedLen': tot_l,
        'medDev': max(left_r.get('medDev', 0.0), right_r.get('medDev', 0.0)),
        'p90Dev': max(left_r.get('p90Dev', 0.0), right_r.get('p90Dev', 0.0)),
        'hsrM': left_r.get('hsrM', 0.0) + right_r.get('hsrM', 0.0),
        'convM': left_r.get('convM', 0.0) + right_r.get('convM', 0.0),
        'mixedHsrM': left_r.get('mixedHsrM', 0.0) + right_r.get('mixedHsrM', 0.0),
        'rNearHsrM': left_r.get('rNearHsrM', 0.0) + right_r.get('rNearHsrM', 0.0),
        'hsrNearRM': left_r.get('hsrNearRM', 0.0) + right_r.get('hsrNearRM', 0.0),
        'startEid': left_r.get('startEid'),
        'endEid': right_r.get('endEid'),
        'startIsPlatform': left_r.get('startIsPlatform', False),
        'endIsPlatform': right_r.get('endIsPlatform', False),
        'headSeq': left_r.get('headSeq', []),
        'endPt': right_r.get('endPt'),
    }


def match_corridor(
    graph: OsmRailGraph,
    gtfs_coords: Sequence[Tuple[float, float]],
    train_class: str = 'hsr_strict',
    stop_coords: Sequence[Tuple[float, float]] = (),
    corridor_radius_m: float = 900.0,
    source_kind: str = 'gtfs',
    duration_s: float = 0.0,
    allow_rescue_split: bool = True,
) -> dict:
    """Stop-anchored corridor-guided A* map-matching with 3-tier class isolation and guarded Pass 2."""
    tier = normalize_train_tier(train_class)
    if len(gtfs_coords) < 2:
        return {'ok': False, 'reason': 'too_short'}
    if polyline_length_m(gtfs_coords) < 50.0:
        return {'ok': False, 'reason': 'tiny_leg'}

    orig_start, orig_end, head_stripped, tail_stripped, clean_ref, gtfs_len, orig_len, hairpin_pruned = _clean_reference_corridor(
        gtfs_coords, source_kind=source_kind,
    )
    clean_len = polyline_length_m(clean_ref)
    if clean_len < 30.0:
        return {'ok': False, 'reason': 'tiny_leg'}
    macro_target = min(300.0, max(25.0, clean_len * 0.25))
    start_brg = chord_bearing_from_start(clean_ref, target_m=macro_target)
    end_brg = chord_bearing_to_end(clean_ref, target_m=macro_target)
    ref_samples, ref_grid = _sample_corridor(clean_ref, clean_len, start_brg, end_brg)
    if not ref_samples:
        return {'ok': False, 'reason': 'tiny_leg'}

    ctx = _CorridorContext(
        graph=graph,
        tier=tier,
        source_kind=source_kind,
        duration_s=duration_s,
        corridor_radius_m=corridor_radius_m,
        gtfs_len=gtfs_len,
        orig_gtfs_len=orig_len,
        clean_ref=clean_ref,
        hairpin_pruned=hairpin_pruned,
        start_pt=orig_start if head_stripped else clean_ref[0],
        end_pt=orig_end if tail_stripped else clean_ref[-1],
        start_alt_pt=clean_ref[0] if head_stripped else None,
        end_alt_pt=clean_ref[-1] if tail_stripped else None,
        start_brg=start_brg,
        end_brg=end_brg,
        all_stops=list(stop_coords) + [orig_start, orig_end, clean_ref[0], clean_ref[-1]],
        ref_samples=ref_samples,
        ref_grid=ref_grid,
    )

    res1 = _run_pass1(ctx)
    res2 = _try_pass2(ctx, res1)
    if res2 is not None:
        return res2
    if res1['ok']:
        return res1
    if allow_rescue_split and ctx.gtfs_len > 180000.0 and len(gtfs_coords) >= 6:
        rescue = _try_rescue_split(ctx, gtfs_coords, stop_coords)
        if rescue is not None:
            return rescue
    return res1
