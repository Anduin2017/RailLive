"""Repair demonstrable excursions inside one scheduled leg of a GTFS shape."""
from bisect import bisect_left, bisect_right
from collections import defaultdict
import gzip
import json
import math
import re

from train_relations import metres, seconds


def project_segment(p, a, b):
    scale = math.cos(math.radians(p[1]))
    x, y = (b[0]-a[0])*scale, b[1]-a[1]
    f = max(0, min(1, (((p[0]-a[0])*scale)*x+(p[1]-a[1])*y)/(x*x+y*y or 1)))
    return f, (a[0]+f*(b[0]-a[0]), a[1]+f*(b[1]-a[1]))


def station_hits(p, path, distances, radius):
    for i, (a, b) in enumerate(zip(path, path[1:])):
        if not min(a[1],b[1])-.012 <= p[1] <= max(a[1],b[1])+.012:
            continue
        f, q = project_segment(p,a,b)
        gap = metres(p,q)
        if gap <= radius:
            yield gap, distances[i]+f*(distances[i+1]-distances[i]), i, q


def cumulative(path):
    result = [0.]
    for a,b in zip(path,path[1:]):
        result.append(result[-1]+metres(a,b))
    return result


def early_station_pass(path, distances, station):
    """Mileage of an approach within 250 m followed by a substantial departure."""
    for _, along, segment, _ in station_hits(station,path,distances,250):
        if distances[-1]-along < 10000:
            break
        if any(metres(p,station)>2000 for p in path[segment+1:]):
            return along
    return None


def _bearing_deg(a, b):
    cos_lat = math.cos(math.radians(0.5 * (a[1] + b[1])))
    dx = (b[0] - a[0]) * cos_lat
    dy = b[1] - a[1]
    if dx == 0.0 and dy == 0.0:
        return 0.0
    return (math.degrees(math.atan2(dx, dy)) + 360.0) % 360.0


def _angle_diff(a, b):
    d = abs(a - b) % 360.0
    return 360.0 - d if d > 180.0 else d


def _interp_along(pts, cum, target_d):
    if target_d <= cum[0]:
        return pts[0], 0
    if target_d >= cum[-1]:
        return pts[-1], len(pts) - 2
    idx = bisect_right(cum, target_d) - 1
    idx = max(0, min(len(pts) - 2, idx))
    span = cum[idx + 1] - cum[idx]
    frac = 0.0 if span <= 1e-9 else max(0.0, min(1.0, (target_d - cum[idx]) / span))
    a, b = pts[idx], pts[idx + 1]
    return (a[0] + frac * (b[0] - a[0]), a[1] + frac * (b[1] - a[1])), idx


def _clean_path(path):
    pts = []
    for p in path:
        pt = (float(p[0]), float(p[1]))
        if not pts or metres(pts[-1], pt) >= 0.5:
            pts.append(pt)
    if len(pts) < 2 and len(path) >= 2:
        return [(float(path[0][0]), float(path[0][1])), (float(path[-1][0]), float(path[-1][1]))]
    return pts


