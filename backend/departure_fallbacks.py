"""Offline fallback leg routing, corridor refinement, and hairpin scrubbing."""
from bisect import bisect_left, bisect_right
from contextlib import closing
import json
import sqlite3
import zlib

from shape_excursions import (
    cumulative,
    early_station_pass,
    find_hairpin_excursion,
    prune_hairpin_excursions,
    simplify_leg,
)
from train_classes import (
    emu_prefixes,
    fast_prefixes,
    plausible_leg_average_kmh,
    trip_first_days,
)
from train_relations import TIMETABLE, metres, point


def _resolve_initial_leg(ctx, meta, s, n, start, end, dep, arr, seq, legs, anchors, shape):
    """Choose the initial candidate polyline for a missing display leg.

    Stage order: shape-anchor slice -> class-isolated GTFS TrackNetwork ->
    basemap TileRoutes (with detour check against CorridorNetwork) ->
    same-class DonorRoutes -> CorridorNetwork (with mixed-speed retry for
    ordinary trains stuck on 2x avoidance loops such as 胶州北->高密).
    """
    from train_relations import shape_path
    corridors, tiles, donors = ctx['corridors'], ctx['tiles'], ctx['donors']
    fast_net, slow_net, full_net = ctx['fast_net'], ctx['slow_net'], ctx['full_net']
    number, is_hsr, is_ordinary = meta['number'], meta['is_hsr'], meta['is_ordinary']
    emu, fast_set, plausible_cap = meta['emu'], meta['fast_set'], meta['plausible_cap']
    group = number[:1]
    hard_limit = 380 if group in emu else 220
    dur = arr - dep

    if (legs is None or legs[seq]) and anchors and None not in anchors[seq:seq+2] and anchors[seq+1] > anchors[seq]:
        axis = shape_path(shape)
        a, b = anchors[seq:seq+2]
        path = [point(axis, a), *axis[1][bisect_right(axis[0], a):bisect_left(axis[0], b)], point(axis, b)]
        path[0], path[-1] = start, end
        return '时刻推算', path

    if is_hsr:
        kind, path = fast_net.route(start, end)
    elif is_ordinary:
        kind, path = slow_net.route(start, end)
        if kind == '路网推测':
            if cumulative(path)[-1] * 3.6 > dur * plausible_cap:
                alt_kind, alt_path = full_net.route(start, end)
                if alt_kind == '路网推测' and cumulative(alt_path)[-1] * 3.6 <= dur * plausible_cap:
                    kind, path = alt_kind, alt_path
        elif kind == '站间示意':
            # Prefer pure-conventional basemap tracks/corridors before borrowing
            # unfiltered shapes (which include HSR corridors passing pure-HSR hubs).
            full_kind, full_path = full_net.route(start, end)
            if full_kind == '路网推测':
                lines = tuple(sorted(tiles.visits[s].keys() & tiles.visits[n].keys()))
                tile_kind, tile_path = tiles.route(s, n, start, end, True, prefer_hsr=False)
                alt_kind, alt_path = corridors.station_route(s, n, start, end, False, lines)
                cruise = max(1, dur - min(60, dur / 4))
                full_len = cumulative(full_path)[-1]
                alt_ds = cumulative(alt_path) if alt_path else None
                tile_ds = cumulative(tile_path) if tile_kind == '底图推测' else None
                if (tile_ds
                        and corridors.conventional_coverage(tile_path) >= 0.70
                        and tile_ds[-1] * 3.6 <= plausible_cap * cruise
                        and early_station_pass(tile_path, tile_ds, end) is None
                        and (alt_ds is None or tile_ds[-1] <= alt_ds[-1] * 1.12 + 3000)
                        and tile_ds[-1] <= full_len * 1.35 + 15000):
                    kind, path = tile_kind, tile_path
                elif (alt_ds
                        and corridors.conventional_coverage(alt_path) >= 0.70
                        and alt_ds[-1] * 3.6 <= plausible_cap * cruise
                        and early_station_pass(alt_path, alt_ds, end) is None
                        and alt_ds[-1] <= full_len * 1.35 + 15000):
                    kind, path = alt_kind, alt_path
                else:
                    kind, path = full_kind, full_path
    else:
        kind, path = full_net.route(start, end)

    if kind == '路网推测':
        # A disconnected platform vertex can force graph search past the destination to a distant crossover.
        lines = tiles.visits[s].keys() & tiles.visits[n].keys()
        mileages = tiles.station_distances(s, n)
        distances = cumulative(path)
        length = distances[-1]
        first_visit = early_station_pass(path, distances, end)
        check_cap = plausible_cap if is_ordinary else hard_limit
        if (first_visit is not None or length * 3.6 > dur * check_cap
                or (mileages and all(length - m > max(5000, .18 * m) for m in mileages))):
            tile_kind, tile_path = tiles.route(s, n, start, end, group not in fast_set, prefer_hsr=is_hsr)
            options = []
            if tile_kind == '底图推测':
                options.append((tile_kind, tile_path))
            donor = donors.route(s, n, group if group.isalpha() else '#', start, end)
            if donor:
                options.append(('同类车径路推测', donor))
            for alt_kind, alt in options:
                ds = cumulative(alt)
                if ds[-1] * 3.6 > dur * check_cap or early_station_pass(alt, ds, end) is not None:
                    continue
                if lines and not any(tiles.fits_line(line, s, n, alt) for line in lines):
                    continue
                if not lines and alt_kind == '底图推测':
                    # Anonymous tracks alone do not identify a service's route.
                    if first_visit is None or abs(ds[-1] - first_visit) > max(1200, .02 * first_visit):
                        continue
                saving = length - ds[-1]
                if saving > max(3000, .12 * length) or (first_visit is not None and saving > 8000):
                    kind, path = alt_kind, alt
                    break

    if kind == '站间示意':
        kind, path = tiles.route(s, n, start, end, group not in fast_set, prefer_hsr=is_hsr)
        if kind in {'底图推测', '站序示意'}:
            length = sum(metres(a, b) for a, b in zip(path, path[1:]))
            speed = length * 3.6 / dur
            check_cap = plausible_cap if is_ordinary else hard_limit
            if speed > check_cap:
                kind, path = '站间示意', [start, end]
            elif length > 1.75 * metres(start, end) + 15000:
                # Reject 2x basemap detours (e.g. 合肥<->蚌埠 285 km) when CorridorNetwork has a direct alignment.
                fast = 'hsr' if is_hsr else (group in fast_set)
                lines = tuple(sorted(tiles.visits[s].keys() & tiles.visits[n].keys()))
                alt_kind, alt_path = corridors.station_route(s, n, start, end, fast, lines)
                if alt_path:
                    alt_ds = cumulative(alt_path)
                    alt_len = alt_ds[-1]
                    if (alt_len <= 0.72 * length
                            and alt_len * 3.6 / dur <= check_cap
                            and early_station_pass(alt_path, alt_ds, end) is None
                            and (not is_ordinary or corridors.conventional_coverage(alt_path) >= 0.70)):
                        kind, path = alt_kind, alt_path

    if kind in {'站间示意', '站序示意'}:
        prefix = number[0]
        donor = donors.route(s, n, prefix if prefix.isalpha() else '#', start, end)
        if donor:
            length = sum(metres(a, b) for a, b in zip(donor, donor[1:]))
            known = tiles.visits[s].keys() & tiles.visits[n].keys()
            check_cap = plausible_cap if is_ordinary else hard_limit
            if (length * 3.6 / dur <= check_cap
                    and (not known or any(tiles.fits_line(name, s, n, donor) for name in known))):
                kind, path = '同类车径路推测', donor

    if kind in {'站间示意', '站序示意'}:
        fast = 'hsr' if is_hsr else (group in fast_set)
        lines = tuple(sorted(tiles.visits[s].keys() & tiles.visits[n].keys()))
        kind, path = corridors.station_route(s, n, start, end, fast, lines)
        if not path:
            raise ValueError(f"{meta['trip']} {s} → {n}: unresolved railway corridor")
        cur_len = sum(metres(a, b) for a, b in zip(path, path[1:]))
        speed = cur_len * 3.6 / dur
        if is_ordinary and not fast and (speed > plausible_cap or cur_len > 1.8 * metres(start, end) + 10000):
            # Mixed-speed retry: ordinary trains calling on passenger-dedicated tracks (e.g., 胶州北->高密
            # on 胶济客专线) otherwise detour 2x around conventional loops at impossible speeds.
            alt_kind, alt_path = corridors.station_route(s, n, start, end, True, lines)
            if alt_path:
                alt_len = sum(metres(a, b) for a, b in zip(alt_path, alt_path[1:]))
                if alt_len <= 0.70 * cur_len and alt_len * 3.6 / dur <= plausible_cap:
                    kind, path, speed = alt_kind, alt_path, alt_len * 3.6 / dur
        if speed > (380 if fast else 220):
            raise ValueError(f"{meta['trip']} {s} → {n}: implausible corridor speed {speed:.1f}")
    return kind, path


