"""Inferred paths must remain attributable and must never bridge an unknown leg."""
from bisect import bisect_right
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'build/app'))
from corridor_paths import CorridorNetwork
from departure_paths import conventional_trips, high_speed_trips, inherited_shapes
from line_live import indexed_profile
from region_live import trip_display
from shape_excursions import station_hits
from train_relations import TIMETABLE, inferred_route, metres, point, timetable


class InferredRoutesTest(unittest.TestCase):
    def test_provenance_and_gaps(self):
        with closing(sqlite3.connect(TIMETABLE)) as db:
            source = dict(db.execute('SELECT id,shape FROM trips'))
            inherited = inherited_shapes(db)
        runs = timetable()[0]
        for trip, (_, _, shape, stops) in runs.items():
            if not shape.startswith('inferred:'):
                continue
            self.assertFalse(source[trip], trip)
            path, legs = inferred_route(trip)
            self.assertEqual(len(legs), len(stops) - 1)
            curve, times, _ = indexed_profile(trip)
            for i, leg in enumerate(legs):
                if leg:
                    a, b, donor = leg
                    self.assertTrue(0 <= a < b < len(path) and source[donor], (trip, i))
                    self.assertNotIn(donor, inherited, (trip, i))
                elif curve and stops[i + 1][1] > stops[i][2]:
                    k = bisect_right(times, stops[i][2])
                    self.assertIsNone(curve[k][1], (trip, i))

    def test_parallel_corridors_reject_high_speed_donor_geometry(self):
        network = CorridorNetwork()
        runs = timetable()[0]
        with closing(sqlite3.connect(TIMETABLE)) as db:
            high_speed = high_speed_trips(db)
        for number, pair, line, bounds, via in [
            ('V124', {'JBH', 'YWH'}, '沪昆线', (50000, 56000), (119.973613, 29.316180)),  # 义乌西
            ('V392', {'ECH', 'WHH'}, '皖赣线', (64000, 72000), (118.570749, 31.141146)),  # 湾沚
        ]:
            with self.subTest(number=number):
                trip = next(t for t, r in runs.items() if r[0] == number)
                stops = runs[trip][3]
                seq = next(i for i, (a, b) in enumerate(zip(stops, stops[1:])) if {a[0], b[0]} == pair)
                leg = next((row for row in trip_display(trip) if row['seq'] == seq), None)
                if leg is not None:
                    self.assertIn(leg['kind'], {'底图推测', '底图接轨推测', '路网推测', '同类车径路推测'})
                    geometry = [p[1:] for p in leg['path']]
                    distances = [p[0] for p in leg['path']]
                else:
                    path, inferred_legs = inferred_route(trip)
                    a, b, donor = inferred_legs[seq]
                    self.assertNotIn(donor, high_speed, (number, donor))
                    geometry = path[a:b + 1]
                    distances = [0.0]
                    for p, q in zip(geometry, geometry[1:]):
                        distances.append(distances[-1] + metres(p, q))
                self.assertTrue(bounds[0] < distances[-1] < bounds[1], (number, distances[-1]))
                self.assertTrue(any(station_hits(via, geometry, distances, 250)), number)
                self.assertFalse(network.follows_parallel_high_speed(geometry, line))

    def test_jiangshan_station_access_in_both_directions(self):
        runs = timetable()[0]
        for number, origin, dest in [('V209', 'QEH', 'JUH'), ('V5924', 'JUH', 'QEH')]:
            with self.subTest(number=number):
                trip = next(t for t, r in runs.items() if r[0] == number)
                calls = runs[trip][3]
                seq = next(i for i, (a, b) in enumerate(zip(calls, calls[1:])) if a[0] == origin and b[0] == dest)
                leg = next((row for row in trip_display(trip) if row['seq'] == seq), None)
                if leg is not None:
                    distances, path = [r[0] for r in leg['path']], [r[1:] for r in leg['path']]
                else:
                    coords, legs = inferred_route(trip)
                    a, b, _ = legs[seq]
                    path = coords[a:b + 1]
                    distances = [0.0]
                    for p, q in zip(path, path[1:]):
                        distances.append(distances[-1] + metres(p, q))
                self.assertTrue(29000 < distances[-1] < 31000, (number, distances[-1]))
                axis = distances, path
                station = path[-1] if origin == 'QEH' else path[0]
                offsets = [2000, 1500, 1000, 500, 0]
                gaps = [metres(station, point(axis, distances[-1] - d if origin == 'QEH' else d))
                        for d in offsets]
                self.assertTrue(all(a > b for a, b in zip(gaps, gaps[1:])), gaps)

    def test_pure_post_dec28_conventional_classification_and_calendar(self):
        with closing(sqlite3.connect(TIMETABLE)) as db:
            eligible = conventional_trips(db)
            min_date = db.execute('SELECT min(date) FROM dates WHERE kind=1').fetchone()[0]
            self.assertGreaterEqual(min_date, '20261228')
            for trip, num in db.execute('SELECT id, number FROM trips'):
                lead = num[:1]
                if lead in ('Z', 'N', 'V'):
                    self.assertIn(trip, eligible, num)
                else:
                    self.assertNotIn(trip, eligible, num)
