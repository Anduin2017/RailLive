"""Geometry, packing, simplification, and stop-reparameterization helpers for OSM routing."""
from __future__ import annotations

from array import array
import collections
import json
import math
from pathlib import Path
import sys
from typing import Dict, List, Optional, Sequence, Tuple
import zlib

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if not (ROOT / 'train_classes.py').is_file() and len(ROOT.parents) >= 2:
    _BACKEND_DIR = ROOT.parents[1] / 'backend'
    if (_BACKEND_DIR / 'train_classes.py').is_file() and str(_BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(_BACKEND_DIR))

from train_classes import classify_train_tier, is_fast_train_number, normalize_train_tier  # noqa: F401

OSM_ROUTES = ROOT / 'data/osm-routes.sqlite'
DEG_M = 111320.0
EARTH_M = math.pi * 6371008.8 / 180.0

FLAG_DIRECTED = 1
FLAG_OSM_ROUTED = 2
ALGO_VERSION = 'v2.9-dec28-clean-and-spiral-guard'

# Known corridors where conventional Z/N/V passenger trains genuinely share
# HSR-tagged passenger infrastructure (e.g., Qinshen passenger line, Hainan Ring).
MIXED_CONV_ON_HSR_LINES = frozenset({
    '京哈线',
    '秦沈客专线',
    '海南西环高速线',
    '海南东环高速线',
})


def pack_blob(value) -> bytes:
    return zlib.compress(json.dumps(value, separators=(',', ':')).encode(), 6)


def unpack_blob(blob: bytes):
    return json.loads(zlib.decompress(blob))


def pack_track_arrays(ds: Sequence[float], coords: Sequence[Tuple[float, float]]) -> bytes:
    """Compact delta-encoded 32-bit int array (d_cm, lon_1e6, lat_1e6) for fast I/O & high gzip ratio."""
    arr = array('i')
    pd = px = py = 0
    for d, (x, y) in zip(ds, coords):
        id_ = int(round(d * 100.0))
        ix = int(round(x * 1e6))
        iy = int(round(y * 1e6))
        arr.append(id_ - pd)
        arr.append(ix - px)
        arr.append(iy - py)
        pd, px, py = id_, ix, iy
    if sys.byteorder != 'little':
        arr.byteswap()
    return arr.tobytes()


def unpack_track_arrays(blob: bytes) -> Tuple[List[float], List[List[float]]]:
    arr = array('i')
    arr.frombytes(blob)
    if sys.byteorder != 'little':
        arr.byteswap()
    ds: List[float] = []
    coords: List[List[float]] = []
    pd = px = py = 0
    for i in range(0, len(arr), 3):
        pd += arr[i]
        px += arr[i + 1]
        py += arr[i + 2]
        ds.append(pd / 100.0)
        coords.append([px / 1e6, py / 1e6])
    return ds, coords


def pack_json_raw(value) -> bytes:
    return json.dumps(value, separators=(',', ':')).encode()


def unpack_json_raw(blob: bytes):
    return json.loads(blob)


def meters_xy(lon1: float, lat1: float, lon2: float, lat2: float) -> Tuple[float, float]:
    cos_lat = math.cos(math.radians(0.5 * (lat1 + lat2)))
    return (lon2 - lon1) * DEG_M * cos_lat, (lat2 - lat1) * DEG_M