def _refine_leg_corridor(ctx, meta, s, n, start, end, dep, arr, kind, path, conv_lines):
    """Apply parallel-corridor overrides, loop simplification, and timetable-witness review."""
    corridors, tiles, donors, witnesses = ctx['corridors'], ctx['tiles'], ctx['donors'], ctx['witnesses']
    number, service, is_hsr, is_ordinary = meta['number'], meta['service'], meta['is_hsr'], meta['is_ordinary']
    emu, first_day, plausible_cap = meta['emu'], meta['first_day'], meta['plausible_cap']
    dur = arr - dep
    group = number[:1]
    line = conv_lines.get(frozenset((s, n))) if is_ordinary else None
    on_high_speed = line and corridors.follows_parallel_high_speed(path, line)
    if line and (on_high_speed or kind == '路网推测'):
        replacement = tiles.conventional_station_path(corridors, s, n, start, end, line)
        distances = cumulative(replacement) if replacement else None
        if (distances and distances[-1] * 3.6 <= 200 * (dur - min(60, dur / 4))
                and early_station_pass(replacement, distances, end) is None):
            kind, path = '底图推测', replacement
        elif on_high_speed:
            kind = '径路不确定'
    if kind in {'时刻推算', '路网推测'}:
        mileages = tiles.station_distances(s, n)
        limit = 380 if group in emu else (plausible_cap if is_ordinary else 220)
        cleaned = simplify_leg([tuple(p) for p in path], dur, limit, mileages)
        if cleaned:
            kind, path = '轨迹去绕行推测', cleaned
    if kind == '路网推测':
        candidate = (tiles.conventional_parallel_route(corridors, s, n, path, dur)
                     if is_ordinary else None)
        if not candidate:
            candidate = tiles.compare_fallback(
                corridors, donors, s, n, start, end, path, dur, group,
                prefer_hsr=is_hsr, first_day=first_day,
            )
        if candidate:
            kind, path = candidate
    if is_hsr and kind in {'路网推测', '径路不确定'}:
        # Symmetric to conventional_parallel_route: replace inferred HSR legs that still ride
        # classic R/R2 track when CorridorNetwork('hsr') finds a clean HSR/RR alignment.
        ratio, maxc = corridors.classic_conventional_exposure(path)
        if ratio >= .15 and maxc >= 3000:
            common = tuple(sorted(tiles.visits[s].keys() & tiles.visits[n].keys()))
            alt_kind, alt = corridors.station_route(s, n, start, end, 'hsr', common)
            if alt:
                cur_len = cumulative(path)[-1]
                ds = cumulative(alt)
                alt_len = ds[-1]
                if (alt_len * 3.6 <= dur * 380
                        and alt_len <= max(cur_len * 1.15, cur_len + 5000)
                        and early_station_pass(alt, ds, end) is None):
                    alt_ratio, alt_maxc = corridors.classic_conventional_exposure(alt)
                    cleaner = (alt_maxc < 2000 or (alt_ratio < ratio * .5 and alt_maxc < maxc * .7))
                    line_ok = (not common
                               or any(tiles.fits_line(name, s, n, alt) for name in common)
                               or corridors.station_line_support(alt, common, common))
                    if cleaner and line_ok:
                        kind, path = alt_kind, alt
    if is_ordinary and kind in {'路网推测', '径路不确定'}:
        reviewed = witnesses.review(s, n, path, dur, service, donors, group if group.isalpha() else '#')
        if reviewed:
            kind, path = reviewed
    return kind, path, line


