"""Compile the application's read-only detail views into portable CDN records."""
import atexit
from contextlib import closing
from datetime import date
from functools import lru_cache
import gzip
import hashlib
import json
import os
from pathlib import Path
import sqlite3

from server import (DB, GRAPH, Handler, RAIL_SELECTION, LINE_FACTS, CNRAIL_LINES,
                    TRIP_SUMMARY, annotate_position, query_catalog, trip_numbers_map)
from train_relations import TRACKS, overview, timetable
from region_live import trip_display
from station_statistics import station_line_attribution


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()


def _encode_vlq(value):
    value = ~(value << 1) if value < 0 else (value << 1)
    out = []
    while value >= 0x20:
        out.append(chr((0x20 | (value & 0x1F)) + 63))
        value >>= 5
    out.append(chr(value + 63))
    return ''.join(out)


def _encode_polyline6(coords):
    """Lossless microdegree (1e-6 deg) Google polyline encoder when all vertices are 6dp exact."""
    if not coords:
        return None
    px = py = 0
    out = []
    for x, y in coords:
        ix = round(x * 1_000_000)
        iy = round(y * 1_000_000)
        if ix / 1_000_000 != x or iy / 1_000_000 != y:
            return None
        out.append(_encode_vlq(ix - px))
        out.append(_encode_vlq(iy - py))
        px, py = ix, iy
    return ''.join(out)


def _encode_path_polyline6(path):
    """Lossless (cm, 1e-6 lon, 1e-6 lat) encoder for display leg paths."""
    if not path:
        return None
    pd = px = py = 0
    out = []
    for d, x, y in path:
        id_ = round(d * 100)
        ix = round(x * 1_000_000)
        iy = round(y * 1_000_000)
        if id_ / 100 != d or ix / 1_000_000 != x or iy / 1_000_000 != y:
            return None
        out.append(_encode_vlq(id_ - pd))
        out.append(_encode_vlq(ix - px))
        out.append(_encode_vlq(iy - py))
        pd, px, py = id_, ix, iy
    return ''.join(out)


def all_motion_lines(db):
    """Build the deduplicated railway mileage-axis table shared by all static trip records."""
    import re
    rows = db.execute("""
        SELECT l.line,l.position,l.name,l.code,l.mileage,s.lon,s.lat FROM line_stations l
        LEFT JOIN stops s ON s.id=l.code AND s.name=l.name
        ORDER BY l.line,l.position
    """)
    groups = {}
    for row in rows:
        groups.setdefault(row["line"], []).append(row)
    table = {}
    unit = r"(\d+)\s*(?:km/h|公里/小时)"
    for name, stations in groups.items():
        feature = GRAPH.features.get(GRAPH.eid_for.get(name), {})
        speed = LINE_FACTS.get(name, {}).get("designSpeed") or feature.get("design_speed") or ""
        uniform = re.fullmatch(unit, speed)
        positions = {}
        for station in stations:
            positions.setdefault(station["name"], []).append(station["position"])
        ranges = []
        for first, last, value in re.findall(r"（([^（）]+?)至([^（）]+?)）\s*" + unit, speed):
            a, b = positions.get(first, []), positions.get(last, [])
            if len(a) == len(b) == 1:
                ranges.append([min(a[0], b[0]), max(a[0], b[0]), int(value)])
        points = []
        for station in stations:
            if GRAPH.coordinate_quality.get(station["code"]) != "reference" or station["lon"] is None or station["lat"] is None:
                continue
            km = re.fullmatch(r"([0-9]+(?:[.][0-9]+)?)\s*km", (station["mileage"] or "").replace(",", ""))
            if km:
                points.append([station["lon"], station["lat"], float(km[1]), station["position"]])
        if len(points) >= 2:
            table[name] = dict(name=name, speed=int(uniform[1]) if uniform else None, ranges=ranges, points=points)
    return table


def compact_trip(trip):
    if not trip:
        return trip
    out = dict(trip)
    if out.get('geometry'):
        encoded = _encode_polyline6(out['geometry'])
        if encoded is not None:
            del out['geometry']
            out['geometryPolyline6'] = encoded
    if out.get('motionLines'):
        out['motionLineNames'] = [line['name'] for line in out['motionLines']]
        del out['motionLines']
    return out


def compact_display(legs):
    if not legs:
        return legs
    out = []
    for leg in legs:
        encoded = _encode_path_polyline6(leg.get('path'))
        if encoded is None:
            out.append(leg)
        else:
            item = dict(leg)
            del item['path']
            item['pathPolyline6'] = encoded
            out.append(item)
    return out