def dist_m(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    dx, dy = meters_xy(lon1, lat1, lon2, lat2)
    return math.hypot(dx, dy)


def gtfs_dist_m(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    """Match `train-motion.js` / `train_relations.py` Euclidean distance metric."""
    return EARTH_M * math.hypot((lon2 - lon1) * math.cos((lat1 + lat2) * math.pi / 360.0), lat2 - lat1)


def bearing_deg(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    dx, dy = meters_xy(lon1, lat1, lon2, lat2)
    if dx == 0.0 and dy == 0.0:
        return 0.0
    return (math.degrees(math.atan2(dx, dy)) + 360.0) % 360.0


def angle_diff(a: float, b: float) -> float:
    return abs(((a - b) % 360.0 + 540.0) % 360.0 - 180.0)


def point_seg_dist_m(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> Tuple[float, float]:
    cos_lat = math.cos(math.radians(py))
    sx = (bx - ax) * DEG_M * cos_lat
    sy = (by - ay) * DEG_M
    vx = (px - ax) * DEG_M * cos_lat
    vy = (py - ay) * DEG_M
    l2 = sx * sx + sy * sy
    if l2 <= 1e-9:
        return math.hypot(vx, vy), 0.0
    t = max(0.0, min(1.0, (vx * sx + vy * sy) / l2))
    return math.hypot(vx - t * sx, vy - t * sy), t


def polyline_length_m(coords: Sequence[Tuple[float, float]]) -> float:
    total = 0.0
    for (x1, y1), (x2, y2) in zip(coords, coords[1:]):
        total += dist_m(x1, y1, x2, y2)
    return total


def polyline_cum_m(coords: Sequence[Tuple[float, float]]) -> List[float]:
    out = [0.0]
    for (x1, y1), (x2, y2) in zip(coords, coords[1:]):
        out.append(out[-1] + gtfs_dist_m(x1, y1, x2, y2))
    return out


def simplify_dp_m(
    coords: Sequence[Tuple[float, float]],
    tol_m: float = 1.2,
    max_seg_m: float = 1400.0,
) -> List[Tuple[float, float]]:
    n = len(coords)
    if n <= 2:
        return list(coords)
    keep = [False] * n
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        a, b = stack.pop()
        if b <= a + 1:
            continue
        ax, ay = coords[a]
        bx, by = coords[b]
        best_i = -1
        best_d = -1.0
        for i in range(a + 1, b):
            d, _ = point_seg_dist_m(coords[i][0], coords[i][1], ax, ay, bx, by)
            if d > best_d:
                best_d = d
                best_i = i
        if best_d > tol_m and best_i > a:
            keep[best_i] = True
            stack.append((a, best_i))
            stack.append((best_i, b))
        elif max_seg_m > 0.0 and dist_m(ax, ay, bx, by) > max_seg_m:
            mid = (a + b) // 2
            if a < mid < b:
                keep[mid] = True
                stack.append((a, mid))
                stack.append((mid, b))
    # Subdivide long straight edges so pass-through stops stay within max_seg_m / 2 of a vertex.
    kept = [coords[i] for i in range(n) if keep[i]]
    if max_seg_m <= 0.0:
        return kept
    out = [kept[0]]
    for pt in kept[1:]:
        prev = out[-1]
        seg_l = dist_m(prev[0], prev[1], pt[0], pt[1])
        if seg_l > max_seg_m:
            steps = int(math.ceil(seg_l / max_seg_m))
            for k in range(1, steps):
                f = k / steps
                out.append((prev[0] + f * (pt[0] - prev[0]), prev[1] + f * (pt[1] - prev[1])))
        out.append(pt)
    return out


def adaptive_simplify_dp_m(
    coords: Sequence[Tuple[float, float]],
    stop_coords: Sequence[Tuple[float, float]],
    hub_tol_m: float = 1.0,
    main_tol_m: float = 2.5,
    hub_radius_m: float = 1500.0,
) -> List[Tuple[float, float]]:
    """Keep 1.0 m precision near stations/turnouts while simplifying open mainlines to 2.5 m."""
    n = len(coords)
    if n <= 2:
        return list(coords)
    if not stop_coords:
        return simplify_dp_m(coords, tol_m=main_tol_m)

    near = []
    for x, y in coords:
        is_near = False
        for sx, sy in stop_coords:
            if abs(x - sx) < 0.022 and abs(y - sy) < 0.018 and dist_m(x, y, sx, sy) <= hub_radius_m:
                is_near = True
                break
        near.append(is_near)

    out: List[Tuple[float, float]] = []
    start = 0
    while start < n - 1:
        flag = near[start]
        end = start + 1
        while end < n - 1 and near[end] == flag:
            end += 1
        seg = simplify_dp_m(coords[start:end + 1], tol_m=hub_tol_m if flag else main_tol_m)
        if out:
            out.extend(seg[1:])
        else:
            out.extend(seg)
        start = end
    return out


def decode_microdeg(d: Sequence[int]) -> List[Tuple[int, int]]:
    pts = []
    px = py = 0
    for i in range(0, len(d), 2):
        px += d[i]
        py += d[i + 1]
        pts.append((px, py))
    return pts


def chord_bearing_from_start(coords: Sequence[Tuple[float, float]], target_m: float = 300.0) -> float:
    x0, y0 = coords[0]
    acc = 0.0
    for i in range(1, len(coords)):
        px, py = coords[i - 1]
        x1, y1 = coords[i]
        seg = dist_m(px, py, x1, y1)
        if acc + seg >= target_m and seg > 1e-6:
            frac = max(0.0, min(1.0, (target_m - acc) / seg))
            tx = px + frac * (x1 - px)
            ty = py + frac * (y1 - py)
            if dist_m(x0, y0, tx, ty) >= 1.0:
                return bearing_deg(x0, y0, tx, ty)
        acc += seg
        if i == len(coords) - 1 and dist_m(x0, y0, x1, y1) >= 0.1:
            return bearing_deg(x0, y0, x1, y1)
    return 0.0


def chord_bearing_to_end(coords: Sequence[Tuple[float, float]], target_m: float = 300.0) -> float:
    xn, yn = coords[-1]
    acc = 0.0
    for i in range(len(coords) - 2, -1, -1):
        x0, y0 = coords[i]
        nx, ny = coords[i + 1]
        seg = dist_m(x0, y0, nx, ny)
        if acc + seg >= target_m and seg > 1e-6:
            frac = max(0.0, min(1.0, (target_m - acc) / seg))
            tx = nx + frac * (x0 - nx)
            ty = ny + frac * (y0 - ny)
            if dist_m(tx, ty, xn, yn) >= 1.0:
                return bearing_deg(tx, ty, xn, yn)
        acc += seg
        if i == 0 and dist_m(x0, y0, xn, yn) >= 0.1:
            return bearing_deg(x0, y0, xn, yn)
    return 0.0


def sanitize_way_zfolds(
    coords: Sequence[Tuple[float, float]],
    max_fold_m: float = 250.0,
) -> List[Tuple[float, float]]:
    """Remove single-way OSM mapper out-of-order node zig-zags (A -> C -> B -> D).

    A real railway track inside one non-branching way cannot execute two
    consecutive >100 deg hairpin turns within 250 m that resume the original
    forward heading. Dropping the two out-of-order interior vertices restores
    strict monotonic track geometry without altering genuine curves.
    """
    pts = list(coords)
    changed = True
    while changed and len(pts) >= 4:
        changed = False
        i = 1
        while i + 2 < len(pts):
            p0, p1, p2, p3 = pts[i - 1], pts[i], pts[i + 1], pts[i + 2]
            d_mid = dist_m(p1[0], p1[1], p2[0], p2[1])
            if 0.5 <= d_mid <= max_fold_m:
                d_in = dist_m(p0[0], p0[1], p1[0], p1[1])
                d_out = dist_m(p2[0], p2[1], p3[0], p3[1])
                if d_in >= 0.5 and d_out >= 0.5:
                    b_in = bearing_deg(p0[0], p0[1], p1[0], p1[1])
                    b_mid = bearing_deg(p1[0], p1[1], p2[0], p2[1])
                    b_out = bearing_deg(p2[0], p2[1], p3[0], p3[1])
                    b_span = bearing_deg(p0[0], p0[1], p3[0], p3[1])
                    if (
                        angle_diff(b_in, b_mid) > 100.0
                        and angle_diff(b_mid, b_out) > 100.0
                        and angle_diff(b_in, b_out) < 45.0
                        and angle_diff(b_in, b_span) < 45.0
                    ):
                        del pts[i:i + 2]
                        changed = True
                        continue
            i += 1
    return pts


def strip_endpoint_hooks(
    coords: Sequence[Tuple[float, float]],
    max_hook_m: float = 800.0,
    min_hook_angle_deg: float = 45.0,
) -> Tuple[List[Tuple[float, float]], bool, bool]:
    """Strip at most ONE outermost synthetic station-pin hook at start and/or end.

    `departure_paths.py` and `infer_routes.py` prepend/append the station marker pin
    (`[station_pin, first_track_node, ..., last_track_node, station_pin]`), which can
    create a 4-450 m perpendicular or backwards stub that poisons departure/arrival
    bearing estimation. Strictly inspects ONLY the outermost single vertex at each end
    (and only when `len(pts) >= 3`) so genuine station exit curves are never eaten.
    """
    pts: List[Tuple[float, float]] = []
    for p in coords:
        if not pts or dist_m(pts[-1][0], pts[-1][1], p[0], p[1]) >= 0.5:
            pts.append((float(p[0]), float(p[1])))
    if len(pts) < 3:
        return (list(coords) if len(pts) < 2 else pts), False, False

    head_stripped = False
    d_head = dist_m(pts[0][0], pts[0][1], pts[1][0], pts[1][1])
    if d_head <= max_hook_m:
        b_head = bearing_deg(pts[0][0], pts[0][1], pts[1][0], pts[1][1])
        macro_out = chord_bearing_from_start(pts[1:], target_m=300.0)
        ang_head = angle_diff(b_head, macro_out)
        if ang_head > min_hook_angle_deg or (d_head <= 25.0 and ang_head > 25.0):
            pts = pts[1:]
            head_stripped = True

    tail_stripped = False
    if len(pts) >= 3:
        d_tail = dist_m(pts[-2][0], pts[-2][1], pts[-1][0], pts[-1][1])
        if d_tail <= max_hook_m:
            b_tail = bearing_deg(pts[-2][0], pts[-2][1], pts[-1][0], pts[-1][1])
            macro_in = chord_bearing_to_end(pts[:-1], target_m=300.0)
            ang_tail = angle_diff(macro_in, b_tail)
            if ang_tail > min_hook_angle_deg or (d_tail <= 25.0 and ang_tail > 25.0):
                pts = pts[:-1]
                tail_stripped = True

    return pts, head_stripped, tail_stripped


def detect_reversals(
    coords: Sequence[Tuple[float, float]],
    min_leg_m: float = 300.0,
    min_turn_deg: float = 135.0,
) -> List[int]:
    """Return interior vertex indices where the polyline makes a true station reversal.

    Walks back/forward >= 150 m (and verifies >= min_leg_m span on both sides) so short
    50-120 m GTFS hub dog-legs are NOT mistaken for reversals.
    """
    n = len(coords)
    if n < 3:
        return []
    cum = polyline_cum_m(coords)
    total = cum[-1]
    if total < 2.0 * min_leg_m:
        return []

    reversals: List[int] = []
    last_rev_d = -1e9
    for i in range(1, n - 1):
        di = cum[i]
        if di < min_leg_m or (total - di) < min_leg_m or (di - last_rev_d) < 400.0:
            continue
        j = i - 1
        while j > 0 and di - cum[j] < 160.0:
            j -= 1
        k = i + 1
        while k < n - 1 and cum[k] - di < 160.0:
            k += 1
        if di - cum[j] < 120.0 or cum[k] - di < 120.0:
            continue
        in_brg = bearing_deg(coords[j][0], coords[j][1], coords[i][0], coords[i][1])
        out_brg = bearing_deg(coords[i][0], coords[i][1], coords[k][0], coords[k][1])
        if angle_diff(in_brg, out_brg) < min_turn_deg:
            continue
        j2 = j
        while j2 > 0 and di - cum[j2] < min_leg_m:
            j2 -= 1
        k2 = k
        while k2 < n - 1 and cum[k2] - di < min_leg_m:
            k2 += 1
        in_brg2 = bearing_deg(coords[j2][0], coords[j2][1], coords[i][0], coords[i][1])
        out_brg2 = bearing_deg(coords[i][0], coords[i][1], coords[k2][0], coords[k2][1])
        if angle_diff(in_brg2, out_brg2) >= min_turn_deg - 10.0:
            reversals.append(i)
            last_rev_d = di
    return reversals


def inject_stops_into_polyline(
    coords: Sequence[Tuple[float, float]],
    ds: Sequence[float],
    stop_coords: Sequence[Tuple[float, float]],
    max_proj_m: float = 1200.0,
    min_gap_m: float = 1200.0,
) -> Tuple[List[Tuple[float, float]], List[float], List[int]]:
    """Insert collinear projected stop vertices into a GTFS shape polyline.

    Preserves exact 0.00 m geometry and cumulative distances `ds`, while guaranteeing
    that every interior stop falls on an exact vertex index for Stop-to-Stop routing.
    Returns `(new_coords, new_ds, stop_vertex_indices)` where indices always include 0 and last.
    """
    n = len(coords)
    if n < 2:
        return list(coords), list(ds), [0]
    d0, d1 = float(ds[0]), float(ds[-1])
    if not stop_coords or d1 - d0 < 2.0 * min_gap_m:
        return list(coords), list(ds), [0, n - 1]

    projections: List[Tuple[float, int, float, Tuple[float, float]]] = []
    for sx, sy in stop_coords:
        best_d = 1e18
        best_i = -1
        best_t = 0.0
        best_s = 0.0
        best_pt = coords[0]
        for i in range(n - 1):
            ax, ay = coords[i]
            bx, by = coords[i + 1]
            if abs(sx - ax) > 0.025 and abs(sx - bx) > 0.025 and ((ax < sx and bx < sx) or (ax > sx and bx > sx)):
                continue
            if abs(sy - ay) > 0.025 and abs(sy - by) > 0.025 and ((ay < sy and by < sy) or (ay > sy and by > sy)):
                continue
            d, t = point_seg_dist_m(sx, sy, ax, ay, bx, by)
            if d < best_d:
                best_d = d
                best_i = i
                best_t = t
                best_s = ds[i] + t * (ds[i + 1] - ds[i])
                best_pt = (ax + t * (bx - ax), ay + t * (by - ay))
        if best_i >= 0 and best_d <= max_proj_m and (d0 + min_gap_m <= best_s <= d1 - min_gap_m):
            projections.append((best_s, best_i, best_t, best_pt))

    if not projections:
        return list(coords), list(ds), [0, n - 1]

    projections.sort(key=lambda item: item[0])
    kept: List[Tuple[float, int, float, Tuple[float, float]]] = []
    for item in projections:
        if not kept or item[0] - kept[-1][0] >= min_gap_m:
            kept.append(item)

    by_seg: Dict[int, List[Tuple[float, float, Tuple[float, float]]]] = collections.defaultdict(list)
    for s_val, seg_i, t_val, pt in kept:
        by_seg[seg_i].append((t_val, s_val, pt))

    out_coords: List[Tuple[float, float]] = [coords[0]]
    out_ds: List[float] = [float(ds[0])]
    cut_indices: List[int] = [0]

    for i in range(n - 1):
        if i in by_seg:
            for t_val, s_val, pt in sorted(by_seg[i], key=lambda x: x[0]):
                if t_val <= 1e-4 or s_val - out_ds[-1] < 2.0:
                    if cut_indices[-1] != len(out_coords) - 1:
                        cut_indices.append(len(out_coords) - 1)
                elif t_val >= 1.0 - 1e-4 or ds[i + 1] - s_val < 2.0:
                    pass
                else:
                    out_coords.append(pt)
                    out_ds.append(s_val)
                    cut_indices.append(len(out_coords) - 1)
        out_coords.append(coords[i + 1])
        out_ds.append(float(ds[i + 1]))
        if i in by_seg:
            for t_val, s_val, _ in by_seg[i]:
                if t_val >= 1.0 - 1e-4 or ds[i + 1] - s_val < 2.0:
                    if cut_indices[-1] != len(out_coords) - 1:
                        cut_indices.append(len(out_coords) - 1)

    if cut_indices[-1] != len(out_coords) - 1:
        cut_indices.append(len(out_coords) - 1)
    return out_coords, out_ds, cut_indices


def split_span_into_chunks(
    coords: Sequence[Tuple[float, float]],
    ds: Sequence[float],
    stop_coords: Sequence[Tuple[float, float]],
    chunk_m: float = 30000.0,
    stop_guard_m: float = 1800.0,
) -> List[Tuple[int, int]]:
    """Split a continuous span into ~30 km chunks without cutting inside station throats."""
    n = len(coords)
    if n < 2:
        return []
    cuts = [0]
    last_d = ds[0]
    for i in range(1, n - 1):
        if ds[i] - last_d < chunk_m:
            continue
        if ds[-1] - ds[i] < 6000.0:
            continue
        x, y = coords[i]
        near_stop = any(
            abs(x - sx) < 0.025 and abs(y - sy) < 0.022 and dist_m(x, y, sx, sy) <= stop_guard_m
            for sx, sy in stop_coords
        )
        if near_stop:
            continue
        cuts.append(i)
        last_d = ds[i]
    cuts.append(n - 1)
    return [(a, b) for a, b in zip(cuts, cuts[1:]) if b > a]


def project_point_on_polyline(
    px: float,
    py: float,
    coords: Sequence[Tuple[float, float]],
    cum: Sequence[float],
) -> Tuple[float, float, Tuple[float, float]]:
    """Return (dist_m, s_along_m, projected_lonlat)."""
    best_d = 1e18
    best_s = 0.0
    best_pt = coords[0]
    for i in range(len(coords) - 1):
        ax, ay = coords[i]
        bx, by = coords[i + 1]
        if abs(px - ax) > 0.02 and abs(px - bx) > 0.02 and ((ax < px and bx < px) or (ax > px and bx > px)):
            continue
        if abs(py - ay) > 0.02 and abs(py - by) > 0.02 and ((ay < py and by < py) or (ay > py and by > py)):
            continue
        d, t = point_seg_dist_m(px, py, ax, ay, bx, by)
        if d < best_d:
            best_d = d
            best_s = cum[i] + t * (cum[i + 1] - cum[i])
            best_pt = (ax + t * (bx - ax), ay + t * (by - ay))
    return best_d, best_s, best_pt


def _insert_reparam_anchors(
    clean: List[Tuple[float, float]],
    osm_cum: List[float],
    anchors: List[Tuple[float, float, Optional[Tuple[float, float]]]],
    d0: float,
    d1: float,
) -> Tuple[List[Tuple[float, float]], List[float], List[Tuple[int, float]]]:
    if len(anchors) <= 2:
        return clean, osm_cum, [(0, d0), (len(clean) - 1, d1)]
    new_pts: List[Tuple[float, float]] = [clean[0]]
    new_cum: List[float] = [0.0]
    anchor_vidx: List[Tuple[int, float]] = [(0, d0)]
    ai = 1
    for seg_i in range(len(clean) - 1):
        s_a, s_b = osm_cum[seg_i], osm_cum[seg_i + 1]
        while ai < len(anchors) - 1 and anchors[ai][0] <= s_b + 1e-6:
            a_s, a_d, a_pt = anchors[ai]
            if a_s <= s_a + 1.5:
                idx = len(new_pts) - 1
                if idx > anchor_vidx[-1][0]:
                    anchor_vidx.append((idx, a_d))
            elif s_b - a_s <= 1.5:
                break
            elif a_pt is not None and a_pt != new_pts[-1] and a_pt != clean[seg_i + 1]:
                new_pts.append(a_pt)
                new_cum.append(a_s)
                anchor_vidx.append((len(new_pts) - 1, a_d))
            ai += 1
        if clean[seg_i + 1] != new_pts[-1]:
            new_pts.append(clean[seg_i + 1])
            new_cum.append(s_b)
        while ai < len(anchors) - 1 and anchors[ai][0] <= s_b + 1.5:
            _, a_d, _ = anchors[ai]
            idx = len(new_pts) - 1
            if idx > anchor_vidx[-1][0]:
                anchor_vidx.append((idx, a_d))
            ai += 1
    if anchor_vidx[-1][0] < len(new_pts) - 1:
        anchor_vidx.append((len(new_pts) - 1, d1))
    else:
        anchor_vidx[-1] = (len(new_pts) - 1, d1)
    return new_pts, new_cum, anchor_vidx


def reparameterize_chunk_with_stops(
    osm_coords: List[Tuple[float, float]],
    orig_ds: Sequence[float],
    orig_coords: Sequence[Tuple[float, float]],
    stop_coords: Sequence[Tuple[float, float]],
    flags: int,
) -> Tuple[List[float], List[Tuple[float, float]], List[Tuple[int, int, float, float, int]]]:
    """Map OSM chunk arc-length onto exact original GTFS distances, pinning interior stops."""
    d0 = float(orig_ds[0])
    d1 = float(orig_ds[-1])
    pts = [(round(x, 6), round(y, 6)) for x, y in osm_coords]
    clean: List[Tuple[float, float]] = [pts[0]]
    for pt in pts[1:]:
        if pt != clean[-1]:
            clean.append(pt)
    if len(clean) < 2:
        clean = [pts[0], pts[-1]]
    osm_cum = polyline_cum_m(clean)
    osm_total = osm_cum[-1]
    if osm_total <= 1e-6 or d1 <= d0 + 1e-6:
        ds = [d0 + (d1 - d0) * (i / max(1, len(clean) - 1)) for i in range(len(clean))]
        return ds, clean, [(0, len(clean) - 1, d0, d1, flags)]

    orig_local_cum = [float(d) for d in orig_ds]
    raw_anchors: List[Tuple[float, float, Tuple[float, float]]] = []
    for sx, sy in stop_coords:
        od, os_at, _ = project_point_on_polyline(sx, sy, orig_coords, orig_local_cum)
        if od > 1200.0 or not (d0 + 40.0 < os_at < d1 - 40.0):
            continue
        nd, ns_at, npt = project_point_on_polyline(sx, sy, clean, osm_cum)
        if nd > 260.0 or not (20.0 < ns_at < osm_total - 20.0):
            continue
        raw_anchors.append((ns_at, os_at, (round(npt[0], 6), round(npt[1], 6))))

    raw_anchors.sort(key=lambda item: item[0])
    anchors: List[Tuple[float, float, Optional[Tuple[float, float]]]] = [(0.0, d0, None)]
    for ns_at, os_at, npt in raw_anchors:
        ps, pd, _ = anchors[-1]
        if ns_at - ps < 40.0 or os_at - pd < 40.0:
            continue
        if osm_total - ns_at < 40.0 or d1 - os_at < 40.0:
            continue
        ratio_prev = (os_at - pd) / (ns_at - ps)
        ratio_next = (d1 - os_at) / (osm_total - ns_at)
        if 0.80 <= ratio_prev <= 1.25 and 0.80 <= ratio_next <= 1.25:
            anchors.append((ns_at, os_at, npt))
    anchors.append((osm_total, d1, None))

    clean, osm_cum, anchor_vidx = _insert_reparam_anchors(clean, osm_cum, anchors, d0, d1)

    ds = [0.0] * len(clean)
    spans: List[Tuple[int, int, float, float, int]] = []
    for (i0, ad0), (i1, ad1) in zip(anchor_vidx, anchor_vidx[1:]):
        if i1 <= i0:
            continue
        s0, s1 = osm_cum[i0], osm_cum[i1]
        s_span = s1 - s0
        d_span = ad1 - ad0
        for idx in range(i0, i1 + 1):
            frac = ((osm_cum[idx] - s0) / s_span) if s_span > 1e-9 else ((idx - i0) / (i1 - i0))
            val = ad0 + frac * d_span
            if idx > 0 and val < ds[idx - 1]:
                val = ds[idx - 1]
            ds[idx] = val
        spans.append((i0, i1, ad0, ad1, flags))
    ds[0] = d0
    ds[-1] = d1
    return ds, clean, spans
