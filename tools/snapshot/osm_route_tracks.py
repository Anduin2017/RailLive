"""Snap nationwide train trajectories onto real OSM railway switch topology.

Decoupled post-processing stage running after `region_live` and before `space_tiles`.
Reads the pinned lossless pure WGS-84 OSM railway archive (`inputs/osm-rail.json`) and
produces `data/osm-routes.sqlite` with:
  - Directed edge-state map-matching (<= 42 deg turnout constraint, 3D overpass separation).
  - Automatic parallel double-track detection + China Railway left-hand track preference.
  - Train-class isolation (HSR/EMU vs conventional, Dec-28 scheme aware).
  - Mid-route station reversal & stub-end terminus splitting (> 135 deg reversal detection).
  - Per-chunk length-deviation circuit breaker (<= 5% for >= 10 km, <= 500 m for < 10 km).
  - Adaptive Douglas-Peucker simplification (1.0 m near stops, 2.5 m on open mainlines).
  - Stop-anchored piecewise-linear distance reparameterization (exact timetable/catalog parity).
  - Content-hashed gzip cache and `RAILLIVE_OSM_ROUTE=0` kill switch.
"""
from __future__ import annotations

import argparse
from array import array
import collections
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache
import gzip
import hashlib
import heapq
import json
import lzma
import math
import multiprocessing as mp
import os
from pathlib import Path
import shutil
import sqlite3
import ssl
import subprocess
import sys
import time
from typing import Dict, List, Optional, Sequence, Tuple
import urllib.request
import zlib

ROOT = Path(__file__).resolve().parent
OSM_ROUTES = ROOT / 'data/osm-routes.sqlite'
DEG_M = 111320.0
EARTH_M = math.pi * 6371008.8 / 180.0

FLAG_DIRECTED = 1
FLAG_OSM_ROUTED = 2
ALGO_VERSION = 'v2.2-hairpin-elimination'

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


def simplify_dp_m(coords: Sequence[Tuple[float, float]], tol_m: float = 1.2, max_seg_m: float = 1400.0) -> List[Tuple[float, float]]:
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
    # If an original OSM edge itself exceeds max_seg_m, subdivide linearly so every
    # intermediate pass-through station stays within <= max_seg_m / 2 of a vertex.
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


def is_fast_train_number(number: str, first_day: str = '') -> bool:
    if not number:
        return False
    lead = number[0].upper()
    if lead in ('G', 'D', 'C'):
        return True
    compact = (first_day or '').replace('-', '')
    return compact >= '20261228' and lead in ('T', 'K')


def normalize_train_tier(train_class: str) -> str:
    if train_class in ('hsr', 'hsr_strict'):
        return 'hsr_strict'
    if train_class == 'mixed_emu':
        return 'mixed_emu'
    return 'conv'


def classify_train_tier(
    trip_id: str,
    number: str,
    high_speed: set,
    ordinary: set,
    first_day: str = '',
) -> str:
    """Three-tier rail-class assignment reusing departure_paths authority sets.

    - hsr_strict: G, post-12/28 高T/高K, and 200+ km/h D/C in high_speed_trips(db)
    - mixed_emu: 160 km/h CR200J D/C excluded from high_speed_trips + suburban S
    - conv: pre-12/28 legacy T/K, Z/N/V, numeric and Y tourist trains
    """
    if trip_id in high_speed:
        return 'hsr_strict'
    if trip_id in ordinary:
        return 'conv'
    lead = (number or '')[:1].upper()
    if lead in ('D', 'C', 'S'):
        return 'mixed_emu'
    if is_fast_train_number(number, first_day):
        return 'hsr_strict'
    return 'conv'


def detect_reversals(coords: Sequence[Tuple[float, float]], min_leg_m: float = 300.0, min_turn_deg: float = 135.0) -> List[int]:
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
        # Quick local filter before walking chords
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
        ang = angle_diff(in_brg, out_brg)
        if ang < min_turn_deg:
            continue
        # Confirm sustained reversal at 350 m scale as well so a local kink never splits
        j2 = j
        while j2 > 0 and di - cum[j2] < min_leg_m:
            j2 -= 1
        k2 = k
        while k2 < n - 1 and cum[k2] - di < min_leg_m:
            k2 += 1
        in_brg2 = bearing_deg(coords[j2][0], coords[j2][1], coords[i][0], coords[i][1])
        out_brg2 = bearing_deg(coords[i][0], coords[i][1], coords[k2][0], coords[k2][1])
        if angle_diff(in_brg2, out_brg2) >= min_turn_deg - 10.0:
            # Pick sharpest vertex within +-150 m window around i
            best_i = i
            best_ang = ang
            reversals.append(best_i)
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

    # Project stops onto polyline segments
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
    # Deduplicate nearby stops along the track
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
                    # Will snap onto vertex i + 1 right below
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
    px: float, py: float, coords: Sequence[Tuple[float, float]], cum: Sequence[float]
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
    # Remove consecutive duplicate rounded points while keeping endpoints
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

    # Find interior stop anchors on BOTH original GTFS chunk and OSM chunk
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
    # Filter anchors to keep strictly monotonic mapping & healthy local scale [0.80, 1.25]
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

    # Insert exact projected stop vertices into `clean` so every anchor falls on an exact vertex index
    if len(anchors) > 2:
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
                    # Will match seg_i + 1 right after loop appends clean[seg_i + 1]
                    break
                else:
                    if a_pt != new_pts[-1] and a_pt != clean[seg_i + 1]:
                        new_pts.append(a_pt)
                        new_cum.append(a_s)
                        anchor_vidx.append((len(new_pts) - 1, a_d))
                ai += 1
            if clean[seg_i + 1] != new_pts[-1]:
                new_pts.append(clean[seg_i + 1])
                new_cum.append(s_b)
            while ai < len(anchors) - 1 and anchors[ai][0] <= s_b + 1.5:
                a_s, a_d, _ = anchors[ai]
                idx = len(new_pts) - 1
                if idx > anchor_vidx[-1][0]:
                    anchor_vidx.append((idx, a_d))
                ai += 1
        if anchor_vidx[-1][0] < len(new_pts) - 1:
            anchor_vidx.append((len(new_pts) - 1, d1))
        else:
            anchor_vidx[-1] = (len(new_pts) - 1, d1)
        clean = new_pts
        osm_cum = new_cum
    else:
        anchor_vidx = [(0, d0), (len(clean) - 1, d1)]

    # Compute piecewise-linear ds and exact spans
    ds = [0.0] * len(clean)
    spans: List[Tuple[int, int, float, float, int]] = []
    for (i0, ad0), (i1, ad1) in zip(anchor_vidx, anchor_vidx[1:]):
        if i1 <= i0:
            continue
        s0 = osm_cum[i0]
        s1 = osm_cum[i1]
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


@dataclass(slots=True)
class DirEdge:
    eid: int
    u: int
    v: int
    coords: List[Tuple[float, float]]
    length_m: float
    in_bearing: float
    out_bearing: float
    mid_lon: float
    mid_lat: float
    rail_type: str
    service: str
    name: str
    speed: int
    is_platform: bool = False
    is_double_track: bool = False
    left_hand: int = 0