def _scrub_leg_hairpins(ctx, meta, s, n, start, end, dep, arr, kind, path, line):
    """Replace or geometrically prune mid-leg hairpin excursions and sharp tile-join kinks."""
    if kind == '含铁路轮渡推测':
        return kind, path
    corridors, tiles, donors = ctx['corridors'], ctx['tiles'], ctx['donors']
    number, is_hsr, is_ordinary = meta['number'], meta['is_hsr'], meta['is_ordinary']
    emu, fast_set = meta['emu'], meta['fast_set']
    group = number[:1]
    dur = arr - dep
    limit = 380 if group in emu else 220

    hp = find_hairpin_excursion(path)
    if hp is not None:
        cur_len = cumulative(path)[-1]
        mileages = tiles.station_distances(s, n)
        pruned_est = cur_len - hp['removed_m']
        documented = bool(mileages) and any(
            abs(cur_len - m) <= 1500.0 and (m - pruned_est) > max(3000.0, 0.08 * m)
            for m in mileages
        )
        if not documented:
            cruise = max(1.0, dur - min(60.0, dur / 4.0))
            common = tuple(sorted(tiles.visits[s].keys() & tiles.visits[n].keys()))
            fast = 'hsr' if is_hsr else (group in fast_set)
            cur_ratio, cur_maxc = corridors.classic_conventional_exposure(path) if is_hsr else (0.0, 0.0)
            candidates = []
            alt_kind, alt_path = corridors.station_route(s, n, start, end, fast, common)
            if alt_path:
                candidates.append((alt_kind, alt_path))
            donor = donors.route(s, n, group if group.isalpha() else '#', start, end)
            if donor:
                candidates.append(('同类车径路推测', donor))
            if kind == '路网推测':
                tk, tp = tiles.route(s, n, start, end, group not in fast_set, prefer_hsr=is_hsr)
                if tk == '底图推测' and tp:
                    candidates.append((tk, tp))
            best_rep = None
            for cand_kind, raw_cand in candidates:
                cand_path = [tuple(p) for p in raw_cand]
                cand_ds = cumulative(cand_path)
                cand_len = cand_ds[-1]
                if cand_len >= cur_len - 1000.0 or cand_len * 3.6 > dur * limit:
                    continue
                if early_station_pass(cand_path, cand_ds, end) is not None:
                    continue
                if mileages and not any(abs(cand_len - m) <= max(5000.0, 0.15 * m) for m in mileages):
                    if any(abs(cur_len - m) <= max(5000.0, 0.15 * m) for m in mileages):
                        continue
                if is_ordinary:
                    if line and corridors.follows_parallel_high_speed(cand_path, line):
                        continue
                    if cand_len * 3.6 > 200 * cruise:
                        continue
                    if cand_kind in {'底图接轨推测', '底图推测'} and corridors.conventional_coverage(cand_path) < 0.70:
                        continue
                elif is_hsr:
                    c_ratio, c_maxc = corridors.classic_conventional_exposure(cand_path)
                    if c_maxc > max(2000.0, cur_maxc) or c_ratio > max(0.10, cur_ratio + 0.02):
                        continue
                cand_hp = find_hairpin_excursion(cand_path)
                if cand_hp is not None and cand_hp['arm_m'] >= hp['arm_m'] - 1000.0:
                    continue
                rank = (0 if cand_hp is None else 1, cand_len)
                if best_rep is None or rank < best_rep[0]:
                    best_rep = (rank, cand_kind, cand_path)
            if best_rep is not None:
                _, kind, path = best_rep
            if find_hairpin_excursion(path) is not None:
                pruned, removed_m = prune_hairpin_excursions(path)
                if removed_m >= 1500.0 and len(pruned) >= 2:
                    new_len = cumulative(pruned)[-1]
                    if new_len >= max(300.0, metres(start, end) * 0.90) and new_len * 3.6 <= dur * limit:
                        path = pruned

    # Prune short (250-1000 m) tile-join / GTFS U-turn kinks before OSM routing.
    pruned_s, removed_s = prune_hairpin_excursions(path, min_arm_m=250.0, max_sep_m=450.0)
    if removed_s >= 400.0 and len(pruned_s) >= 2:
        new_len = cumulative(pruned_s)[-1]
        if new_len >= max(300.0, metres(start, end) * 0.90) and new_len * 3.6 <= dur * limit:
            path = pruned_s
    return kind, path


