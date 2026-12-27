"""Physical 2m OSM track attribution for single-line running diagrams.

Computes per-line excluded leg maps ({trip_id: [from_seq, ...]}) using positive
OSM mainline evidence so parallel-corridor trains (e.g., Shiji HSR D1603 on
Dezhou East -> Jinan West, Huning Intercity on Shanghai Hongqiao -> Kunshan South,
or conventional trains on parallel HSR corridors) never pollute rival line
running diagrams, while preserving:
  1. Single-line stations (never excluded if either endpoint belongs only to L).
  2. Genuine half-leg cross-line trains (asymmetric <25% target & >=60% rival).
  3. Genuine shared-track corridors (auto-whitelisted when >=25% of L-anchored
     trips crossing a station pair ride the same-class shared OSM name).
  4. Unmapped / fallback (~3%) legs via conservative opposite-class fallback only.
"""
from __future__ import annotations

from bisect import bisect_left
import collections
from contextlib import closing
import json
import lzma
import math
from pathlib import Path
import re
import sqlite3
import time
from typing import Dict, List, Optional, Sequence, Set, Tuple
import zlib

from .geometry import (
    MIXED_CONV_ON_HSR_LINES,
    decode_microdeg,
    point_seg_dist_m,
    unpack_track_arrays,
)

_GRID_CELLS_PER_DEG = 20  # 0.05 deg (~5 km) spatial index cells
_MAX_MATCH_DIST_M = 28.0
_LINK_TRACK_RE = re.compile(
    r'(?:联络线|走行线|动走|立折线|引入线|疏解线|环线|站\d+道|动车.*线|咽喉|存车|牵出|出入段|出入库|折返线|专用线|货线)'
)
_SECTION_LINE_RE = re.compile(r'^(.+?线).+段$')
_HEX_KID_RE = re.compile(r'^[0-9a-f]{32}$')


def build_osm_way_grid(archive_path: Path):
    """Index all named non-yard OSM rail segments into a 0.05-deg spatial grid."""
    grid: Dict[Tuple[int, int], list] = collections.defaultdict(list)
    known_names: Set[str] = set()
    type_by_name: Dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    with lzma.open(archive_path, 'rt', encoding='utf-8') as stream:
        for raw_line in stream:
            obj = json.loads(raw_line)
            if obj[0] != 'rail':
                continue
            props = obj[3]
            rtype = props.get('type') or ''
            if rtype == 'YARD':
                continue
            nz = (props.get('name:zh') or props.get('name') or '').strip()
            line_tokens = [tok.strip() for tok in (props.get('lines') or '').split('|') if tok.strip()]
            names = tuple(dict.fromkeys(([nz] if nz else []) + line_tokens))
            if not names:
                continue
            for nm in names:
                known_names.add(nm)
                type_by_name[nm][rtype] += 1
            is_link = all(bool(_LINK_TRACK_RE.search(nm)) for nm in names)
            pts_micro = decode_microdeg(obj[4])
            if len(pts_micro) < 2:
                continue
            pts = [(x * 1e-6, y * 1e-6) for x, y in pts_micro]
            for (ax, ay), (bx, by) in zip(pts, pts[1:]):
                seg = (ax, ay, bx, by, names, is_link)
                x0 = int(math.floor(min(ax, bx) * _GRID_CELLS_PER_DEG))
                x1 = int(math.floor(max(ax, bx) * _GRID_CELLS_PER_DEG))
                y0 = int(math.floor(min(ay, by) * _GRID_CELLS_PER_DEG))
                y1 = int(math.floor(max(ay, by) * _GRID_CELLS_PER_DEG))
                for gx in range(x0, x1 + 1):
                    for gy in range(y0, y1 + 1):
                        grid[(gx, gy)].append(seg)
    return grid, known_names, type_by_name


def resolve_line_osm_names(
    name: str,
    aliases: Sequence[str],
    line_facts: dict,
    known_names: Set[str],
) -> Set[str]:
    """Resolve a canonical line name & metadata to matching OSM railway names."""
    cands: Set[str] = set()
    for raw in [name, *(aliases or ())]:
        if not raw:
            continue
        cands.add(raw)
        if not raw.endswith('线'):
            cands.add(raw + '线')
        sec_match = _SECTION_LINE_RE.match(raw)
        if sec_match:
            cands.add(sec_match.group(1))
    fact = line_facts.get(name) or {}
    for al in fact.get('aliases') or ():
        if al:
            cands.add(al)
    for sec_name in (fact.get('sections') or {}).values():
        if sec_name:
            cands.add(sec_name)
    if '宁蓉线' in cands:
        cands.add('沪蓉线')
    return {c for c in cands if c in known_names}