@lru_cache(maxsize=1)
def connection():
    db = sqlite3.connect(DB.as_uri() + '?mode=ro', uri=True)
    db.row_factory = sqlite3.Row
    atexit.register(db.close)
    return db


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode(value))


def blob(folder, value):
    raw = encode(value)
    key = hashlib.sha256(raw).hexdigest()
    path = folder / 'objects' / key[:2] / (key[2:] + '.gz')
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix('.' + str(os.getpid()) + '.tmp')
        temp.write_bytes(gzip.compress(raw, compresslevel=6, mtime=0))
        temp.replace(path)
    return key


def query(path, params=None):
    return Handler.query(connection(), '/api/' + path, params or {})


def catalogs():
    result = {}
    for kind in ('lines', 'stations', 'trains'):
        first = query_catalog(kind, {})
        rows = first['rows'][:]
        for i in range(2, first['pages'] + 1):
            rows.extend(query_catalog(kind, {'page': [str(i)]})['rows'])
        result[kind] = sorted(rows, key=lambda row: (row['name'], row['id']))
    return result


def inventory(folder):
    db = connection()
    catalog = catalogs()
    records = {}
    for kind, rows in catalog.items():
        records['catalog/' + kind] = blob(folder, rows)
    stops = []
    for row in db.execute('SELECT * FROM stops'):
        stop = dict(row)
        annotate_position(stop, stop['id'])
        stops.append(stop)
    multi_numbers = trip_numbers_map(db)
    search_trains = []
    for row in db.execute(TRIP_SUMMARY + ' ORDER BY t.id'):
        item = dict(row)
        if item['id'] in multi_numbers:
            item['numbers'] = multi_numbers[item['id']]
        search_trains.append(item)
    records['search-trains'] = blob(folder, search_trains)
    records['search-stations'] = blob(folder, stops + GRAPH.searchable)
    records['info'] = blob(folder, query('info'))
    records['motion-lines'] = blob(folder, all_motion_lines(db))
    runs, calendar, _ = timetable()
    records['services'] = blob(folder, {
        'trips': {t: r[1] for t, r in runs.items()},
        'days': {s: sorted(date.fromordinal(d).isoformat() for d in days) for s, days in calendar.items()},
    })
    for kind, source in [('feature', GRAPH.feature_records), ('poi', GRAPH.raw_pois)]:
        for key, value in source.items():
            write_json(folder / 'source' / kind / (key + '.json'), value)
    write_json(folder / 'source/coverage.json', query('source/coverage'))
    keys = {r['id'] for r in catalog['stations']} | set(GRAPH.pois)
    keys.update(r[0] for r in db.execute('SELECT alias FROM station_aliases'))
    jobs = [('station', key) for key in sorted(keys)]
    names = set(GRAPH.features) | set(GRAPH.eid_for) | set(GRAPH.line_names) | set(LINE_FACTS) | set(CNRAIL_LINES)
    names.update(r['id'] for r in catalog['lines'])
    gtfs = {r[0] for r in db.execute('SELECT DISTINCT line FROM line_stations')}
    jobs.extend(('line', key) for key in sorted(names | gtfs | set(RAIL_SELECTION)))
    jobs.extend(('map-line', key) for key in sorted(RAIL_SELECTION))
    jobs.extend(('gtfs-line', key) for key in sorted(gtfs))
    jobs.extend(('trip', key) for key in sorted(runs, key=lambda t: (runs[t][2], t)))
    return records, jobs


def compile_one(task):
    folder, kind, key = task
    folder = Path(folder)
    def record(kind, value):
        return kind, key, blob(folder, value)
    if kind == 'trip':
        with closing(sqlite3.connect(TRACKS.as_uri() + '?mode=ro', uri=True)) as db:
            peers = overview(db, key, None)
        return [record('trip', compact_trip(query('trip/' + key))),
                record('display', compact_display(trip_display(key))),
                record('relations', peers)]
    if kind == 'station':
        station = query('station/' + key)
        if not station:
            return []
        result = [record(kind, station)]
        if station['id'] == key:
            result.append(record('station-lines', station_line_attribution(connection(), station, GRAPH)))
        return result
    origin = {'line': '', 'map-line': 'map', 'gtfs-line': 'gtfs'}[kind]
    value = query('line/' + key, {'from': [origin]})
    return [record(kind, value)] if value else []