def find_hairpin_excursion(
    path,
    *,
    min_arm_m=1000.0,
    max_sep_m=650.0,
    min_turn_deg=135.0,
    sharp_turn_deg=65.0,
    narrow_sep_m=100.0,
):
    """Detect a bogus within-leg hairpin spike, start-backtrack, or end-overshoot.

    Strictly distinguishes sharp dead-end graph-search U-turns (e.g. shooting into a
    disjoint hub vertex and reversing 180 deg back out) from smooth railway horseshoe
    curves / mountain spirals by requiring either a sharp local vertex bend (>=65 deg
    within +-350 m of apex) or a physically impossible narrow return gap (<=100 m at
    +-200 m from apex).

    Returns a dict describing the largest detected excursion, or None if clean.
    """
    pts = _clean_path(path)
    if len(pts) < 4:
        return None
    cum = cumulative(pts)
    total = cum[-1]
    if total < max(2500.0, 2.0 * min_arm_m):
        return None
    start, end = pts[0], pts[-1]
    chord = metres(start, end)
    best = None

    def consider(candidate):
        nonlocal best
        if best is None or candidate['removed_m'] > best['removed_m']:
            best = candidate

    # 1. Start-station backtrack: leaves start >= 1.2 km, then returns within <= 500 m
    #    of start before proceeding to end (e.g. 常平 -> 东莞东 -> 常平 -> 东莞南).
    min_away = max(min_arm_m, 400.0)
    min_round = max(2.0 * min_arm_m, 700.0)
    if chord >= 1000.0:
        max_away = 0.0
        max_away_by_seg = [0.0] * len(pts)
        for i, p in enumerate(pts):
            d_st = metres(start, p)
            if d_st > max_away:
                max_away = d_st
            max_away_by_seg[i] = max_away
        back_hits = [
            (gap, along, seg, q)
            for gap, along, seg, q in station_hits(start, pts, cum, 500.0)
            if along >= min_round
            and total - along >= 1500.0
            and max_away_by_seg[seg] >= min_away
            and metres(q, start) < metres(q, end)
        ]
        if back_hits:
            gap, along, seg, q = max(back_hits, key=lambda h: h[1])
            consider({
                'kind': 'start_backtrack',
                'cut_start_d': 0.0,
                'cut_end_d': along,
                'arm_m': along * 0.5,
                'removed_m': along - gap,
                'apex': pts[max(range(seg + 1), key=lambda k: metres(start, pts[k]))],
                'join_a': start,
                'join_b': q,
            })

        # 2. End-station overshoot: arrives within <= 500 m of end, then overshoots
        #    >= min_away past end before reversing back into end (e.g. 商丘南 -> 曹县+1.8km -> 曹县).
        over_hits = []
        for gap, along, seg, q in station_hits(end, pts, cum, 500.0):
            rem = total - along
            if along < 1500.0 or rem < min_round:
                continue
            if metres(q, end) >= metres(q, start):
                continue
            far = max((metres(end, p) for p in pts[seg + 1:]), default=0.0)
            if far >= min_away:
                over_hits.append((gap, along, seg, q, rem, far))
        if over_hits:
            gap, along, seg, q, rem, _ = min(over_hits, key=lambda h: h[1])
            consider({
                'kind': 'end_overshoot',
                'cut_start_d': along,
                'cut_end_d': total,
                'arm_m': rem * 0.5,
                'removed_m': rem - gap,
                'apex': pts[max(range(seg + 1, len(pts)), key=lambda k: metres(end, pts[k]))],
                'join_a': q,
                'join_b': end,
            })

    # 3. Sharp mid-leg hairpin spike (exact-vertex OR parallel out-and-back tracks).
    #    Two-pointer walk tolerates ~25% arm asymmetry (e.g. 6.8 km in / 6.2 km out).
    step_m = min(250.0, max(50.0, min_arm_m / 3.0))
    margin_m = min(800.0, max(200.0, min_arm_m * 0.8))
    turn_chord_m = min(400.0, max(120.0, min_arm_m * 0.6))
    sep_probe_m = min(200.0, max(80.0, min_arm_m * 0.4))
    eff_narrow_sep = min(narrow_sep_m, sep_probe_m * 0.55)
    loc_win_m = min(350.0, max(150.0, min_arm_m * 0.6))
    min_removed = max(350.0, 1.5 * min_arm_m)
    n = len(pts)
    for i in range(1, n - 1):
        di = cum[i]
        if di < margin_m or total - di < margin_m:
            continue
        p_pre, _ = _interp_along(pts, cum, di - turn_chord_m)
        p_nxt, _ = _interp_along(pts, cum, di + turn_chord_m)
        turn_c = _angle_diff(_bearing_deg(p_pre, pts[i]), _bearing_deg(pts[i], p_nxt))
        if turn_c < min_turn_deg:
            continue

        # Smooth railway curve guard: require a sharp vertex kink OR tight narrow return gap.
        max_loc = 0.0
        for k in range(max(1, i - 35), min(n - 1, i + 36)):
            if abs(cum[k] - di) <= loc_win_m or k == i:
                lt = _angle_diff(_bearing_deg(pts[k - 1], pts[k]), _bearing_deg(pts[k], pts[k + 1]))
                if lt > max_loc:
                    max_loc = lt
        pa_probe, _ = _interp_along(pts, cum, max(0.0, di - sep_probe_m))
        pb_probe, _ = _interp_along(pts, cum, min(total, di + sep_probe_m))
        sep_probe = metres(pa_probe, pb_probe)
        if max_loc < sharp_turn_deg and sep_probe > eff_narrow_sep:
            continue

        # Walk outward along both arms while they remain parallel within max_sep_m.
        sa = sb = 0.0
        best_sa = best_sb = 0.0
        best_pa = best_pb = pts[i]
        best_sep = 0.0
        max_a = min(di, 50000.0)
        max_b = min(total - di, 50000.0)
        while True:
            cands = []
            for da, db in ((step_m, step_m), (step_m, 0.0), (0.0, step_m)):
                na, nb = sa + da, sb + db
                if na > max_a or nb > max_b:
                    continue
                if min(na, nb) >= 2.0 * step_m:
                    ratio = na / max(1.0, nb)
                    if not (0.72 <= ratio <= 1.38):
                        continue
                elif abs(na - nb) > 2.0 * step_m:
                    continue
                pa, _ = _interp_along(pts, cum, di - na)
                pb, _ = _interp_along(pts, cum, di + nb)
                sep = metres(pa, pb)
                if sep <= max_sep_m:
                    # Prefer advancing both arms symmetrically when separation is comparable.
                    score = sep + (0.0 if (da > 0 and db > 0) else 35.0)
                    cands.append((score, sep, na, nb, pa, pb))
            if not cands:
                break
            _, sep, sa, sb, pa, pb = min(cands, key=lambda item: item[0])
            best_sa, best_sb, best_pa, best_pb, best_sep = sa, sb, pa, pb, sep

        arm = min(best_sa, best_sb)
        removed = (best_sa + best_sb) - best_sep
        if arm >= min_arm_m and removed >= min_removed:
            consider({
                'kind': 'mid_spike',
                'cut_start_d': di - best_sa,
                'cut_end_d': di + best_sb,
                'arm_m': arm,
                'removed_m': removed,
                'apex': pts[i],
                'join_a': best_pa,
                'join_b': best_pb,
                'sep_m': best_sep,
                'turn_deg': turn_c,
                'local_turn_deg': max_loc,
            })

    return best