def _query_osm_point(mx: float, my: float, grid: dict):
    gx = int(math.floor(mx * _GRID_CELLS_PER_DEG))
    gy = int(math.floor(my * _GRID_CELLS_PER_DEG))
    best_d = _MAX_MATCH_DIST_M
    best = None
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            for ax, ay, bx, by, names, is_link in grid.get((gx + dx, gy + dy), ()):
                if (mx < min(ax, bx) - 0.0006 or mx > max(ax, bx) + 0.0006
                        or my < min(ay, by) - 0.0005 or my > max(ay, by) + 0.0005):
                    continue
                res = point_seg_dist_m(mx, my, ax, ay, bx, by)
                dist = res[0] if isinstance(res, tuple) else res
                if dist < best_d:
                    best_d = dist
                    best = (names, is_link)
    return best


def sample_leg_osm_names(
    ds: Sequence[float],
    coords: Sequence[Tuple[float, float]],
    lo: float,
    hi: float,
    grid: dict,
) -> Optional[Tuple[float, int, int, Dict[str, int]]]:
    """Sample evenly spaced interior points along [lo, hi] and count mainline OSM names."""
    if lo > hi:
        lo, hi = hi, lo
    leg_km = (hi - lo) / 1000.0
    if leg_km < 1.0 or len(ds) < 2:
        return None
    n_samples = max(7, min(32, int(leg_km / 2.5) + 2))
    main_counts: Dict[str, int] = collections.Counter()
    main_n = 0
    for idx in range(n_samples):
        td = lo + (hi - lo) * ((idx + 0.5) / n_samples)
        pos = bisect_left(ds, td)
        if pos <= 0:
            px, py = coords[0]
        elif pos >= len(ds):
            px, py = coords[-1]
        else:
            span = ds[pos] - ds[pos - 1]
            frac = (td - ds[pos - 1]) / span if span > 1e-6 else 0.0
            px = coords[pos - 1][0] + (coords[pos][0] - coords[pos - 1][0]) * frac
            py = coords[pos - 1][1] + (coords[pos][1] - coords[pos - 1][1]) * frac
        hit = _query_osm_point(px, py, grid)
        if hit and not hit[1]:
            main_n += 1
            for nm in hit[0]:
                main_counts[nm] += 1
    return leg_km, n_samples, main_n, dict(main_counts)


def _osm_name_is_hsr(name: str, type_by_name: Dict[str, collections.Counter]) -> Optional[bool]:
    counts = type_by_name.get(name)
    if not counts:
        return None
    hsr = counts.get('HSR', 0) + counts.get('RR', 0)
    conv = counts.get('R', 0) + counts.get('R2', 0)
    if hsr > conv * 2:
        return True
    if conv > hsr * 2:
        return False
    return None