def _write_display_leg(out, trip, seq, dep, arr, s, n, kind, path, window_sec, day_sec):
    """Serialize cumulative-distance polyline and spatial-time bucket windows."""
    indexed = []
    distance = 0.
    for p in path:
        if indexed:
            delta = metres(indexed[-1][1:], p)
            if delta < 0.01:
                continue
            distance += delta
        indexed.append([distance, *p])
    if len(indexed) < 2:
        raise ValueError(f'{trip}: coincident stations {s} and {n}')
    blob = zlib.compress(json.dumps(indexed, separators=(',', ':')).encode(), 1)
    out.execute('INSERT INTO display_legs VALUES(?,?,?,?,?,?)', (trip, seq, dep, arr, kind, blob))
    ds = [v[0] for v in indexed]
    for t in range(dep // window_sec * window_sec, arr, window_sec):
        # Bound nonlinear acceleration/braking displacement by one ramp duration.
        ramp = min(60, (arr - dep) / 4)
        lo = max(0, (t - dep - ramp) / (arr - dep)) * distance
        hi = min(1, (t + window_sec - dep + ramp) / (arr - dep)) * distance
        part = indexed[max(0, bisect_right(ds, lo) - 1):bisect_left(ds, hi) + 1]
        xs = [p[1] for p in part]
        ys = [p[2] for p in part]
        out.execute(
            'INSERT INTO display_windows VALUES(?,?,?,?,?,?,?,?)',
            (t % day_sec, t // day_sec, trip, seq, min(xs), min(ys), max(xs), max(ys)),
        )


def save_fallbacks(out, runs, locations, calendar):
    """Build offline display_legs & display_windows for timetable legs missing a usable profile."""
    from corridor_paths import CorridorNetwork
    from departure_paths import (
        CONVENTIONAL_LINES,
        DonorRoutes,
        TileRoutes,
        TimetableCorridors,
        TrackNetwork,
        conventional_trips,
        geographic,
        high_speed_trips,
        inherited_shapes,
        original_shapes,
    )
    from line_live import WINDOW, indexed_profile
    from train_relations import DAY, inferred_route

    corridors = CorridorNetwork()
    tiles = TileRoutes(locations)
    out.executescript("""
      CREATE TABLE display_legs(trip TEXT, seq INTEGER, start INTEGER, end INTEGER, kind TEXT, path BLOB,
        PRIMARY KEY(trip,seq));
      CREATE TABLE display_windows(bucket INTEGER, offset INTEGER,trip TEXT,seq INTEGER,
        west REAL,south REAL,east REAL,north REAL);
    """)
    with closing(sqlite3.connect(TIMETABLE)) as db:
        ordinary = conventional_trips(db)
        high_speed = high_speed_trips(db)
        first_days = trip_first_days(db)
        donors = DonorRoutes(runs, inherited_shapes(db))
    ctx = {
        'corridors': corridors,
        'tiles': tiles,
        'donors': donors,
        'fast_net': TrackNetwork(original_shapes(include=high_speed, exclude=ordinary)),
        'slow_net': TrackNetwork(original_shapes(exclude=high_speed)),
        'full_net': TrackNetwork(original_shapes()),
        'witnesses': TimetableCorridors(runs, ordinary, calendar, tiles, corridors),
    }

    def endpoint(code, trip_id):
        mapped, gtfs = locations[code]
        if not (mapped or gtfs):
            raise ValueError(f'{trip_id}: missing station position {code}')
        return tuple(geographic(mapped) if mapped else gtfs)

    for trip, (number, service, shape, calls) in runs.items():
        curve, times, anchors = indexed_profile(trip) if shape else ([], [], [])
        legs = inferred_route(trip)[1] if shape.startswith('inferred:') else None
        is_hsr = trip in high_speed
        is_ordinary = trip in ordinary
        first_day = first_days.get(trip, '')
        meta = {
            'trip': trip,
            'number': number,
            'service': service,
            'is_hsr': is_hsr,
            'is_ordinary': is_ordinary,
            'first_day': first_day,
            'emu': emu_prefixes(first_day),
            'fast_set': fast_prefixes(first_day),
            'plausible_cap': plausible_leg_average_kmh(number, first_day, is_ordinary=is_ordinary),
        }
        for seq, ((s, _, dep), (n, arr, next_dep)) in enumerate(zip(calls, calls[1:])):
            if seq + 2 < len(calls):
                arr = min(arr, next_dep)
            i, j = bisect_right(times, dep), bisect_left(times, arr)
            if (anchors and anchors[seq] is not None and anchors[seq + 1] is not None
                    and anchors[seq + 1] > anchors[seq] and i < j and all(x is not None for _, x in curve[i:j])):
                continue
            if arr <= dep:
                raise ValueError(f'{trip}: nonpositive running time {s} to {n}')
            start, end = endpoint(s, trip), endpoint(n, trip)
            kind, path = _resolve_initial_leg(ctx, meta, s, n, start, end, dep, arr, seq, legs, anchors, shape)
            kind, path, line = _refine_leg_corridor(ctx, meta, s, n, start, end, dep, arr, kind, path, CONVENTIONAL_LINES)
            kind, path = _scrub_leg_hairpins(ctx, meta, s, n, start, end, dep, arr, kind, path, line)
            _write_display_leg(out, trip, seq, dep, arr, s, n, kind, path, WINDOW, DAY)
    out.execute('CREATE INDEX display_bucket ON display_windows(bucket,west)')