def prune_hairpin_excursions(path, *, min_arm_m=1000.0, max_sep_m=650.0, max_passes=4):
    """Iteratively remove detected bogus hairpin spikes/backtracks/overshoots.

    Returns `(cleaned_path, total_removed_m)`. If no hairpin is found, returns the
    original path unchanged with `0.0`.
    """
    pts = _clean_path(path)
    if len(pts) < 4:
        return list(path), 0.0
    orig_len = cumulative(pts)[-1]
    min_cut = max(350.0, 1.4 * min_arm_m)
    changed = False
    for _ in range(max_passes):
        hp = find_hairpin_excursion(pts, min_arm_m=min_arm_m, max_sep_m=max_sep_m)
        if not hp:
            break
        cum = cumulative(pts)
        d_a, d_b = hp['cut_start_d'], hp['cut_end_d']
        if hp['kind'] == 'start_backtrack':
            i_after = bisect_right(cum, d_b)
            cand = [pts[0], hp['join_b'], *pts[i_after:]]
        elif hp['kind'] == 'end_overshoot':
            i_before = bisect_left(cum, d_a)
            cand = [*pts[:i_before], hp['join_a'], pts[-1]]
        else:
            i_before = bisect_left(cum, d_a)
            i_after = bisect_right(cum, d_b)
            cand = [*pts[:i_before], hp['join_a'], hp['join_b'], *pts[i_after:]]
        cand = _clean_path(cand)
        if len(cand) < 2:
            break
        cur_len = cumulative(pts)[-1]
        new_len = cumulative(cand)[-1]
        if cur_len - new_len < min_cut:
            break
        pts = cand
        changed = True
    if not changed:
        return list(path), 0.0
    return pts, max(0.0, orig_len - cumulative(pts)[-1])


