"""Check real station visits and false excursions in the effective offline routes."""
from contextlib import closing
import gzip
import json
from pathlib import Path
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'build/app'))
from corridor_paths import CorridorNetwork
from departure_paths import geographic
from line_live import indexed_profile
from region_live import station_locations, trip_display
from shape_excursions import (
    cumulative,
    find_hairpin_excursion,
    prune_hairpin_excursions,
    repair_shapes,
    simplify_leg,
    station_hits,
)
from train_relations import timetable


class RouteExcursionTest(unittest.TestCase):
    def test_conventional_overnight_corridors(self):
        locations = station_locations()
        runs = timetable()[0]
        by_num = {r[0]: (t, r[3]) for t, r in runs.items()}
        for number, lo, hi, checkpoints in [
            ('V767', 450, 500, ['ALN', 'SZN']),
            ('V768', 450, 500, ['SZN', 'ALN']),
        ]:
            with self.subTest(number=number):
                trip, calls = by_num[number]
                leg = max(trip_display(trip), key=lambda row: row['path'][-1][0])
                distances = [row[0] for row in leg['path']]
                path = [row[1:] for row in leg['path']]
                self.assertTrue(lo * 1000 < distances[-1] < hi * 1000, (number, distances[-1]))
                previous = 0
                for code in checkpoints:
                    mapped, gtfs = locations[code]
                    position = geographic(mapped) if mapped else gtfs
                    visits = [at for _, at, _, _ in station_hits(position, path, distances, 750) if at > previous]
                    self.assertTrue(visits, code)
                    previous = min(visits)

    def test_conflicting_peer_corridors(self):
        from types import SimpleNamespace
        from departure_paths import TimetableCorridors
        path = [(110 + i * .1, 30.) for i in range(11)]
        locations = {'a': (None, path[2]), 'b': (None, path[8]), 'c': (None, (110.5, 30.4))}
        routes = TimetableCorridors({}, set(), {}, SimpleNamespace(locations=locations), None)
        self.assertEqual(routes.station_evidence([('a', 'b')], path), (True, False))
        self.assertEqual(routes.station_evidence([('a', 'b'), ('c',)], path), (True, True))
        self.assertEqual(routes.station_evidence([('b', 'a')], path), (False, True))

    def test_shanghai_nanjing_conventional_service_stays_on_its_own_line(self):
        from osm_route_tracks import load_shape_route
        runs = timetable()[0]
        trip = next(t for t, r in runs.items() if r[0] == 'Z178')
        stops = [s for s, _, _ in runs[trip][3]]
        legs = {leg['seq']: leg for leg in trip_display(trip)}
        routed = load_shape_route(f'inferred:{trip}')
        rail = CorridorNetwork()
        for pair, expected in [(('NJH', 'ZJH'), 64000), (('CZH', 'WXH'), 39000)]:
            seq = next(i for i in range(len(stops) - 1) if (stops[i], stops[i + 1]) == pair)
            with self.subTest(pair=pair, seq=seq):
                if seq in legs:
                    pts = [pt[1:] for pt in legs[seq]['path']]
                    self.assertLess(abs(legs[seq]['path'][-1][0] - expected), 2500)
                else:
                    self.assertIsNotNone(routed)
                    ds, coords, _, inferred_legs, _, _ = routed
                    a, b = inferred_legs[seq]
                    self.assertLess(abs((ds[b] - ds[a]) - expected), 2500)
                    pts = coords[a:b + 1]
                self.assertFalse(rail.follows_parallel_high_speed(pts, '京沪线'))

    def test_cross_line_route_requires_mapped_connections(self):
        a, b, c, d = (115, 35), (115.01, 35), (115.02, 35), (115.03, 35)
        net = CorridorNetwork.__new__(CorridorNetwork)
        start, middle, end = ('A线', 'R'), ('B线', 'R'), ('C线', 'R')
        net.tags = {(a, b): {start}, (b, c): {middle}, (c, d): {end}}
        self.assertFalse(net.station_line_support([a, b, c, d], ['A线'], ['C线']))
        self.assertTrue(net.connected_station_route([a, b, c, d], ['A线'], ['C线']))
        del net.tags[b, c]
        self.assertFalse(net.connected_station_route([a, b, c, d], ['A线'], ['C线']))
        e = (115.01, 35.02)
        net.tags[b, e] = {end}
        self.assertFalse(net.connected_station_route([a, b, e], ['A线'], ['C线']))

    def test_documented_detour_is_kept(self):
        path = [(115, 39), (115.04, 39), (115.04, 39.1), (115.04, 39), (115.10, 39)]
        self.assertIsNone(simplify_leg(path, 1800, 220, [cumulative(path)[-1]]))

    def test_shared_shape_preserves_scheduled_turnback(self):
        a, fork, turnback, b = [(115, 35), (115.04, 35), (115.04, 35.1), (115.12, 35)]
        coords = [a, fork, turnback, fork, b]
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript("""
                CREATE TABLE shapes(id TEXT PRIMARY KEY,path BLOB);
                CREATE TABLE trips(id TEXT PRIMARY KEY,number TEXT,shape TEXT);
                CREATE TABLE times(trip TEXT,seq INTEGER,station TEXT,arrival TEXT,departure TEXT);
                CREATE TABLE stops(id TEXT PRIMARY KEY,lon REAL,lat REAL);
                CREATE TABLE line_stations(line TEXT,code TEXT,mileage TEXT);
                INSERT INTO trips VALUES ('direct','G1','shared'),('stopping','G2','shared');
                INSERT INTO line_stations VALUES ('main','A','0 km'),('main','B','11 km');
            """)
            db.execute('INSERT INTO shapes VALUES (?,?)', ('shared', gzip.compress(json.dumps(coords).encode())))
            db.executemany('INSERT INTO stops VALUES (?,?,?)', [('A', *a), ('X', *turnback), ('B', *b)])
            for trip, visits in [('direct', [('A', '08:00:00'), ('B', '08:08:00')]),
                                 ('stopping', [('A', '08:00:00'), ('X', '08:20:00'), ('B', '08:40:00')])]:
                db.executemany('INSERT INTO times VALUES (?,?,?,?,?)',
                               [(trip, i, code, t, t) for i, (code, t) in enumerate(visits)])
            self.assertEqual(repair_shapes(db), 1)
            paths = {trip: json.loads(gzip.decompress(blob)) for trip, blob in db.execute(
                'SELECT trips.id,path FROM trips JOIN shapes ON shape=shapes.id')}
            self.assertEqual(paths['stopping'], list(map(list, coords)))
            self.assertEqual(paths['direct'], list(map(list, [a, fork, b])))

    def test_hairpin_detector_catches_all_three_patterns_and_preserves_smooth_curves(self):
        import math
        lat = 38.05
        m_lon = 111320.0 * math.cos(math.radians(lat))
        m_lat = 111320.0

        mid_spike = (
            [(114.46 + (i * 500.0) / m_lon, lat) for i in range(7)]
            + [(114.46 + 3000.0 / m_lon, lat - (i * 500.0) / m_lat) for i in range(1, 14)]
            + [(114.46 + 3200.0 / m_lon, lat - 6500.0 / m_lat + (i * 500.0) / m_lat) for i in range(14)]
            + [(114.46 + (3200.0 + i * 500.0) / m_lon, lat) for i in range(1, 15)]
        )
        hp = find_hairpin_excursion(mid_spike)
        self.assertIsNotNone(hp)
        self.assertEqual(hp['kind'], 'mid_spike')
        self.assertGreaterEqual(hp['arm_m'], 5500.0)
        cleaned, removed = prune_hairpin_excursions(mid_spike)
        self.assertGreaterEqual(removed, 11000.0)
        self.assertIsNone(find_hairpin_excursion(cleaned))
        self.assertLess(cumulative(cleaned)[-1], 11500.0)

        start_bt = (
            [(114.00 + (i * 500.0) / m_lon, lat) for i in range(7)]
            + [(114.00 + (3000.0 - i * 500.0) / m_lon, lat + 40.0 / m_lat) for i in range(1, 7)]
            + [(114.00, lat - (i * 500.0) / m_lat) for i in range(1, 15)]
        )
        hp_bt = find_hairpin_excursion(start_bt)
        self.assertIsNotNone(hp_bt)
        self.assertEqual(hp_bt['kind'], 'start_backtrack')
        cleaned_bt, removed_bt = prune_hairpin_excursions(start_bt)
        self.assertGreaterEqual(removed_bt, 5000.0)
        self.assertIsNone(find_hairpin_excursion(cleaned_bt))
        self.assertLess(cumulative(cleaned_bt)[-1], 8000.0)

        end_os = (
            [(115.50 + (i * 500.0) / m_lon, lat) for i in range(15)]
            + [(115.50 + (7000.0 - i * 500.0) / m_lon, lat + 10.0 / m_lat) for i in range(1, 5)]
        )
        hp_os = find_hairpin_excursion(end_os)
        self.assertIsNotNone(hp_os)
        self.assertEqual(hp_os['kind'], 'end_overshoot')
        cleaned_os, removed_os = prune_hairpin_excursions(end_os)
        self.assertGreaterEqual(removed_os, 3500.0)
        self.assertIsNone(find_hairpin_excursion(cleaned_os))
        self.assertLess(cumulative(cleaned_os)[-1], 5600.0)

        r = 300.0
        spiral = [(103.00 + (i * 100.0) / m_lon, lat) for i in range(21)]
        cx = 103.00 + 2000.0 / m_lon
        cy = lat + r / m_lat
        for step in range(1, 20):
            theta = -math.pi / 2.0 + math.pi * (step / 20.0)
            spiral.append((cx + (r * math.cos(theta)) / m_lon, cy + (r * math.sin(theta)) / m_lat))
        spiral += [(103.00 + (2000.0 - i * 100.0) / m_lon, lat + (2.0 * r) / m_lat) for i in range(21)]
        self.assertIsNone(find_hairpin_excursion(spiral))

    def test_shijiazhuang_g1_anchors_are_monotonic(self):
        runs = timetable()[0]
        trip = next(t for t, r in runs.items() if r[0] == 'G1')
        anchors = indexed_profile(trip)[2]
        self.assertTrue(all(a is not None for a in anchors))
        self.assertTrue(all(b > a for a, b in zip(anchors, anchors[1:])))