def classify_diagram_exclusions(
    leg_observations: Sequence[Tuple[str, str, int, str, str, Sequence[str], Optional[Tuple]]],
    line_meta: Dict[str, Tuple[str, Set[str]]],
    station_to_lines: Dict[str, Set[str]],
    type_by_name: Dict[str, collections.Counter],
) -> Tuple[Dict[str, Dict[str, List[int]]], dict]:
    """Pure 4-rule classifier emitting {line_name: {trip_id: [from_seq, ...]}}."""
    trip_confirmed: Dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for tid, _, _, _, _, cand_lines, prof in leg_observations:
        if not prof:
            continue
        _, n_samp, main_n, main_counts = prof
        if main_n < max(3, int(n_samp * 0.35)):
            continue
        for lname in cand_lines:
            _, tnames = line_meta[lname]
            if not tnames:
                continue
            t_main = max((main_counts.get(nm, 0) for nm in tnames), default=0)
            if t_main / main_n >= 0.45:
                trip_confirmed[tid][lname] += 1

    # Pass 2: Auto-detect genuine shared-track corridors (e.g., Guiguang/Nanguang, Liunan/Nanguang).
    line_confirmed_total: collections.Counter = collections.Counter()
    pair_anchored_all: collections.Counter = collections.Counter()
    pair_anchored_rival: collections.Counter = collections.Counter()
    for tid, _, _, sid_a, sid_b, cand_lines, prof in leg_observations:
        if not prof:
            continue
        _, n_samp, main_n, main_counts = prof
        if main_n < max(3, int(n_samp * 0.35)):
            continue
        pair = (sid_a, sid_b) if sid_a <= sid_b else (sid_b, sid_a)
        for lname in cand_lines:
            _, tnames = line_meta[lname]
            if not tnames:
                continue
            t_main = max((main_counts.get(nm, 0) for nm in tnames), default=0)
            is_on_line = (t_main / main_n) >= 0.45
            if is_on_line:
                line_confirmed_total[lname] += 1
            other_confirmed = trip_confirmed[tid][lname] - (1 if is_on_line else 0)
            if other_confirmed >= 1:
                pair_anchored_all[(lname, pair)] += 1
                if not is_on_line:
                    r_cnt, r_nm = max(((c, nm) for nm, c in main_counts.items() if nm not in tnames), default=(0, ''))
                    if r_cnt / main_n >= 0.60:
                        pair_anchored_rival[(lname, pair, r_nm)] += 1

    shared_whitelist: Set[Tuple[str, Tuple[str, str], str]] = set()
    for (lname, pair, rival_nm), cnt in pair_anchored_rival.items():
        rtype, _ = line_meta[lname]
        rival_hsr = _osm_name_is_hsr(rival_nm, type_by_name)
        if (rtype == '普速铁路' and rival_hsr is True) or (rtype == '高速铁路' and rival_hsr is False):
            continue
        total_anc = pair_anchored_all[(lname, pair)]
        if cnt >= 2 and total_anc > 0 and (cnt / total_anc) >= 0.25:
            shared_whitelist.add((lname, pair, rival_nm))

    # Pass 3: Apply the 4 rules (single-station immunity, zero-hit immunity, positive OSM, 3% fallback guard).
    exclusions: Dict[str, Dict[str, List[int]]] = collections.defaultdict(lambda: collections.defaultdict(list))
    stats = {'excludedLegs': 0, 'fallbackClassExcluded': 0, 'sharedPairsProtected': len(shared_whitelist)}
    for tid, tier, seq_a, sid_a, sid_b, cand_lines, prof in leg_observations:
        pair = (sid_a, sid_b) if sid_a <= sid_b else (sid_b, sid_a)
        common_all = station_to_lines.get(sid_a, set()) & station_to_lines.get(sid_b, set())
        has_hsr_rival = any(line_meta[ln][0] == '高速铁路' for ln in common_all if ln in line_meta)
        has_conv_rival = any(line_meta[ln][0] == '普速铁路' for ln in common_all if ln in line_meta)
        for lname in cand_lines:
            rtype, tnames = line_meta[lname]
            if len(station_to_lines.get(sid_a, ())) <= 1 or len(station_to_lines.get(sid_b, ())) <= 1:
                continue
            has_osm = bool(prof) and prof[2] >= max(3, int(prof[1] * 0.35))
            if not tnames or line_confirmed_total[lname] == 0 or not has_osm:
                # 3% fallback leg degradation: apply only strict opposite-class guard when parallel rival exists.
                if rtype == '高速铁路' and lname not in MIXED_CONV_ON_HSR_LINES and tier == 'conv' and has_conv_rival:
                    exclusions[lname][tid].append(seq_a)
                    stats['excludedLegs'] += 1
                    stats['fallbackClassExcluded'] += 1
                elif rtype == '普速铁路' and tier == 'hsr_strict' and has_hsr_rival:
                    exclusions[lname][tid].append(seq_a)
                    stats['excludedLegs'] += 1
                    stats['fallbackClassExcluded'] += 1
                continue
            _, _, main_n, main_counts = prof
            t_main = max((main_counts.get(nm, 0) for nm in tnames), default=0)
            main_share = t_main / main_n
            r_cnt, r_nm = max(((c, nm) for nm, c in main_counts.items() if nm not in tnames), default=(0, ''))
            rival_share = r_cnt / main_n
            if main_share < 0.25 and rival_share >= 0.60:
                if (lname, pair, r_nm) in shared_whitelist:
                    continue
                exclusions[lname][tid].append(seq_a)
                stats['excludedLegs'] += 1

    compact = {lname: {tid: sorted(set(seqs)) for tid, seqs in sorted(tmap.items())}
               for lname, tmap in sorted(exclusions.items()) if tmap}
    stats['linesWithExclusions'] = len(compact)
    return compact, stats