class OsmRailGraph:
    """Directed edge-state OSM railway graph with strict <= 42 deg turnout angles."""

    GRID_DEG = 0.005

    def __init__(self, archive_path: Path, bbox: Optional[Tuple[float, float, float, float]] = None):
        t0 = time.monotonic()
        self.bbox = bbox
        self.nodes: Dict[Tuple[int, int], int] = {}
        self.edges: List[DirEdge] = []
        self.out_adj: Dict[int, List[int]] = collections.defaultdict(list)
        self.grid: Dict[Tuple[int, int], List[int]] = collections.defaultdict(list)
        self.turn_adj: List[List[Tuple[int, float]]] = []

        raw_ways: List[Tuple[dict, List[Tuple[int, int]]]] = []
        plat_grid: Dict[Tuple[int, int], List[Tuple[float, float, float, float, List[Tuple[float, float]]]]] = collections.defaultdict(list)

        with lzma.open(archive_path, 'rt', encoding='utf-8') as f:
            for line in f:
                layer, is_poly, minzoom, props, d = json.loads(line)
                if layer not in ('rail', 'platform'):
                    continue
                if bbox is not None:
                    x0, y0 = d[0] / 1e6, d[1] / 1e6
                    if not (bbox[0] - 0.1 <= x0 <= bbox[2] + 0.1 and bbox[1] - 0.1 <= y0 <= bbox[3] + 0.1):
                        continue
                ipts = decode_microdeg(d)
                if len(ipts) < 2:
                    continue
                if layer == 'platform':
                    fpts = [(x / 1e6, y / 1e6) for x, y in ipts]
                    xs = [p[0] for p in fpts]
                    ys = [p[1] for p in fpts]
                    pb = (min(xs), min(ys), max(xs), max(ys), fpts)
                    gx0, gy0 = math.floor(pb[0] / self.GRID_DEG), math.floor(pb[1] / self.GRID_DEG)
                    gx1, gy1 = math.floor(pb[2] / self.GRID_DEG), math.floor(pb[3] / self.GRID_DEG)
                    for gx in range(gx0, gx1 + 1):
                        for gy in range(gy0, gy1 + 1):
                            plat_grid[(gx, gy)].append(pb)
                else:
                    if bbox is not None:
                        if not any(bbox[0] <= x / 1e6 <= bbox[2] and bbox[1] <= y / 1e6 <= bbox[3] for x, y in ipts):
                            continue
                    raw_ways.append((props, ipts))

        v_count: Dict[Tuple[int, int], int] = collections.Counter()
        for _, ipts in raw_ways:
            v_count[ipts[0]] += 2
            v_count[ipts[-1]] += 2
            for pt in ipts[1:-1]:
                v_count[pt] += 1

        def get_node(pt: Tuple[int, int]) -> int:
            nid = self.nodes.get(pt)
            if nid is None:
                nid = len(self.nodes)
                self.nodes[pt] = nid
            return nid

        def near_platform(coords: List[Tuple[float, float]]) -> bool:
            samples = [coords[0], coords[-1]]
            acc = 0.0
            for a, b in zip(coords, coords[1:]):
                acc += dist_m(a[0], a[1], b[0], b[1])
                if acc >= 60.0:
                    samples.append(b)
                    acc = 0.0
            if len(samples) == 2:
                samples.append(((coords[0][0] + coords[-1][0]) * 0.5, (coords[0][1] + coords[-1][1]) * 0.5))
            for sx, sy in samples:
                gx, gy = math.floor(sx / self.GRID_DEG), math.floor(sy / self.GRID_DEG)
                for dx in (-1, 0, 1):
                    for dy in (-1, 0, 1):
                        for minx, miny, maxx, maxy, poly in plat_grid.get((gx + dx, gy + dy), ()):
                            if not (minx - 0.0003 <= sx <= maxx + 0.0003 and miny - 0.0003 <= sy <= maxy + 0.0003):
                                continue
                            for a, b in zip(poly, poly[1:]):
                                d, _ = point_seg_dist_m(sx, sy, a[0], a[1], b[0], b[1])
                                if d <= 16.0:
                                    return True
            return False

        for props, ipts in raw_ways:
            split_idx = [0]
            for i in range(1, len(ipts) - 1):
                if v_count[ipts[i]] >= 2:
                    split_idx.append(i)
            split_idx.append(len(ipts) - 1)
            rtype = props.get('type', 'R')
            service = props.get('service', 'main')
            name = props.get('name:zh', '')
            speed = int(props.get('speed') or 0)

            for a, b in zip(split_idx, split_idx[1:]):
                seg_i = ipts[a:b + 1]
                if len(seg_i) < 2 or seg_i[0] == seg_i[-1]:
                    continue
                coords = [(x / 1e6, y / 1e6) for x, y in seg_i]
                length = polyline_length_m(coords)
                if length < 0.5:
                    continue
                u = get_node(seg_i[0])
                v = get_node(seg_i[-1])
                mid = coords[len(coords) // 2]
                is_plat = near_platform(coords)

                fwd_id = len(self.edges)
                rev_id = fwd_id + 1
                fwd = DirEdge(
                    eid=fwd_id, u=u, v=v, coords=coords, length_m=length,
                    in_bearing=chord_bearing_from_start(coords),
                    out_bearing=chord_bearing_to_end(coords),
                    mid_lon=mid[0], mid_lat=mid[1],
                    rail_type=rtype, service=service, name=name, speed=speed,
                    is_platform=is_plat,
                )
                rcoords = list(reversed(coords))
                rev = DirEdge(
                    eid=rev_id, u=v, v=u, coords=rcoords, length_m=length,
                    in_bearing=chord_bearing_from_start(rcoords),
                    out_bearing=chord_bearing_to_end(rcoords),
                    mid_lon=mid[0], mid_lat=mid[1],
                    rail_type=rtype, service=service, name=name, speed=speed,
                    is_platform=is_plat,
                )
                self.edges.append(fwd)
                self.edges.append(rev)
                self.out_adj[u].append(fwd_id)
                self.out_adj[v].append(rev_id)

                xs = [c[0] for c in coords]
                ys = [c[1] for c in coords]
                gx0, gy0 = math.floor(min(xs) / self.GRID_DEG), math.floor(min(ys) / self.GRID_DEG)
                gx1, gy1 = math.floor(max(xs) / self.GRID_DEG), math.floor(max(ys) / self.GRID_DEG)
                for gx in range(gx0, gx1 + 1):
                    for gy in range(gy0, gy1 + 1):
                        self.grid[(gx, gy)].append(fwd_id)
                        self.grid[(gx, gy)].append(rev_id)

        # Detect parallel double-track edges & China Railway left-hand side via full-bbox spatial grid
        for e in self.edges:
            if e.eid % 2 != 0 or e.length_m < 12.0 or e.service not in ('main', 'siding'):
                continue
            mid_i = max(0, min(len(e.coords) - 2, (len(e.coords) - 1) // 2))
            p0, p1 = e.coords[mid_i], e.coords[mid_i + 1]
            sx, sy = 0.5 * (p0[0] + p1[0]), 0.5 * (p0[1] + p1[1])
            e_brg = bearing_deg(p0[0], p0[1], p1[0], p1[1])
            rad = math.radians(e_brg)
            fx, fy = math.sin(rad), math.cos(rad)
            gx, gy = math.floor(sx / self.GRID_DEG), math.floor(sy / self.GRID_DEG)
            has_left_partner = False
            has_right_partner = False
            checked = set()
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for other_id in self.grid.get((gx + dx, gy + dy), ()):
                        if other_id % 2 != 0 or other_id == e.eid or other_id in checked:
                            continue
                        checked.add(other_id)
                        o = self.edges[other_id]
                        if o.service not in ('main', 'siding') or o.length_m < 10.0:
                            continue
                        best_d = 999.0
                        best_pt = None
                        best_obrg = 0.0
                        for a, b in zip(o.coords, o.coords[1:]):
                            if abs(sx - a[0]) > 0.005 and abs(sx - b[0]) > 0.005:
                                if (a[0] < sx and b[0] < sx) or (a[0] > sx and b[0] > sx):
                                    continue
                            if abs(sy - a[1]) > 0.004 and abs(sy - b[1]) > 0.004:
                                if (a[1] < sy and b[1] < sy) or (a[1] > sy and b[1] > sy):
                                    continue
                            d, t = point_seg_dist_m(sx, sy, a[0], a[1], b[0], b[1])
                            if d < best_d:
                                best_d = d
                                best_pt = (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
                                best_obrg = bearing_deg(a[0], a[1], b[0], b[1])
                        if 2.2 <= best_d <= 16.0 and best_pt is not None:
                            ang = angle_diff(e_brg, best_obrg)
                            if min(ang, 180.0 - ang) > 18.0:
                                continue
                            vx, vy = meters_xy(sx, sy, best_pt[0], best_pt[1])
                            right_proj = vx * fy - vy * fx
                            if right_proj > 2.0:
                                has_right_partner = True
                            elif right_proj < -2.0:
                                has_left_partner = True
            if has_right_partner or has_left_partner:
                rev = self.edges[e.eid ^ 1]
                e.is_double_track = True
                rev.is_double_track = True
                if has_right_partner and not has_left_partner:
                    e.left_hand = 1
                    rev.left_hand = -1
                elif has_left_partner and not has_right_partner:
                    e.left_hand = -1
                    rev.left_hand = 1

        # Precompute legal edge-to-edge turnout transitions (<= 42 deg)
        self.turn_adj = [[] for _ in range(len(self.edges))]
        for e in self.edges:
            adj = self.turn_adj[e.eid]
            for nxt_id in self.out_adj.get(e.v, ()):
                if nxt_id == (e.eid ^ 1):
                    continue
                nxt = self.edges[nxt_id]
                turn = angle_diff(e.out_bearing, nxt.in_bearing)
                if turn > 42.0:
                    continue
                pen = 0.0
                if turn > 8.0:
                    pen += 12.0 + turn * 0.8
                if nxt.service == 'crossover':
                    pen += 20.0
                adj.append((nxt_id, pen))

        self.build_seconds = round(time.monotonic() - t0, 2)
        self.double_track_edges = sum(1 for e in self.edges if e.is_double_track) // 2
        self.platform_edges = sum(1 for e in self.edges if e.is_platform) // 2
        print(
            f"[OSM Route] Graph built in {self.build_seconds:.2f}s: {len(self.nodes):,} nodes, "
            f"{len(self.edges)//2:,} undirected edges ({self.double_track_edges:,} double-track, "
            f"{self.platform_edges:,} platform tracks)",
            flush=True,
        )

    def nearby_edges(self, lon: float, lat: float, radius_m: float = 400.0) -> List[Tuple[float, float, int]]:
        cells = max(1, math.ceil(radius_m / (self.GRID_DEG * DEG_M * 0.7)))
        gx, gy = math.floor(lon / self.GRID_DEG), math.floor(lat / self.GRID_DEG)
        seen = set()
        out = []
        for dx in range(-cells, cells + 1):
            for dy in range(-cells, cells + 1):
                for eid in self.grid.get((gx + dx, gy + dy), ()):
                    if eid in seen:
                        continue
                    seen.add(eid)
                    e = self.edges[eid]
                    best_d = 1e9
                    best_s = 0.0
                    acc = 0.0
                    for a, b in zip(e.coords, e.coords[1:]):
                        seg_l = dist_m(a[0], a[1], b[0], b[1])
                        d, t = point_seg_dist_m(lon, lat, a[0], a[1], b[0], b[1])
                        if d < best_d:
                            best_d = d
                            best_s = acc + t * seg_l
                        acc += seg_l
                    if best_d <= radius_m:
                        out.append((best_d, best_s / max(1e-6, e.length_m), eid))
        out.sort()
        return out

    def has_rail_type_near(
        self, lon: float, lat: float, rail_types: Sequence[str], radius_m: float = 600.0
    ) -> bool:
        wanted = set(rail_types)
        cells = max(1, math.ceil(radius_m / (self.GRID_DEG * DEG_M * 0.7)))
        gx, gy = math.floor(lon / self.GRID_DEG), math.floor(lat / self.GRID_DEG)
        seen = set()
        for dx in range(-cells, cells + 1):
            for dy in range(-cells, cells + 1):
                for eid in self.grid.get((gx + dx, gy + dy), ()):
                    if eid in seen:
                        continue
                    seen.add(eid)
                    e = self.edges[eid]
                    if e.rail_type not in wanted:
                        continue
                    if dist_m(lon, lat, e.mid_lon, e.mid_lat) <= radius_m + e.length_m * 0.6:
                        for a, b in zip(e.coords, e.coords[1:]):
                            d, _ = point_seg_dist_m(lon, lat, a[0], a[1], b[0], b[1])
                            if d <= radius_m:
                                return True
        return False

    def match_corridor(
        self,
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
        gtfs_len = polyline_length_m(gtfs_coords)
        if gtfs_len < 50.0:
            return {'ok': False, 'reason': 'tiny_leg'}

        orig_start = (float(gtfs_coords[0][0]), float(gtfs_coords[0][1]))
        orig_end = (float(gtfs_coords[-1][0]), float(gtfs_coords[-1][1]))
        hook_free, head_stripped, tail_stripped = strip_endpoint_hooks(gtfs_coords)

        # Strip short (<160 m) sharp (>55 deg) interior GTFS station dog-legs from the reference corridor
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

        # Strip any residual bogus mid-leg hairpin spike (e.g. from raw GTFS or inferred
        # segments between consecutive stops) before building the reference corridor.
        _prune_hairpins = None
        try:
            from shape_excursions import prune_hairpin_excursions as _prune_hairpins
        except ImportError:
            backend_dir = ROOT.parents[1] / 'backend'
            if (backend_dir / 'shape_excursions.py').is_file():
                if str(backend_dir) not in sys.path:
                    sys.path.insert(0, str(backend_dir))
                from shape_excursions import prune_hairpin_excursions as _prune_hairpins
        hairpin_pruned = False
        if _prune_hairpins is not None and len(clean_ref) >= 4:
            # First prune macro >= 1 km spikes (up to 650 m wide parallel tracks), then
            # strip shorter 250-1000 m sharp zigzags/kinks (e.g. tile joins or GTFS kinks).
            pruned_ref, removed_macro = _prune_hairpins(clean_ref, min_arm_m=1000.0, max_sep_m=650.0)
            pruned_ref, removed_micro = _prune_hairpins(pruned_ref, min_arm_m=250.0, max_sep_m=450.0)
            if (removed_macro + removed_micro) >= 400.0 and len(pruned_ref) >= 2:
                clean_ref = pruned_ref
                gtfs_len = polyline_length_m(clean_ref)
                hairpin_pruned = True

        clean_len = polyline_length_m(clean_ref)
        if clean_len < 30.0:
            return {'ok': False, 'reason': 'tiny_leg'}
        macro_target = min(300.0, max(25.0, clean_len * 0.25))
        start_brg = chord_bearing_from_start(clean_ref, target_m=macro_target)
        end_brg = chord_bearing_to_end(clean_ref, target_m=macro_target)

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
        if not ref_samples:
            return {'ok': False, 'reason': 'tiny_leg'}
        ref_samples.append((
            clean_ref[-1][0],
            clean_ref[-1][1],
            acc,
            end_brg,
        ))

        REF_CELL = 0.012
        ref_grid: Dict[Tuple[int, int], List[int]] = collections.defaultdict(list)
        for idx, (rx, ry, _, _) in enumerate(ref_samples):
            ref_grid[(math.floor(rx / REF_CELL), math.floor(ry / REF_CELL))].append(idx)

        def corridor_info(lon: float, lat: float) -> Tuple[float, float, float]:
            gx, gy = math.floor(lon / REF_CELL), math.floor(lat / REF_CELL)
            best_d = 1e9
            best_s = 0.0
            best_b = 0.0
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for idx in ref_grid.get((gx + dx, gy + dy), ()):
                        rx, ry, rs, rb = ref_samples[idx]
                        d = dist_m(lon, lat, rx, ry)
                        if d < best_d:
                            best_d, best_s, best_b = d, rs, rb
            return best_d, best_s, best_b

        def exact_corridor_dist(lon: float, lat: float) -> float:
            d_fast = corridor_info(lon, lat)[0]
            if d_fast < 1e8:
                return d_fast
            best_d = 1e9
            for a, b in zip(clean_ref, clean_ref[1:]):
                d, _ = point_seg_dist_m(lon, lat, a[0], a[1], b[0], b[1])
                if d < best_d:
                    best_d = d
            return best_d

        all_stops = list(stop_coords) + [orig_start, orig_end, clean_ref[0], clean_ref[-1]]

        def near_any_stop(lon: float, lat: float, rad: float = 1800.0) -> bool:
            for sx, sy in all_stops:
                if abs(lon - sx) < 0.025 and abs(lat - sy) < 0.022 and dist_m(lon, lat, sx, sy) <= rad:
                    return True
            return False

        start_pt = orig_start if head_stripped else clean_ref[0]
        end_pt = orig_end if tail_stripped else clean_ref[-1]

        def endpoint_nearby_edges(
            primary: Tuple[float, float],
            secondary: Optional[Tuple[float, float]],
            radius_m: float,
        ) -> List[Tuple[float, float, int]]:
            merged: Dict[int, Tuple[float, float]] = {}
            for d, frac, eid in self.nearby_edges(primary[0], primary[1], radius_m):
                if eid not in merged or d < merged[eid][0]:
                    merged[eid] = (d, frac)
            if secondary is not None:
                for d, frac, eid in self.nearby_edges(secondary[0], secondary[1], radius_m):
                    if eid not in merged or d < merged[eid][0]:
                        merged[eid] = (d, frac)
            return [(d, frac, eid) for eid, (d, frac) in merged.items()]

        start_alt_pt = clean_ref[0] if head_stripped else None
        end_alt_pt = clean_ref[-1] if tail_stripped else None

        def tier_rank(eid: int) -> int:
            rt = self.edges[eid].rail_type
            if tier == 'hsr_strict':
                return 0 if rt == 'HSR' else (1 if rt in ('RR', 'R2', 'YARD') else 2)
            if tier == 'mixed_emu':
                return 0 if rt in ('HSR', 'RR', 'R2') else (1 if rt in ('R', 'YARD') else 2)
            return 0 if rt in ('R', 'RR', 'R2') else (1 if rt == 'YARD' else 2)

        def trim_edge(coords: List[Tuple[float, float]], pt: Tuple[float, float], keep_after: bool) -> List[Tuple[float, float]]:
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

        def build_path_result(seq: List[int], pass_used: int, check_corridor: bool) -> dict:
            out_coords: List[Tuple[float, float]] = []
            for idx, eid in enumerate(seq):
                c = self.edges[eid].coords
                if idx == 0 and len(seq) == 1:
                    c = trim_edge(c, start_pt, True)
                    c = trim_edge(c, end_pt, False)
                elif idx == 0:
                    c = trim_edge(c, start_pt, True)
                elif idx == len(seq) - 1:
                    c = trim_edge(c, end_pt, False)
                for pt in c:
                    if not out_coords or dist_m(out_coords[-1][0], out_coords[-1][1], pt[0], pt[1]) >= 0.3:
                        out_coords.append(pt)

            out_coords = adaptive_simplify_dp_m(out_coords, all_stops, hub_tol_m=1.2, main_tol_m=4.5, hub_radius_m=1200.0)
            matched_len = polyline_length_m(out_coords)
            if len(out_coords) < 2 or matched_len < 30.0:
                return {'ok': False, 'reason': 'degenerate'}

            len_ratio = matched_len / max(1.0, gtfs_len)
            len_diff = abs(matched_len - gtfs_len)
            if pass_used == 1:
                if gtfs_len >= 10000.0:
                    if not (0.93 <= len_ratio <= 1.07):
                        return {'ok': False, 'reason': 'len_circuit_breaker'}
                elif gtfs_len >= 1000.0:
                    if len_diff > 500.0 or not (0.85 <= len_ratio <= 1.15):
                        return {'ok': False, 'reason': 'len_circuit_breaker'}
                else:
                    if len_diff > 250.0:
                        return {'ok': False, 'reason': 'len_circuit_breaker'}

            devs = sorted(
                corridor_info(x, y)[0] if check_corridor else exact_corridor_dist(x, y)
                for x, y in out_coords
            )
            med_dev = devs[len(devs) // 2]
            p90_dev = devs[int(len(devs) * 0.90)]
            p95_dev = devs[int(len(devs) * 0.95)]
            if check_corridor and (med_dev > 340.0 or p95_dev > 760.0):
                return {'ok': False, 'reason': 'corridor_deviation'}

            hsr_m = conv_m = yard_m = link_m = dbl_len = tot_edge_len = mixed_hsr_m = 0.0
            r_near_hsr_m = hsr_near_r_m = 0.0
            for eid in seq:
                e = self.edges[eid]
                el = e.length_m
                tot_edge_len += el
                if e.is_double_track:
                    dbl_len += el
                if e.rail_type == 'HSR':
                    hsr_m += el
                    if e.name in MIXED_CONV_ON_HSR_LINES:
                        mixed_hsr_m += el
                    if tier == 'conv' and self.has_rail_type_near(e.mid_lon, e.mid_lat, ('R',), 600.0):
                        hsr_near_r_m += el
                elif e.rail_type == 'R':
                    conv_m += el
                    if tier == 'hsr_strict' and self.has_rail_type_near(e.mid_lon, e.mid_lat, ('HSR',), 600.0):
                        r_near_hsr_m += el
                elif e.rail_type in ('RR', 'R2'):
                    link_m += el
                else:
                    yard_m += el

            dbl_ratio = dbl_len / max(1.0, tot_edge_len)
            directed = dbl_ratio >= 0.45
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
                'hairpinPruned': hairpin_pruned,
            }

        def run_pass1() -> dict:
            ep_rad = 600.0 if gtfs_len >= 1000.0 else 400.0
            raw_starts = [
                (d, frac, eid) for d, frac, eid in endpoint_nearby_edges(start_pt, start_alt_pt, ep_rad)
                if angle_diff(self.edges[eid].out_bearing, start_brg) <= 80.0
            ]
            raw_goals = [
                (d, frac, eid) for d, frac, eid in endpoint_nearby_edges(end_pt, end_alt_pt, ep_rad)
                if angle_diff(self.edges[eid].in_bearing, end_brg) <= 80.0
            ]
            if not raw_starts or not raw_goals:
                return {'ok': False, 'reason': 'no_endpoints'}

            # Sort by (tier priority, distance) and allow up to 96 candidates so secondary
            # yards at 40+ track mega-hubs (e.g., Shijiazhuang Shiji HSR yard) are never dropped.
            raw_starts.sort(key=lambda item: (tier_rank(item[2]), item[0]))
            raw_goals.sort(key=lambda item: (tier_rank(item[2]), item[0]))
            start_cands = raw_starts[:96]
            goal_cands = {eid: (d, frac) for d, frac, eid in raw_goals[:120]}
            start_cand_map = {eid: (d, frac) for d, frac, eid in start_cands}

            def edge_cost(eid: int) -> Optional[Tuple[float, float]]:
                e = self.edges[eid]
                if eid in goal_cands:
                    cdist, cs, _ = corridor_info(e.coords[0][0], e.coords[0][1])
                    d_end, s_end, _ = corridor_info(end_pt[0], end_pt[1])
                    if d_end < cdist:
                        cdist, cs = d_end, s_end
                    cbrg = end_brg
                    e_brg = e.in_bearing
                elif eid in start_cand_map:
                    cdist, cs, _ = corridor_info(e.coords[-1][0], e.coords[-1][1])
                    d_st, s_st, _ = corridor_info(start_pt[0], start_pt[1])
                    if d_st < cdist:
                        cdist, cs = d_st, s_st
                    cbrg = start_brg
                    e_brg = e.out_bearing
                else:
                    cdist, cs, cbrg = corridor_info(e.mid_lon, e.mid_lat)
                    e_brg = bearing_deg(e.coords[0][0], e.coords[0][1], e.coords[-1][0], e.coords[-1][1])
                if cdist > corridor_radius_m:
                    return None
                hdiff = angle_diff(e_brg, cbrg)
                if hdiff > 95.0:
                    return None

                at_stop = near_any_stop(e.mid_lon, e.mid_lat, 1800.0)
                if tier == 'hsr_strict':
                    if e.rail_type == 'HSR':
                        cls_w = 1.0
                    elif e.rail_type in ('RR', 'R2'):
                        cls_w = 1.02
                    elif e.rail_type == 'YARD' or e.service in ('siding', 'yard', 'crossover', 'spur'):
                        cls_w = 1.04 if (at_stop or e.is_platform) else 4.5
                    elif e.rail_type == 'R':
                        cls_w = 4.5
                    else:
                        cls_w = 6.0
                elif tier == 'mixed_emu':
                    if e.rail_type == 'HSR':
                        cls_w = 1.0
                    elif e.rail_type in ('RR', 'R2'):
                        cls_w = 1.05
                    elif e.rail_type == 'YARD' or e.service in ('siding', 'yard', 'crossover', 'spur'):
                        cls_w = 1.04 if (at_stop or e.is_platform) else 4.0
                    elif e.rail_type == 'R':
                        cls_w = 1.35
                    else:
                        cls_w = 5.0
                else:
                    if e.rail_type == 'R':
                        cls_w = 1.0
                    elif e.rail_type in ('RR', 'R2'):
                        cls_w = 1.02
                    elif e.rail_type == 'YARD' or e.service in ('siding', 'yard', 'crossover', 'spur'):
                        cls_w = 1.04 if (at_stop or e.is_platform) else 3.8
                    elif e.rail_type == 'HSR':
                        cls_w = 5.5
                    else:
                        cls_w = 5.5

                lh_w = 0.94 if e.left_hand == 1 else (1.18 if e.left_hand == -1 else 1.0)
                # Saturated deviation penalty: capped <= 1.45 in the 0-450 m GTFS noise band
                # and <= 1.85 at 900 m so lateral offset can NEVER overpower class penalties (4.5/5.5).
                if cdist <= 450.0:
                    dev_w = 1.0 + 0.45 * ((cdist / 450.0) ** 1.3)
                else:
                    dev_w = 1.45 + 0.40 * min(1.0, (cdist - 450.0) / 450.0)
                hdg_w = 1.0 + (0.0 if hdiff <= 25.0 else ((hdiff - 25.0) / 70.0) ** 1.5 * 0.5)
                return e.length_m * cls_w * lh_w * dev_w * hdg_w, cs

            best_cost: Dict[int, float] = {}
            parent: Dict[int, Optional[int]] = {}
            heap: List[Tuple[float, float, int]] = []
            edge_cache: Dict[int, Optional[Tuple[float, float]]] = {}

            def cached_edge_cost(eid: int) -> Optional[Tuple[float, float]]:
                if eid not in edge_cache:
                    edge_cache[eid] = edge_cost(eid)
                return edge_cache[eid]

            for d, frac, eid in start_cands:
                ec = cached_edge_cost(eid)
                if ec is None:
                    continue
                init_c = d * 1.1 + ec[0] * max(0.05, 1.0 - frac)
                if init_c < best_cost.get(eid, 1e18):
                    best_cost[eid] = init_c
                    parent[eid] = None
                    ee = self.edges[eid]
                    h = 0.92 * dist_m(ee.coords[-1][0], ee.coords[-1][1], end_pt[0], end_pt[1])
                    heapq.heappush(heap, (init_c + h, init_c, eid))

            goal_best = 1e18
            goal_eid = None
            visited = 0
            max_visits = min(150000, max(12000, int(gtfs_len * 0.12)))

            while heap and visited < max_visits:
                f, c, eid = heapq.heappop(heap)
                if c > best_cost.get(eid, 1e18) + 1e-6:
                    continue
                if f > goal_best:
                    break
                visited += 1

                if eid in goal_cands:
                    gd, gfrac = goal_cands[eid]
                    ec = cached_edge_cost(eid)
                    tail_save = (ec[0] * (1.0 - gfrac)) if ec else 0.0
                    tot = c - tail_save + gd * 1.1
                    if tot < goal_best:
                        goal_best = tot
                        goal_eid = eid

                for nxt_id, turn_pen in self.turn_adj[eid]:
                    nec = cached_edge_cost(nxt_id)
                    if nec is None:
                        continue
                    nc = c + turn_pen + nec[0]
                    if nc < best_cost.get(nxt_id, 1e18):
                        best_cost[nxt_id] = nc
                        parent[nxt_id] = eid
                        ne = self.edges[nxt_id]
                        h = 0.92 * dist_m(ne.coords[-1][0], ne.coords[-1][1], end_pt[0], end_pt[1])
                        if nc + h < goal_best:
                            heapq.heappush(heap, (nc + h, nc, nxt_id))

            if goal_eid is None:
                return {'ok': False, 'reason': 'disconnected'}

            seq: List[int] = []
            cur: Optional[int] = goal_eid
            while cur is not None:
                seq.append(cur)
                cur = parent.get(cur)
            seq.reverse()
            return build_path_result(seq, pass_used=1, check_corridor=True)

        def has_wye_loop_recede(path_coords: Sequence[Tuple[float, float]], matched_len: float) -> bool:
            """Detect reverse-departure / overshoot wye-triangle loops near endpoints."""
            check_m = min(3500.0, matched_len * 0.25)
            if check_m < 400.0 or len(path_coords) < 3:
                return False
            s_rad = math.radians(start_brg)
            sx_u, sy_u = math.sin(s_rad), math.cos(s_rad)
            acc_s = 0.0
            for i in range(1, len(path_coords)):
                acc_s += dist_m(path_coords[i - 1][0], path_coords[i - 1][1], path_coords[i][0], path_coords[i][1])
                dx, dy = meters_xy(start_pt[0], start_pt[1], path_coords[i][0], path_coords[i][1])
                if (dx * sx_u + dy * sy_u) < -800.0:
                    return True
                if acc_s >= check_m:
                    break
            e_rad = math.radians(end_brg)
            ex_u, ey_u = math.sin(e_rad), math.cos(e_rad)
            acc_e = 0.0
            for i in range(len(path_coords) - 2, -1, -1):
                acc_e += dist_m(path_coords[i][0], path_coords[i][1], path_coords[i + 1][0], path_coords[i + 1][1])
                dx, dy = meters_xy(end_pt[0], end_pt[1], path_coords[i][0], path_coords[i][1])
                if (dx * ex_u + dy * ey_u) > 800.0:
                    return True
                if acc_e >= check_m:
                    break
            return False

        def run_pass2_pure(
            allowed_types: frozenset,
            throat_type: Optional[str],
            max_ratio: float,
            min_ratio: float,
            max_med_dev: float,
            max_speed_kmh: float,
            relax_bearings: bool = False,
        ) -> dict:
            """Stop-anchored pure-subgraph A* (no corridor radius wall, strict station & physics guards).

            Allows `throat_type` ONLY within a short station approach/departure throat
            (`<= min(5000 m, 15% of leg)`) around `start_pt`/`end_pt` so classic central
            stations (e.g., Jinan, Shenyang) can exit onto adjacent HSR mainlines without
            ever permitting mainline cross-class running.
            """
            throat_rad = min(5000.0, gtfs_len * 0.15) if throat_type else 0.0

            def edge_allowed_in_pass2(e: DirEdge) -> bool:
                if e.rail_type in allowed_types:
                    return True
                if throat_type and e.rail_type == throat_type and throat_rad >= 300.0:
                    return (
                        dist_m(e.mid_lon, e.mid_lat, start_pt[0], start_pt[1]) <= throat_rad
                        or dist_m(e.mid_lon, e.mid_lat, end_pt[0], end_pt[1]) <= throat_rad
                    )
                return False

            raw_starts = [
                (d, frac, eid) for d, frac, eid in endpoint_nearby_edges(start_pt, start_alt_pt, 600.0)
                if edge_allowed_in_pass2(self.edges[eid])
                and (relax_bearings or angle_diff(self.edges[eid].out_bearing, start_brg) <= 95.0)
            ]
            raw_goals = [
                (d, frac, eid) for d, frac, eid in endpoint_nearby_edges(end_pt, end_alt_pt, 600.0)
                if edge_allowed_in_pass2(self.edges[eid])
                and (relax_bearings or angle_diff(self.edges[eid].in_bearing, end_brg) <= 95.0)
            ]
            if not raw_starts or not raw_goals:
                return {'ok': False, 'reason': 'no_pure_endpoints'}

            raw_starts.sort(key=lambda item: (
                tier_rank(item[2]),
                0 if angle_diff(self.edges[item[2]].out_bearing, start_brg) <= 95.0 else 1,
                item[0],
            ))
            raw_goals.sort(key=lambda item: (
                tier_rank(item[2]),
                0 if angle_diff(self.edges[item[2]].in_bearing, end_brg) <= 95.0 else 1,
                item[0],
            ))
            start_cands = raw_starts[:96]
            goal_cands = {eid: (d, frac) for d, frac, eid in raw_goals[:120]}

            eff_max_ratio = min(max_ratio, 1.15) if relax_bearings else max_ratio
            cost_cap = gtfs_len * eff_max_ratio * 1.35 + 6000.0
            best_cost: Dict[int, float] = {}
            parent: Dict[int, Optional[int]] = {}
            heap: List[Tuple[float, float, int]] = []
            edge_w_cache: Dict[int, float] = {}

            def pure_edge_cost(eid: int) -> float:
                cached = edge_w_cache.get(eid)
                if cached is not None:
                    return cached
                e = self.edges[eid]
                at_stop = near_any_stop(e.mid_lon, e.mid_lat, 1800.0)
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
                    # Throat lead-in/out edge (within <= 5 km of endpoint)
                    cls_w = 2.8
                lh_w = 0.94 if e.left_hand == 1 else (1.18 if e.left_hand == -1 else 1.0)
                # Gentle corridor guidance (capped <= 1.22) without cutting off valid parallel lines
                cdist = corridor_info(e.mid_lon, e.mid_lat)[0]
                dev_w = 1.0 + 0.22 * min(1.0, cdist / 1500.0)
                w = e.length_m * cls_w * lh_w * dev_w
                edge_w_cache[eid] = w
                return w

            for d, frac, eid in start_cands:
                w = pure_edge_cost(eid)
                ee = self.edges[eid]
                rev_pen = 600.0 if (relax_bearings and angle_diff(ee.out_bearing, start_brg) > 95.0) else 0.0
                init_c = d * 1.0 + rev_pen + w * max(0.05, 1.0 - frac)
                if init_c < best_cost.get(eid, 1e18):
                    best_cost[eid] = init_c
                    parent[eid] = None
                    h = 0.92 * dist_m(ee.coords[-1][0], ee.coords[-1][1], end_pt[0], end_pt[1])
                    heapq.heappush(heap, (init_c + h, init_c, eid))

            goal_best = 1e18
            goal_eid = None
            visited = 0
            max_visits = min(100000, max(12000, int(gtfs_len * 0.10)))

            while heap and visited < max_visits:
                f, c, eid = heapq.heappop(heap)
                if c > best_cost.get(eid, 1e18) + 1e-6:
                    continue
                if f > goal_best or f > cost_cap:
                    break
                visited += 1

                if eid in goal_cands:
                    gd, gfrac = goal_cands[eid]
                    tail_save = pure_edge_cost(eid) * (1.0 - gfrac)
                    g_rev_pen = 600.0 if (relax_bearings and angle_diff(self.edges[eid].in_bearing, end_brg) > 95.0) else 0.0
                    tot = c - tail_save + gd * 1.0 + g_rev_pen
                    if tot < goal_best:
                        goal_best = tot
                        goal_eid = eid

                for nxt_id, turn_pen in self.turn_adj[eid]:
                    ne = self.edges[nxt_id]
                    if not edge_allowed_in_pass2(ne):
                        continue
                    nc = c + turn_pen + pure_edge_cost(nxt_id)
                    if nc > cost_cap:
                        continue
                    if nc < best_cost.get(nxt_id, 1e18):
                        best_cost[nxt_id] = nc
                        parent[nxt_id] = eid
                        h = 0.92 * dist_m(ne.coords[-1][0], ne.coords[-1][1], end_pt[0], end_pt[1])
                        if nc + h < goal_best and nc + h <= cost_cap:
                            heapq.heappush(heap, (nc + h, nc, nxt_id))

            if goal_eid is None:
                return {'ok': False, 'reason': 'disconnected_pure'}

            seq: List[int] = []
            cur: Optional[int] = goal_eid
            while cur is not None:
                seq.append(cur)
                cur = parent.get(cur)
            seq.reverse()
            res = build_path_result(seq, pass_used=2, check_corridor=False)
            if not res['ok']:
                return res
            ratio = res['matchedLen'] / max(1.0, gtfs_len)
            if not (min_ratio <= ratio <= eff_max_ratio):
                return {'ok': False, 'reason': 'pass2_len_guard'}
            if res['medDev'] > max_med_dev:
                return {'ok': False, 'reason': 'pass2_corridor_guard'}
            if duration_s > 60.0 and (res['matchedLen'] * 3.6 / duration_s) > max_speed_kmh:
                return {'ok': False, 'reason': 'pass2_speed_guard'}
            if relax_bearings and has_wye_loop_recede(res['coords'], res['matchedLen']):
                return {'ok': False, 'reason': 'pass2_wye_loop_guard'}
            if relax_bearings:
                res['relaxedBearings'] = True
            return res

        def run_pass2_with_relax(*args, **kwargs) -> dict:
            res_strict = run_pass2_pure(*args, relax_bearings=False, **kwargs)
            if res_strict['ok'] or res_strict.get('reason') not in ('disconnected_pure', 'no_pure_endpoints'):
                return res_strict
            return run_pass2_pure(*args, relax_bearings=True, **kwargs)

        res1 = run_pass1()

        # Pass 2A: Stop-anchored pure-HSR retry for hsr_strict when Pass 1 fell onto R or failed
        if tier == 'hsr_strict' and gtfs_len >= 2000.0:
            need_p2_hsr = False
            if res1['ok']:
                conv_share = res1['convM'] / max(1.0, res1['matchedLen'])
                if res1['convM'] >= 3000.0 or conv_share >= 0.15:
                    need_p2_hsr = True
            elif res1.get('reason') in ('disconnected', 'no_endpoints', 'corridor_deviation', 'len_circuit_breaker'):
                need_p2_hsr = True
            if need_p2_hsr:
                hsr_max_ratio = 1.15 if source_kind == 'display' else 1.08
                res2 = run_pass2_with_relax(
                    frozenset(('HSR', 'YARD', 'RR', 'R2')),
                    throat_type='R',
                    max_ratio=hsr_max_ratio,
                    min_ratio=0.80,
                    max_med_dev=8000.0,
                    max_speed_kmh=380.0,
                )
                if res2['ok'] and (res2['hsrM'] + res2['matchedLen'] - res2['convM']) >= 0.70 * res2['matchedLen']:
                    if not res1['ok'] or (res2['convM'] < res1['convM'] - 500.0 and res2['hsrM'] >= 0.55 * res2['matchedLen']):
                        return res2

        # Pass 2B: Stop-anchored pure-Conv retry for conv with anti-reverse-over-correction guardrails
        elif tier == 'conv' and gtfs_len >= 2000.0:
            need_p2_conv = False
            protected_mixed = False
            tight_gtfs_hsr = False
            if res1['ok']:
                hsr_share = res1['hsrM'] / max(1.0, res1['matchedLen'])
                if res1['hsrM'] >= 3000.0 or hsr_share >= 0.15:
                    # Guardrail 1: Respect genuine mixed-traffic corridors (Qinshen / Hainan Ring)
                    if res1['mixedHsrM'] >= 0.55 * res1['hsrM'] and res1['medDev'] <= 200.0:
                        protected_mixed = True
                    else:
                        need_p2_conv = True
                        if source_kind == 'gtfs' and res1['medDev'] <= 80.0 and res1['p90Dev'] <= 160.0:
                            tight_gtfs_hsr = True
            elif res1.get('reason') in ('disconnected', 'no_endpoints', 'corridor_deviation', 'len_circuit_breaker'):
                # Trigger pure-conv retry on failure if an HSR corridor sits nearby OR Pass 1 failed on inferred/display leg
                mid_pt = clean_ref[len(clean_ref) // 2]
                if source_kind in ('display', 'inferred') or self.has_rail_type_near(mid_pt[0], mid_pt[1], ('HSR',), 1200.0):
                    need_p2_conv = True
            if need_p2_conv and not protected_mixed:
                # Guardrail 2: For tight original-GTFS tracks (e.g. Lanxin Urumqi-Hami or Qinshen),
                # only accept a parallel conventional track within 2.5 km (never yank 15-45 km away).
                # For inferred/display guesses, allow up to 12 km to recover parallel conventional lines.
                med_cap = 2500.0 if tight_gtfs_hsr else 12000.0
                res2 = run_pass2_with_relax(
                    frozenset(('R', 'YARD', 'RR', 'R2')),
                    throat_type='HSR',
                    max_ratio=1.28,
                    min_ratio=0.85,
                    max_med_dev=med_cap,
                    max_speed_kmh=155.0,
                )
                if res2['ok'] and (res2['matchedLen'] - res2['hsrM']) >= 0.70 * res2['matchedLen']:
                    if not res1['ok'] or (res2['hsrM'] < res1['hsrM'] - 500.0 and res2['convM'] >= 0.55 * res2['matchedLen']):
                        return res2

        # Pass 2C: Guarded stop-anchored rescue for mixed_emu inferred/display legs (e.g.
        # pruned junction chord jumps or corridor bends > 900 m) without splitting hairpins.
        elif tier == 'mixed_emu' and source_kind in ('display', 'inferred') and gtfs_len >= 2000.0:
            if not res1['ok'] and res1.get('reason') in ('disconnected', 'no_endpoints', 'corridor_deviation', 'len_circuit_breaker'):
                res2 = run_pass2_with_relax(
                    frozenset(('HSR', 'R', 'YARD', 'RR', 'R2')),
                    throat_type=None,
                    max_ratio=1.20,
                    min_ratio=0.80,
                    max_med_dev=6000.0,
                    max_speed_kmh=250.0,
                )
                if res2['ok']:
                    return res2

        if res1['ok']:
            return res1

        # Rescue split ONLY for ultra-long (>180 km) non-stop legs that hit a localized rural OSM gap:
        # pick an unambiguous single-corridor midpoint where opposing rail class is > 1.5 km away.
        if allow_rescue_split and gtfs_len > 180000.0 and len(gtfs_coords) >= 6:
            cum = polyline_cum_m(gtfs_coords)
            opp_types = ('R',) if tier == 'hsr_strict' else (('HSR',) if tier == 'conv' else ())
            own_types = ('HSR', 'RR', 'R2') if tier == 'hsr_strict' else (('R', 'RR', 'R2') if tier == 'conv' else ('HSR', 'R', 'RR', 'R2'))
            best_mid = -1
            best_score = 1e18
            for i in range(2, len(gtfs_coords) - 2):
                frac = cum[i] / gtfs_len
                if not (0.28 <= frac <= 0.72):
                    continue
                px, py = gtfs_coords[i]
                if not self.has_rail_type_near(px, py, own_types, 250.0):
                    continue
                if opp_types and self.has_rail_type_near(px, py, opp_types, 1500.0):
                    continue
                score = abs(frac - 0.5)
                if score < best_score:
                    best_score = score
                    best_mid = i
            if best_mid > 0:
                left_r = self.match_corridor(
                    gtfs_coords[:best_mid + 1], train_class=tier, stop_coords=stop_coords,
                    corridor_radius_m=corridor_radius_m, source_kind=source_kind,
                    duration_s=duration_s * (cum[best_mid] / gtfs_len) if duration_s > 0 else 0.0,
                    allow_rescue_split=False,
                )
                right_r = self.match_corridor(
                    gtfs_coords[best_mid:], train_class=tier, stop_coords=stop_coords,
                    corridor_radius_m=corridor_radius_m, source_kind=source_kind,
                    duration_s=duration_s * (1.0 - cum[best_mid] / gtfs_len) if duration_s > 0 else 0.0,
                    allow_rescue_split=False,
                )
                if left_r['ok'] and right_r['ok']:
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
                    }

        return res1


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
    url = manifest.get('url', '')
    if not url:
        raise FileNotFoundError(f'Missing OSM rail archive {filename} in {cache_dir}')
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_dir / filename
    tmp = cache_dir / (filename + '.tmp')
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


_WORKER_GRAPH: Optional[OsmRailGraph] = None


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


def _write_disabled_db(target: Path, signature: str, cache_key: str):
    tmp = target.with_suffix('.building')
    tmp.unlink(missing_ok=True)
    with closing(sqlite3.connect(tmp)) as out:
        out.executescript("""
            CREATE TABLE meta(signature TEXT, cache_key TEXT, enabled INTEGER);
            CREATE TABLE summary(json TEXT);
            CREATE TABLE shape_routes(shape TEXT PRIMARY KEY, track BLOB, spans BLOB, inferred_legs BLOB, directed INTEGER, osm_routed INTEGER);
            CREATE TABLE display_routes(trip TEXT, seq INTEGER, track BLOB, spans BLOB, directed INTEGER, osm_routed INTEGER, PRIMARY KEY(trip, seq));
            CREATE TABLE trip_metrics(trip TEXT PRIMARY KEY, distance_km REAL, peak_kmh REAL, peak_seq INTEGER);
        """)
        out.execute('INSERT INTO meta VALUES(?,?,0)', (signature, cache_key))
        out.execute('INSERT INTO summary VALUES(?)', (json.dumps({'enabled': False}),))
        out.commit()
    tmp.replace(target)


_METRICS_NODE_SCRIPT = r"""
const fs = require('node:fs');
const readline = require('node:readline');
const vm = require('node:vm');
const env = {
  timetableSeconds: value => value ? value.split(':').reduce((n, x) => n * 60 + Number(x), 0) : null,
  hasPosition: stop => Number.isFinite(stop.lon) && Number.isFinite(stop.lat) && (!stop.coordinateQuality || stop.coordinateQuality === 'reference'),
  fromMapCoordinates: (x,y) => {
    const a=1.016121734,b=-0.000001181,c=0.000002243,d=1.012303160;
    const dx=x+5.130512189, dy=y-1.104685380, det=a*d-b*c;
    const lon=(d*dx-b*dy)/det, lat=(a*dy-c*dx)/det;
    if (lon < 72.004 || lon > 137.8347 || lat < 0.8293 || lat > 55.8271) return [lon, lat];
    const axis=6378245.0, ee=0.00669342162296594323, px=lon-105.0, py=lat-35.0;
    let dlat=-100.0+2.0*px+3.0*py+0.2*py*py+0.1*px*py+0.2*Math.sqrt(Math.abs(px));
    dlat+=(20.0*Math.sin(6.0*px*Math.PI)+20.0*Math.sin(2.0*px*Math.PI))*2.0/3.0;
    dlat+=(20.0*Math.sin(py*Math.PI)+40.0*Math.sin(py/3.0*Math.PI))*2.0/3.0;
    dlat+=(160.0*Math.sin(py/12.0*Math.PI)+320.0*Math.sin(py*Math.PI/30.0))*2.0/3.0;
    let dlon=300.0+px+2.0*py+0.1*px*px+0.1*px*py+0.1*Math.sqrt(Math.abs(px));
    dlon+=(20.0*Math.sin(6.0*px*Math.PI)+20.0*Math.sin(2.0*px*Math.PI))*2.0/3.0;
    dlon+=(20.0*Math.sin(px*Math.PI)+40.0*Math.sin(px/3.0*Math.PI))*2.0/3.0;
    dlon+=(150.0*Math.sin(px/12.0*Math.PI)+300.0*Math.sin(px*Math.PI/30.0))*2.0/3.0;
    const rad=lat*Math.PI/180.0, magic=1.0-ee*Math.sin(rad)**2, sqrtm=Math.sqrt(magic);
    dlat=(dlat*180.0)/((axis*(1.0-ee))/(magic*sqrtm)*Math.PI);
    dlon=(dlon*180.0)/(axis/sqrtm*Math.cos(rad)*Math.PI);
    return [lon+dlon, lat+dlat];
  }
};
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), env);
(async () => {
  for await (const row of readline.createInterface({input: process.stdin})) {
    const trip = JSON.parse(row);
    trip.matchedPath = env.matchTrainPath(trip);
    const model = env.makeTrainMotion(trip);
    if (!model || model.reason) {
      process.stdout.write(JSON.stringify([trip.id, []]) + '\n');
      continue;
    }
    const legMetrics = [];
    for (const [i, s] of trip.matchedPath.stops.entries()) {
      const next = trip.matchedPath.stops[i + 1];
      if (!next || next.arrival <= s.departure) continue;
      const mid = model.state((s.departure + next.arrival) / 2);
      if (!mid?.leg) continue;
      legMetrics.push([i, mid.leg.distance, mid.leg.peakKmh]);
    }
    process.stdout.write(JSON.stringify([trip.id, legMetrics]) + '\n');
  }
})();
"""


def _compute_metrics_batch(args):
    motion_js, payload_lines = args
    proc = subprocess.run(
        ['node', '-e', _METRICS_NODE_SCRIPT, str(motion_js)],
        input='\n'.join(payload_lines) + '\n',
        capture_output=True,
        text=True,
        check=True,
    )
    out = []
    for line in proc.stdout.splitlines():
        if line:
            out.append(json.loads(line))
    return out


def _build_osm_trip_metrics(trains_db: Path, region_db: Path, shape_outputs: dict, workers: int) -> List[Tuple[str, float, float, int]]:
    """Recompute catalog trip_metrics against OSM-routed geometries for exact browser parity."""
    motion_js = ROOT / 'train-motion.js'
    if not motion_js.is_file():
        return []
    from departure_paths import trip_first_days
    from line_live import indexed_profile
    from server import load_trip_stops, motion_lines
    from train_relations import timetable

    runs, _, _ = timetable()
    display_metrics: Dict[Tuple[str, int], Tuple[float, float]] = {}
    with closing(sqlite3.connect(region_db)) as rgdb:
        for trip, seq, start, end, blob in rgdb.execute('SELECT trip,seq,start,end,path FROM display_legs'):
            metres = unpack_blob(blob)[-1][0]
            duration = end - start
            ramp = min(60, duration / 4)
            display_metrics[(trip, seq)] = (metres, 3.6 * metres / (duration - ramp))

    payloads: List[str] = []
    with closing(sqlite3.connect(trains_db)) as tdb:
        tdb.row_factory = sqlite3.Row
        first_days = trip_first_days(tdb)
        for trip, (number, _, shape, _) in runs.items():
            if not shape or shape not in shape_outputs:
                continue
            coords, spans, legs = shape_outputs[shape]
            stops, _ = load_trip_stops(tdb, trip, number)
            if len(coords) < 2 or len(stops) < 2:
                continue
            _, _, anchors = indexed_profile(trip)
            rec = {
                'id': trip,
                'number': number,
                'firstDay': first_days.get(trip, ''),
                'geometry': coords,
                'trackSpans': spans,
                'inferredLegs': legs,
                'stops': stops,
                'motionLines': motion_lines(tdb, trip),
            }
            if len(anchors) == len(stops) and any(a is not None for a in anchors):
                rec['stopDistances'] = anchors
            payloads.append(json.dumps(rec, separators=(',', ':')))

    leg_metrics: Dict[Tuple[str, int], Tuple[float, float]] = {}
    if payloads:
        node_workers = max(1, min(8, workers))
        chunk_size = max(1, (len(payloads) + node_workers * 4 - 1) // (node_workers * 4))
        batches = [(motion_js, payloads[i:i + chunk_size]) for i in range(0, len(payloads), chunk_size)]
        if node_workers > 1 and len(batches) > 1:
            with ProcessPoolExecutor(max_workers=node_workers) as ex:
                for batch_res in ex.map(_compute_metrics_batch, batches):
                    for tid, legs in batch_res:
                        for seq, dist, peak in legs:
                            leg_metrics[(tid, seq)] = (dist, peak)
        else:
            for batch in batches:
                for tid, legs in _compute_metrics_batch(batch):
                    for seq, dist, peak in legs:
                        leg_metrics[(tid, seq)] = (dist, peak)

    leg_metrics.update(display_metrics)
    rows: List[Tuple[str, float, float, int]] = []
    for trip, (_, _, _, stops) in runs.items():
        legs = [leg_metrics.get((trip, seq)) for seq in range(len(stops) - 1)]
        if legs and all(legs):
            fastest = max(range(len(legs)), key=lambda seq: legs[seq][1])
            rows.append((trip, sum(distance for distance, _ in legs) / 1000.0, legs[fastest][1], fastest))
    return rows


def compute_cache_key(manifest_path: Path, relations_db: Path, region_db: Path) -> Tuple[str, str]:
    with closing(sqlite3.connect(relations_db)) as db:
        rel_sig = db.execute('SELECT signature FROM meta').fetchone()[0]
    with closing(sqlite3.connect(region_db)) as db:
        reg_sig = db.execute('SELECT signature FROM meta').fetchone()[0]
    h = hashlib.sha256()
    h.update(ALGO_VERSION.encode())
    h.update(Path(__file__).read_bytes())
    if manifest_path.is_file():
        h.update(manifest_path.read_bytes())
    h.update(rel_sig.encode())
    h.update(reg_sig.encode())
    return rel_sig, h.hexdigest()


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

    # 1. Check content-addressed cache
    cached_gz = route_cache_dir / f'osm-routes-{cache_key[:16]}.sqlite.gz'
    if cached_gz.is_file():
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
                return
        except Exception:
            tmp.unlink(missing_ok=True)

    # 2. Load all shapes, inferred routes, display legs, stop coordinates, durations & 3-tier classes
    from departure_paths import conventional_trips, high_speed_trips, trip_first_days
    from train_relations import seconds as timetable_seconds

    shape_stop_set: Dict[str, Dict[Tuple[int, int], Tuple[float, float]]] = collections.defaultdict(dict)
    shape_class_votes: Dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    trip_stop_coords: Dict[str, List[Tuple[float, float]]] = {}
    trip_leg_durations: Dict[str, List[float]] = {}
    trip_class_map: Dict[str, str] = {}
    tier_trip_counts: collections.Counter = collections.Counter()

    with closing(sqlite3.connect(trains_db)) as tdb:
        first_days = trip_first_days(tdb)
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
            durs = []
            for (_, dep), (arr, _) in zip(calls, calls[1:]):
                durs.append(float(arr - dep) if (dep is not None and arr is not None and arr > dep) else 0.0)
            trip_leg_durations[trip] = durs
        gtfs_shapes: Dict[str, List[Tuple[float, float]]] = {}
        for sid, blob in tdb.execute('SELECT id, path FROM shapes'):
            pts = [(float(p[0]), float(p[1])) for p in json.loads(gzip.decompress(blob))]
            if len(pts) >= 2:
                gtfs_shapes[sid] = pts
        for trip, num, shape in tdb.execute('SELECT id, number, shape FROM trips'):
            tier = classify_train_tier(trip, num, high_speed_set, ordinary_set, first_days.get(trip, ''))
            trip_class_map[trip] = tier
            tier_trip_counts[tier] += 1
            sc = trip_stops_raw.get(trip, [])
            trip_stop_coords[trip] = sc
            if shape:
                shape_class_votes[shape][tier] += 1
                smap = shape_stop_set[shape]
                for sx, sy in sc:
                    smap[(int(round(sx * 1e4)), int(round(sy * 1e4)))] = (sx, sy)

    shape_stop_coords: Dict[str, List[Tuple[float, float]]] = {
        sid: list(smap.values()) for sid, smap in shape_stop_set.items()
    }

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

    # 3. Extract Stop-to-Stop spans & deduplicated legs across GTFS shapes, inferred routes, and display legs
    unique_chunks: Dict[Tuple, Tuple[List[Tuple[float, float]], str, List[Tuple[float, float]], str, float]] = {}
    reversal_splits = 0

    def plan_polyline(
        coords: List[Tuple[float, float]],
        ds: List[float],
        train_class: str,
        stop_coords: List[Tuple[float, float]],
        inferred_legs: Optional[List[Optional[List[int]]]] = None,
        source_kind: str = 'gtfs',
        stop_cuts: Optional[List[int]] = None,
        leg_durations: Optional[Sequence[float]] = None,
    ):
        nonlocal reversal_splits
        # Build Stop-to-Stop raw spans: (start_idx, end_idx, leg_index_or_None, duration_s)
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

        # Only guard truly corrupt > 150 km single-edge teleports (NEVER chop 8-55 km straight HSR!)
        # and split at genuine station reversals (> 135 deg).
        planned_spans = []
        for s_a, s_b, leg_idx, dur_s in raw_spans:
            sub_cuts = [s_a]
            for i in range(s_a + 1, s_b + 1):
                if dist_m(coords[i - 1][0], coords[i - 1][1], coords[i][0], coords[i][1]) > 150000.0:
                    if i - 1 > sub_cuts[-1]:
                        sub_cuts.append(i - 1)
                    sub_cuts.append(i)
            if s_b > sub_cuts[-1]:
                sub_cuts.append(s_b)

            pieces: List[Tuple[int, int]] = []
            for p_a, p_b in zip(sub_cuts, sub_cuts[1:]):
                if p_b == p_a + 1 and dist_m(coords[p_a][0], coords[p_a][1], coords[p_b][0], coords[p_b][1]) > 150000.0:
                    continue
                if p_b > p_a:
                    pieces.append((p_a, p_b))

            for p_a, p_b in pieces:
                sub_coords = coords[p_a:p_b + 1]
                # A display/inferred span is strictly ONE non-stop leg between two consecutive
                # scheduled stops: never split it on an unscheduled mid-leg U-turn spike!
                # For GTFS shapes, only split at reversals anchored near a scheduled stop.
                if source_kind == 'gtfs':
                    raw_revs = detect_reversals(sub_coords)
                    revs = [
                        r for r in raw_revs
                        if any(
                            abs(sub_coords[r][0] - sx) < 0.03 and abs(sub_coords[r][1] - sy) < 0.025
                            and dist_m(sub_coords[r][0], sub_coords[r][1], sx, sy) <= 2500.0
                            for sx, sy in stop_coords
                        )
                    ]
                else:
                    revs = []
                if revs:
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
        return planned_spans

    def pick_shape_tier(votes: Optional[collections.Counter]) -> str:
        if not votes:
            return 'conv'
        # Deterministic majority vote across 3 tiers
        return max(votes.items(), key=lambda item: (item[1], item[0] == 'hsr_strict', item[0] == 'mixed_emu'))[0]

    shape_plans = {}
    for sid, coords in gtfs_shapes.items():
        ds = polyline_cum_m(coords)
        cls = pick_shape_tier(shape_class_votes.get(sid))
        sc = shape_stop_coords.get(sid, [])
        # Inject projected stop vertices (0.00 m geometry change) so every GTFS shape routes stop-to-stop
        work_coords, work_ds, stop_cuts = inject_stops_into_polyline(coords, ds, sc)
        shape_plans[sid] = (
            work_coords,
            work_ds,
            sc,
            None,
            cls,
            plan_polyline(work_coords, work_ds, cls, sc, None, source_kind='gtfs', stop_cuts=stop_cuts),
        )

    for sid, (coords, legs) in inferred_shapes.items():
        trip = sid.removeprefix('inferred:')
        ds = polyline_cum_m(coords)
        cls = trip_class_map.get(trip, 'conv')
        sc = trip_stop_coords.get(trip, [])
        durs = trip_leg_durations.get(trip)
        shape_plans[sid] = (
            coords,
            ds,
            sc,
            legs,
            cls,
            plan_polyline(coords, ds, cls, sc, legs, source_kind='inferred', leg_durations=durs),
        )

    display_plans = []
    for trip, seq, dur_s, ds, coords in display_items:
        cls = trip_class_map.get(trip, 'conv')
        sc = trip_stop_coords.get(trip, [])
        display_plans.append((
            trip,
            seq,
            coords,
            ds,
            sc,
            cls,
            plan_polyline(coords, ds, cls, sc, None, source_kind='display', leg_durations=(dur_s,)),
        ))

    # 4. Build nationwide OsmRailGraph & solve all unique Stop-to-Stop legs in parallel
    resolved_archive = archive_path or resolve_osm_archive(manifest_path, cache_dir, data_dir)
    graph = OsmRailGraph(resolved_archive)

    t_match = time.monotonic()
    tasks = [(k, v[0], v[1], v[2], v[3], v[4]) for k, v in unique_chunks.items()]
    workers = jobs or min(12, os.cpu_count() or 4)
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
    match_seconds = round(time.monotonic() - t_match, 2)

    # 5. Assemble stop-anchored reparameterized trajectories with TRUE denominator accounting
    t_write = time.monotonic()
    chunk_ok = 0
    chunk_fail_reasons: collections.Counter = collections.Counter()
    pass2_hsr_fixes = 0
    pass2_conv_fixes = 0
    relaxed_bearing_fixes = 0
    rescue_split_fixes = 0
    total_km = 0.0
    osm_km = 0.0
    directed_km = 0.0
    single_track_osm_km = 0.0
    fallback_km = 0.0
    hsr_on_conv_near_hsr_km = 0.0
    conv_on_hsr_near_conv_km = 0.0
    orig_verts_total = 0
    new_verts_total = 0

    def assemble(coords, ds, stop_coords, inferred_legs, planned_spans, tier):
        nonlocal chunk_ok, pass2_hsr_fixes, pass2_conv_fixes, relaxed_bearing_fixes, rescue_split_fixes
        nonlocal total_km, osm_km, directed_km, single_track_osm_km, fallback_km
        nonlocal hsr_on_conv_near_hsr_km, conv_on_hsr_near_conv_km, orig_verts_total, new_verts_total
        orig_verts_total += len(coords)
        out_ds: List[float] = []
        out_coords: List[Tuple[float, float]] = []
        out_spans: List[List] = []
        new_legs = [None] * len(inferred_legs) if inferred_legs is not None else None
        leg_bounds: Dict[int, List[int]] = {}

        cursor = 0
        shape_osm_m = 0.0
        shape_dir_m = 0.0
        shape_tot_m = 0.0

        def append_segment(seg_ds, seg_coords, seg_spans, leg_idx):
            nonlocal out_ds, out_coords, out_spans
            if not seg_coords:
                return
            if not out_coords:
                base_idx = 0
                out_ds.extend(seg_ds)
                out_coords.extend(seg_coords)
            else:
                same_pos = (
                    abs(seg_ds[0] - out_ds[-1]) < 0.05
                    and dist_m(out_coords[-1][0], out_coords[-1][1], seg_coords[0][0], seg_coords[0][1]) <= 25.0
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
                start_v = base_idx
                end_v = len(out_coords) - 1
                if leg_idx not in leg_bounds:
                    leg_bounds[leg_idx] = [start_v, end_v]
                else:
                    leg_bounds[leg_idx][1] = end_v

        for g_a, g_b, leg_idx, chunk_refs in planned_spans:
            # Always include un-routed gaps in TRUE total_km / fallback_km denominator
            if inferred_legs is None and g_a > cursor:
                gap_coords = [(round(x, 6), round(y, 6)) for x, y in coords[cursor:g_a + 1]]
                gap_ds = ds[cursor:g_a + 1]
                gap_m = max(0.0, gap_ds[-1] - gap_ds[0])
                shape_tot_m += gap_m
                total_km += gap_m / 1000.0
                fallback_km += gap_m / 1000.0
                append_segment(gap_ds, gap_coords, [(0, len(gap_coords) - 1, gap_ds[0], gap_ds[-1], 0)], None)
            for ca, cb, ckey in chunk_refs:
                c_orig_coords = coords[ca:cb + 1]
                c_orig_ds = ds[ca:cb + 1]
                c_len_m = max(0.0, c_orig_ds[-1] - c_orig_ds[0])
                shape_tot_m += c_len_m
                total_km += c_len_m / 1000.0
                res = chunk_results[ckey]
                if res['ok']:
                    chunk_ok += 1
                    if res.get('passUsed') == 2:
                        if tier == 'hsr_strict':
                            pass2_hsr_fixes += 1
                        elif tier == 'conv':
                            pass2_conv_fixes += 1
                    if res.get('relaxedBearings'):
                        relaxed_bearing_fixes += 1
                    if res.get('rescueSplit'):
                        rescue_split_fixes += 1
                    flg = res['flags']
                    shape_osm_m += c_len_m
                    osm_km += c_len_m / 1000.0
                    if flg & FLAG_DIRECTED:
                        shape_dir_m += c_len_m
                        directed_km += c_len_m / 1000.0
                    else:
                        single_track_osm_km += c_len_m / 1000.0
                    if tier == 'hsr_strict':
                        hsr_on_conv_near_hsr_km += res.get('rNearHsrM', 0.0) / 1000.0
                    elif tier == 'conv':
                        conv_on_hsr_near_conv_km += res.get('hsrNearRM', 0.0) / 1000.0
                    seg_ds, seg_coords, seg_spans = reparameterize_chunk_with_stops(
                        res['coords'], c_orig_ds, c_orig_coords, stop_coords, flg
                    )
                else:
                    chunk_fail_reasons[res['reason']] += 1
                    fallback_km += c_len_m / 1000.0
                    seg_coords = [(round(x, 6), round(y, 6)) for x, y in c_orig_coords]
                    seg_ds = list(c_orig_ds)
                    seg_spans = [(0, len(seg_coords) - 1, seg_ds[0], seg_ds[-1], 0)]
                append_segment(seg_ds, seg_coords, seg_spans, leg_idx)
            cursor = g_b

        if inferred_legs is None and cursor < len(coords) - 1:
            tail_coords = [(round(x, 6), round(y, 6)) for x, y in coords[cursor:]]
            tail_ds = ds[cursor:]
            tail_m = max(0.0, tail_ds[-1] - tail_ds[0])
            shape_tot_m += tail_m
            total_km += tail_m / 1000.0
            fallback_km += tail_m / 1000.0
            append_segment(tail_ds, tail_coords, [(0, len(tail_coords) - 1, tail_ds[0], tail_ds[-1], 0)], None)

        if not out_coords:
            out_coords = [(round(x, 6), round(y, 6)) for x, y in coords]
            out_ds = list(ds)
            out_spans = [[0, len(out_coords) - 1, round(ds[0], 2), round(ds[-1], 2), 0]]
            rem_m = max(0.0, ds[-1] - ds[0]) - shape_tot_m
            if rem_m > 0:
                shape_tot_m += rem_m
                total_km += rem_m / 1000.0
                fallback_km += rem_m / 1000.0

        for i in range(1, len(out_ds)):
            if out_ds[i] < out_ds[i - 1]:
                out_ds[i] = out_ds[i - 1]
        out_ds_r = [round(d, 2) for d in out_ds]

        if new_legs is not None:
            for li, bounds in leg_bounds.items():
                new_legs[li] = bounds

        new_verts_total += len(out_coords)
        directed_flag = 1 if (shape_tot_m > 0 and shape_dir_m / shape_tot_m >= 0.45) else 0
        osm_flag = 1 if (shape_tot_m > 0 and shape_osm_m / shape_tot_m >= 0.45) else 0
        return out_ds_r, out_coords, out_spans, new_legs, directed_flag, osm_flag

    tmp = output_path.with_suffix('.building')
    tmp.unlink(missing_ok=True)
    with closing(sqlite3.connect(tmp)) as out:
        out.executescript("""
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
        """)
        shape_osm_count = 0
        shape_dir_count = 0
        shape_outputs = {}
        for sid, (coords, ds, sc, legs, tier, planned) in shape_plans.items():
            ods, ocoords, ospans, olegs, dflag, oflag = assemble(coords, ds, sc, legs, planned, tier)
            shape_osm_count += oflag
            shape_dir_count += dflag
            shape_outputs[sid] = (ocoords, ospans, olegs)
            out.execute(
                'INSERT INTO shape_routes VALUES(?,?,?,?,?,?)',
                (
                    sid,
                    pack_track_arrays(ods, ocoords),
                    pack_json_raw(ospans),
                    pack_json_raw(olegs) if olegs is not None else None,
                    dflag,
                    oflag,
                ),
            )
        disp_osm_count = 0
        for trip, seq, coords, ds, sc, tier, planned in display_plans:
            ods, ocoords, ospans, _, dflag, oflag = assemble(coords, ds, sc, None, planned, tier)
            disp_osm_count += oflag
            out.execute(
                'INSERT INTO display_routes VALUES(?,?,?,?,?,?)',
                (trip, seq, pack_track_arrays(ods, ocoords), pack_json_raw(ospans), dflag, oflag),
            )

        t_metrics = time.monotonic()
        metric_rows = _build_osm_trip_metrics(trains_db, region_db, shape_outputs, workers)
        out.executemany('INSERT INTO trip_metrics VALUES(?,?,?,?)', metric_rows)
        metrics_seconds = round(time.monotonic() - t_metrics, 2)

        total_chunks = chunk_ok + sum(chunk_fail_reasons.values())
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
            'chunksMatched': chunk_ok,
            'chunkSuccessPct': round(100.0 * chunk_ok / max(1, total_chunks), 2),
            'pass2HsrFixes': pass2_hsr_fixes,
            'pass2ConvFixes': pass2_conv_fixes,
            'relaxedBearingFixes': relaxed_bearing_fixes,
            'rescueSplitFixes': rescue_split_fixes,
            'fallbackReasons': dict(chunk_fail_reasons.most_common()),
            'reversalSplits': reversal_splits,
            'totalKm': round(total_km, 1),
            'osmRoutedKm': round(osm_km, 1),
            'osmRoutedKmPct': round(100.0 * osm_km / max(1e-6, total_km), 2),
            'directedKm': round(directed_km, 1),
            'directedKmPct': round(100.0 * directed_km / max(1e-6, total_km), 2),
            'singleTrackOsmKm': round(single_track_osm_km, 1),
            'singleTrackOsmKmPct': round(100.0 * single_track_osm_km / max(1e-6, total_km), 2),
            'fallbackKm': round(fallback_km, 1),
            'hsrStrictOnConvNearHsrKm': round(hsr_on_conv_near_hsr_km, 1),
            'convOnHsrNearConvKm': round(conv_on_hsr_near_conv_km, 1),
            'shapesTotal': len(shape_plans),
            'shapesOsmRouted': shape_osm_count,
            'shapesDirected': shape_dir_count,
            'displayLegsTotal': len(display_plans),
            'displayLegsOsmRouted': disp_osm_count,
            'origVerticesTotal': orig_verts_total,
            'newVerticesTotal': new_verts_total,
            'vertexRatio': round(new_verts_total / max(1, orig_verts_total), 3),
        }
        out.execute('INSERT INTO meta VALUES(?,?,1)', (rel_sig, cache_key))
        out.execute('INSERT INTO summary VALUES(?)', (json.dumps(summary, ensure_ascii=False),))
        out.commit()
    tmp.replace(output_path)

    # 6. Persist compressed cache for subsequent CI runs
    try:
        route_cache_dir.mkdir(parents=True, exist_ok=True)
        for old in route_cache_dir.glob('osm-routes-*.sqlite.gz'):
            if old.name != cached_gz.name:
                old.unlink(missing_ok=True)
        gz_tmp = cached_gz.with_suffix('.tmp')
        with output_path.open('rb') as src, gzip.open(gz_tmp, 'wb', compresslevel=6) as dst:
            shutil.copyfileobj(src, dst)
        gz_tmp.replace(cached_gz)
    except OSError as exc:
        print(f'[OSM Route] Warning: could not write route cache ({exc})', flush=True)

    print(f'[OSM Route] Done: {json.dumps(summary, ensure_ascii=False)}', flush=True)


# ---------------------------------------------------------------------------
# Runtime read helpers (used by space_tiles.py, region_live.py, server.py)
# ---------------------------------------------------------------------------

def flags_for_range(spans: Sequence[Sequence], d_start: float, d_end: float) -> int:
    """Weighted dominant track flags bitmask across distance range [d_start, d_end]."""
    if not spans:
        return 0
    if d_end <= d_start:
        for _, _, a, b, flg in spans:
            if a <= d_start <= b:
                return int(flg)
        return int(spans[-1][4])
    tot = 0.0
    osm_w = 0.0
    dir_w = 0.0
    for _, _, a, b, flg in spans:
        ov = min(d_end, b) - max(d_start, a)
        if ov <= 0.0:
            continue
        tot += ov
        if flg & FLAG_OSM_ROUTED:
            osm_w += ov
        if flg & FLAG_DIRECTED:
            dir_w += ov
    if tot <= 0.0:
        return int(spans[0][4])
    out = 0
    if osm_w / tot >= 0.5:
        out |= FLAG_OSM_ROUTED
    if dir_w / tot >= 0.5:
        out |= FLAG_DIRECTED
    return out


@lru_cache(maxsize=1)
def _osm_routes_enabled() -> bool:
    if not OSM_ROUTES.is_file():
        return False
    try:
        with closing(sqlite3.connect(f'{OSM_ROUTES.as_uri()}?mode=ro', uri=True)) as db:
            row = db.execute('SELECT enabled FROM meta').fetchone()
            return bool(row and row[0])
    except sqlite3.Error:
        return False


@lru_cache(maxsize=256)
def load_shape_route(shape: str):
    """Return (ds, coords, spans, inferred_legs, directed, osm_routed) or None."""
    if not shape or not _osm_routes_enabled():
        return None
    with closing(sqlite3.connect(f'{OSM_ROUTES.as_uri()}?mode=ro', uri=True)) as db:
        row = db.execute(
            'SELECT track, spans, inferred_legs, directed, osm_routed FROM shape_routes WHERE shape=?',
            (shape,),
        ).fetchone()
    if not row:
        return None
    ds, coords = unpack_track_arrays(row[0])
    return (
        ds,
        coords,
        unpack_json_raw(row[1]),
        unpack_json_raw(row[2]) if row[2] is not None else None,
        bool(row[3]),
        bool(row[4]),
    )


@lru_cache(maxsize=256)
def load_display_route(trip: str, seq: int):
    """Return (path, spans, directed, osm_routed) or None."""
    if not _osm_routes_enabled():
        return None
    with closing(sqlite3.connect(f'{OSM_ROUTES.as_uri()}?mode=ro', uri=True)) as db:
        row = db.execute(
            'SELECT track, spans, directed, osm_routed FROM display_routes WHERE trip=? AND seq=?',
            (trip, seq),
        ).fetchone()
    if not row:
        return None
    ds, coords = unpack_track_arrays(row[0])
    path = [[d, pt[0], pt[1]] for d, pt in zip(ds, coords)]
    return path, unpack_json_raw(row[1]), bool(row[2]), bool(row[3])


@lru_cache(maxsize=1)
def load_osm_route_summary():
    if not _osm_routes_enabled():
        return None
    with closing(sqlite3.connect(f'{OSM_ROUTES.as_uri()}?mode=ro', uri=True)) as db:
        row = db.execute('SELECT json FROM summary').fetchone()
        return json.loads(row[0]) if row else None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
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


if __name__ == '__main__':
    main()
