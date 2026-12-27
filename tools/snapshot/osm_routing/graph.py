"""Directed edge-state OSM railway graph with double-track and turnout topology."""
from __future__ import annotations

import collections
from dataclasses import dataclass
import json
import lzma
import math
from pathlib import Path
import time
from typing import Dict, List, Optional, Sequence, Tuple

from .geometry import (
    DEG_M,
    angle_diff,
    bearing_deg,
    chord_bearing_from_start,
    chord_bearing_to_end,
    decode_microdeg,
    dist_m,
    meters_xy,
    point_seg_dist_m,
    polyline_length_m,
    sanitize_way_zfolds,
)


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

        raw_ways, plat_grid = self._load_archive(archive_path, bbox)
        self._build_edges(raw_ways, plat_grid)
        self._detect_double_tracks()
        self._build_turn_adj()

        self.build_seconds = round(time.monotonic() - t0, 2)
        self.double_track_edges = sum(1 for e in self.edges if e.is_double_track) // 2
        self.platform_edges = sum(1 for e in self.edges if e.is_platform) // 2
        print(
            f"[OSM Route] Graph built in {self.build_seconds:.2f}s: {len(self.nodes):,} nodes, "
            f"{len(self.edges)//2:,} undirected edges ({self.double_track_edges:,} double-track, "
            f"{self.platform_edges:,} platform tracks)",
            flush=True,
        )

    def _load_archive(
        self,
        archive_path: Path,
        bbox: Optional[Tuple[float, float, float, float]],
    ):
        raw_ways: List[Tuple[dict, List[Tuple[int, int]]]] = []
        plat_grid: Dict[
            Tuple[int, int],
            List[Tuple[int, float, float, float, float, List[Tuple[float, float]]]],
        ] = collections.defaultdict(list)

        with lzma.open(archive_path, 'rt', encoding='utf-8') as f:
            for line in f:
                layer, is_poly, _minzoom, props, d = json.loads(line)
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
                    pb = (int(bool(is_poly)), min(xs), min(ys), max(xs), max(ys), fpts)
                    gx0, gy0 = math.floor(pb[1] / self.GRID_DEG), math.floor(pb[2] / self.GRID_DEG)
                    gx1, gy1 = math.floor(pb[3] / self.GRID_DEG), math.floor(pb[4] / self.GRID_DEG)
                    for gx in range(gx0, gx1 + 1):
                        for gy in range(gy0, gy1 + 1):
                            plat_grid[(gx, gy)].append(pb)
                else:
                    if bbox is not None:
                        if not any(bbox[0] <= x / 1e6 <= bbox[2] and bbox[1] <= y / 1e6 <= bbox[3] for x, y in ipts):
                            continue
                    raw_ways.append((props, ipts))
        return raw_ways, plat_grid

    def _get_node(self, pt: Tuple[int, int]) -> int:
        nid = self.nodes.get(pt)
        if nid is None:
            nid = len(self.nodes)
            self.nodes[pt] = nid
        return nid

    def _near_platform(self, coords: List[Tuple[float, float]], plat_grid) -> bool:
        xs = [c[0] for c in coords]
        ys = [c[1] for c in coords]
        gx0 = math.floor(min(xs) / self.GRID_DEG) - 1
        gy0 = math.floor(min(ys) / self.GRID_DEG) - 1
        gx1 = math.floor(max(xs) / self.GRID_DEG) + 1
        gy1 = math.floor(max(ys) / self.GRID_DEG) + 1
        if not any((gx, gy) in plat_grid for gx in range(gx0, gx1 + 1) for gy in range(gy0, gy1 + 1)):
            return False

        samples = [coords[0]]
        acc = 0.0
        for a, b in zip(coords, coords[1:]):
            seg_l = dist_m(a[0], a[1], b[0], b[1])
            if seg_l > 60.0:
                n = int(seg_l // 60.0) + 1
                for k in range(1, n + 1):
                    t = k / n
                    samples.append((a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])))
                acc = 0.0
            else:
                acc += seg_l
                if acc >= 60.0:
                    samples.append(b)
                    acc = 0.0
        if samples[-1] != coords[-1]:
            samples.append(coords[-1])

        for sx, sy in samples:
            gx, gy = math.floor(sx / self.GRID_DEG), math.floor(sy / self.GRID_DEG)
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for is_poly, minx, miny, maxx, maxy, poly in plat_grid.get((gx + dx, gy + dy), ()):
                        if not (minx - 0.0003 <= sx <= maxx + 0.0003 and miny - 0.0003 <= sy <= maxy + 0.0003):
                            continue
                        # Platform polygon borders sit 1.8-3.9 m from adjacent platform tracks,
                        # whereas platformless center mainlines sit 7.5-10.2 m away.
                        # Centerline-mapped island platforms (is_poly=0) require ~8.5 m clearance.
                        max_d = 4.8 if is_poly else 8.5
                        for a, b in zip(poly, poly[1:]):
                            d, _ = point_seg_dist_m(sx, sy, a[0], a[1], b[0], b[1])
                            if d <= max_d:
                                return True
        return False

    def _build_edges(self, raw_ways, plat_grid) -> None:
        v_count: Dict[Tuple[int, int], int] = collections.Counter()
        for _, ipts in raw_ways:
            v_count[ipts[0]] += 2
            v_count[ipts[-1]] += 2
            for pt in ipts[1:-1]:
                v_count[pt] += 1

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
                coords = sanitize_way_zfolds([(x / 1e6, y / 1e6) for x, y in seg_i])
                length = polyline_length_m(coords)
                if length < 0.5:
                    continue
                u = self._get_node(seg_i[0])
                v = self._get_node(seg_i[-1])
                mid = coords[len(coords) // 2]
                is_plat = self._near_platform(coords, plat_grid)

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

    def _detect_double_tracks(self) -> None:
        """Detect parallel double-track mainlines & China Railway left-hand side via spatial grid."""
        for e in self.edges:
            if e.eid % 2 != 0 or e.length_m < 12.0 or e.service != 'main':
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
                        if o.service != 'main' or o.length_m < 10.0:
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

    def _build_turn_adj(self) -> None:
        """Precompute legal edge-to-edge turnout transitions (<= 42 deg)."""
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
        self,
        lon: float,
        lat: float,
        rail_types: Sequence[str],
        radius_m: float = 600.0,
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
        from .matcher import match_corridor as _match_corridor

        return _match_corridor(
            self,
            gtfs_coords,
            train_class=train_class,
            stop_coords=stop_coords,
            corridor_radius_m=corridor_radius_m,
            source_kind=source_kind,
            duration_s=duration_s,
            allow_rescue_split=allow_rescue_split,
        )