def compute_diagram_exclusions(
    trains_db: Path,
    relations_db: Path,
    osm_db_conn: sqlite3.Connection,
    archive_path: Path,
    trip_class_map: Dict[str, str],
) -> Tuple[Dict[str, Dict[str, List[int]]], dict]:
    """Compute nationwide running-diagram per-leg exclusions against compiled osm-routes."""
    t0 = time.monotonic()
    from server import LINE_FACTS, line_details, query_catalog

    grid, known_names, type_by_name = build_osm_way_grid(archive_path)
    line_meta: Dict[str, Tuple[str, Set[str]]] = {}
    station_to_lines: Dict[str, Set[str]] = collections.defaultdict(set)

    with closing(sqlite3.connect(f'{trains_db.as_uri()}?mode=ro', uri=True)) as tdb:
        tdb.row_factory = sqlite3.Row
        all_lines = []
        page = 1
        while True:
            res = query_catalog('lines', {'page': [str(page)]})
            all_lines.extend(res['rows'])
            if page >= res['pages']:
                break
            page += 1
        for lmeta in all_lines:
            lid = lmeta['id']
            if lid.startswith('map:') or (lmeta.get('stations') or 0) < 2:
                continue
            detail = line_details(tdb, lid, False, False)
            if not detail:
                continue
            lname = detail['name']
            if lname in line_meta:
                continue
            sids = {
                pt['stationId']
                for pt in detail.get('points', ())
                if pt.get('stationId') and not _HEX_KID_RE.match(pt['stationId'])
            }
            if len(sids) < 2:
                continue
            tnames = resolve_line_osm_names(lname, lmeta.get('aliases') or (), LINE_FACTS, known_names)
            line_meta[lname] = (detail.get('railType') or '', tnames)
            for sid in sids:
                station_to_lines[sid].add(lname)

        trip_shapes = dict(tdb.execute('SELECT id, shape FROM trips'))
        trip_stops: Dict[str, List[Tuple[int, str]]] = collections.defaultdict(list)
        for tid, seq, sid in tdb.execute('SELECT trip, seq, station FROM times ORDER BY trip, seq'):
            trip_stops[tid].append((seq, sid))

    with closing(sqlite3.connect(f'{relations_db.as_uri()}?mode=ro', uri=True)) as rdb:
        trip_anchors = {
            tid: json.loads(zlib.decompress(blob))
            for tid, blob in rdb.execute('SELECT trip, anchors FROM profiles')
        }

    shape_keys = {row[0] for row in osm_db_conn.execute('SELECT shape FROM shape_routes')}
    display_keys = {(row[0], row[1]) for row in osm_db_conn.execute('SELECT trip, seq FROM display_routes')}
    track_cache: Dict[str, Optional[Tuple]] = {}
    leg_cache: Dict[Tuple, Optional[Tuple]] = {}

    def load_shape(key: str):
        if key not in track_cache:
            row = osm_db_conn.execute('SELECT track FROM shape_routes WHERE shape=?', (key,)).fetchone()
            track_cache[key] = unpack_track_arrays(row[0]) if row else None
        return track_cache[key]

    observations = []
    for tid, stops in trip_stops.items():
        if len(stops) < 2:
            continue
        shp = trip_shapes.get(tid) or ''
        anchors = trip_anchors.get(tid)
        tier = trip_class_map.get(tid, 'conv')
        if f'trip:{tid}' in shape_keys:
            eff_key = f'trip:{tid}'
        elif f'inferred:{tid}' in shape_keys:
            eff_key = f'inferred:{tid}'
        elif shp and shp in shape_keys:
            eff_key = shp
        else:
            eff_key = None

        for idx in range(len(stops) - 1):
            seq_a, sid_a = stops[idx]
            seq_b, sid_b = stops[idx + 1]
            if seq_b - seq_a != 1:
                continue
            cand_lines = sorted(station_to_lines.get(sid_a, set()) & station_to_lines.get(sid_b, set()))
            if not cand_lines:
                continue
            prof = None
            if (tid, idx) in display_keys:
                row = osm_db_conn.execute(
                    'SELECT track FROM display_routes WHERE trip=? AND seq=?', (tid, idx)
                ).fetchone()
                if row:
                    ds, coords = unpack_track_arrays(row[0])
                    if ds and ds[-1] > 1000.0:
                        prof = sample_leg_osm_names(ds, coords, 0.0, ds[-1], grid)
            elif eff_key and anchors and len(anchors) == len(stops):
                da, db_val = anchors[idx], anchors[idx + 1]
                if da is not None and db_val is not None:
                    lo, hi = (da, db_val) if da <= db_val else (db_val, da)
                    ck = (eff_key, int(round(lo / 50.0)), int(round(hi / 50.0)))
                    if ck not in leg_cache:
                        tr = load_shape(eff_key)
                        leg_cache[ck] = sample_leg_osm_names(tr[0], tr[1], lo, hi, grid) if tr else None
                    prof = leg_cache[ck]
            observations.append((tid, tier, seq_a, sid_a, sid_b, cand_lines, prof))

    exclusions, stats = classify_diagram_exclusions(observations, line_meta, station_to_lines, type_by_name)
    stats['diagramAttributionSeconds'] = round(time.monotonic() - t0, 2)
    stats['uniqueLegsSampled'] = len(leg_cache)
    return exclusions, stats