def simplify_leg(path, scheduled_seconds, limit, mileages):
    distances = cumulative(path)
    length = distances[-1]
    impossible = scheduled_seconds > 0 and length*3.6 > limit*scheduled_seconds
    def fits(length):
        return any(abs(length-m) <= max(1200, .08*m) for m in mileages)
    if not impossible and (not mileages or fits(length)):
        return
    # A station can occur on two parallel approaches to its platforms. Prefer
    # the final exit and first arrival only if the retained track fits the evidence.
    start, end = path[0], path[-1]
    exits = [h for h in station_hits(start,path,distances,250) if h[1]>3000]
    arrivals = [h for h in station_hits(end,path,distances,250) if length-h[1]>3000]
    lo = min(exits,key=lambda h:(round(h[0]/25),-h[1])) if exits else (0,0,0,start)
    hi = min(arrivals,key=lambda h:(round(h[0]/25),h[1])) if arrivals else (0,length,len(path)-2,end)
    if lo[1]>=hi[1]:
        # A → B → A → B: retain the first traversal when both ends repeat.
        lo = (0,0,0,start)
    retained = [start,lo[3],*path[lo[2]+1:hi[2]+1],hi[3],end]
    # Erase a closed excursion at the exact same railway vertex. Every retained
    # interior edge already exists in the source. Calls bound each leg separately.
    out, seen = [], {}
    for p in retained:
        if p in seen:
            cut = seen[p]+1
            for old in out[cut:]:
                del seen[old]
            del out[cut:]
        else:
            seen[p] = len(out)
            out.append(p)
    new = cumulative(out)[-1]
    if len(out)<2 or length-new < max(3000,.12*length):
        return
    if mileages and not fits(new):
        return
    if not mileages and (not impossible or new*3.6>scheduled_seconds*limit):
        return
    return out


def repair_shapes(db):
    axes = defaultdict(dict)
    for line,code,km in db.execute('SELECT line,code,mileage FROM line_stations WHERE code IS NOT NULL'):
        m = re.fullmatch(r'([\d,.]+)\s*km',km or '')
        if m:
            axes[code][line] = float(m[1].replace(',',''))*1000
    visits = defaultdict(list)
    for shape,trip,number,code,x,y,arr,dep in db.execute("""
        SELECT shape,trips.id,number,station,lon,lat,arrival,departure FROM trips
        JOIN times ON trip=trips.id JOIN stops ON station=stops.id
        WHERE shape<>'' ORDER BY trip,seq"""):
        visits[shape,trip].append((code,(x,y),seconds(arr),seconds(dep)))
    by_shape = defaultdict(list)
    for shape,trip,number in db.execute("SELECT shape,id,number FROM trips WHERE shape<>''"):
        by_shape[shape].append((trip,number))
    has_dates = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='dates'").fetchone()
    first_days = dict(db.execute("""
        SELECT trips.id, first_day FROM trips JOIN (
            SELECT service, min(date) AS first_day FROM dates WHERE kind=1 GROUP BY service
        ) AS calendars ON trips.service=calendars.service
    """)) if has_dates else {}
    repaired = 0
    for shape,blob in db.execute('SELECT id,path FROM shapes').fetchall():
        path = list(map(tuple,json.loads(gzip.decompress(blob))))
        if len(set(path))==len(path):
            continue
        distances = cumulative(path)
        for trip,number in by_shape[shape]:
            calls = visits[shape,trip]
            anchors = []
            after = -1
            for _,xy,_,_ in calls:
                hit = min((h for h in station_hits(xy,path,distances,1200) if h[1]>after),default=None) if None not in xy else None
                anchors.append(hit)
                if hit: after = hit[1]
            pieces = []
            cursor = 0
            for i,(a,b) in enumerate(zip(anchors,anchors[1:])):
                if not a or not b: continue
                code,_,_,dep = calls[i]
                dest,_,arr,_ = calls[i+1]
                km = [abs(axes[code][k]-axes[dest][k]) for k in axes[code].keys() & axes[dest].keys()]
                leg = [a[3],*path[bisect_right(distances,a[1]):bisect_left(distances,b[1])],b[3]]
                is_emu = number[:1] in 'GDC' or (first_days.get(trip,'') >= '20261228' and number[:1] in 'TK')
                fixed = simplify_leg(leg,arr-dep,380 if is_emu else 220,km)
                if fixed:
                    pieces.extend(path[cursor:bisect_left(distances,a[1])])
                    pieces.extend(fixed)
                    cursor = bisect_right(distances,b[1])
                    repaired += 1
            if not pieces: continue
            pieces.extend(path[cursor:])
            coords = [p for j,p in enumerate(pieces) if not j or p!=pieces[j-1]]
            packed = gzip.compress(json.dumps(coords,separators=(',',':')).encode(),compresslevel=3,mtime=0)
            if len(by_shape[shape])==1:
                db.execute('UPDATE shapes SET path=? WHERE id=?',(packed,shape))
            else:
                key = f'{shape}:corrected:{trip}'
                db.execute('INSERT INTO shapes VALUES(?,?)',(key,packed))
                db.execute('UPDATE trips SET shape=? WHERE id=?',(key,trip))
    return repaired
