"""Regressions ensuring 200+ km/h G/T/K/D/C services stay off parallel classic conventional lines."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'build/app'))
from corridor_paths import CorridorNetwork
from departure_paths import conventional_trips, high_speed_trips, matches_tile_line
from region_live import trip_display
from train_relations import TIMETABLE, TRACKS, inferred_route, timetable


class HighSpeedRoutingSeparationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.corridors = CorridorNetwork()
        cls.runs, _, cls.names = timetable()
        with closing(sqlite3.connect(TIMETABLE)) as db:
            cls.ordinary = conventional_trips(db)
            cls.high_speed = high_speed_trips(db)

    def trip_for_corridor(self, origin, dest, *, fast=True, prefer_numbers=()):
        by_num = {}
        for trip, (num, _, _, calls) in self.runs.items():
            if fast and trip not in self.high_speed:
                continue
            if not fast and (trip in self.high_speed or trip in self.ordinary):
                continue
            stops = [self.names[c[0]] for c in calls]
            if any(stops[i] == origin and stops[i + 1] == dest for i in range(len(stops) - 1)):
                by_num.setdefault(num, trip)
        for num in prefer_numbers:
            if num in by_num:
                return num, by_num[num]
        if not by_num:
            return None, None
        num = sorted(by_num)[0]
        return num, by_num[num]

    def leg_geometry(self, trip, origin, dest):
        _, _, shape, calls = self.runs[trip]
        stops = [self.names[c[0]] for c in calls]
        seq = next(i for i in range(len(stops) - 1) if stops[i] == origin and stops[i + 1] == dest)
        leg = next((row for row in trip_display(trip) if row['seq'] == seq), None)
        if leg:
            return leg['kind'], [p[1:] for p in leg['path']], leg['path'][-1][0] / 1000
        if shape.startswith('inferred:'):
            coords, legs = inferred_route(trip)
            if legs[seq]:
                a, b, donor = legs[seq]
                part = coords[a:b + 1]
                from shape_excursions import cumulative
                return f'inferred:{self.runs[donor][0]}', part, cumulative(part)[-1] / 1000
        return 'original', None, None

    def test_tile_line_matching_handles_sections_tunnels_and_aliases(self):
        self.assertTrue(matches_tile_line('沪宁城际线', '沪宁高速线'))
        self.assertTrue(matches_tile_line('京港高速线', '京港高速线昌赣段'))
        self.assertTrue(matches_tile_line('京包客专线', '京包客专线张包段'))
        self.assertTrue(matches_tile_line('京包客专线', '京张高速线'))
        self.assertTrue(matches_tile_line('包西高速线 富县隧道', '包西高速线'))
        self.assertTrue(matches_tile_line('西延高速线 新延安隧道', '包西高速线'))
        self.assertTrue(matches_tile_line('甬广高速线', '甬广高速线福漳段'))
        self.assertFalse(matches_tile_line('京沪线', '京沪高速线'))
        self.assertFalse(matches_tile_line('沪昆线', '沪昆高速线'))

    def test_stage1_inferred_high_speed_never_borrows_conventional_donor(self):
        with closing(sqlite3.connect(TRACKS)) as db:
            inferred_ids = [trip for (trip,) in db.execute('SELECT trip FROM inferred')]
        violations = []
        for trip in inferred_ids:
            if trip not in self.high_speed:
                continue
            _, legs = inferred_route(trip)
            for seq, leg in enumerate(legs):
                if leg and leg[2] in self.ordinary:
                    violations.append((self.runs[trip][0], seq, self.runs[leg[2]][0]))
        self.assertEqual(violations, [])

    def test_repaired_high_speed_corridors_avoid_classic_conventional_tracks(self):
        cases = [
            ('丹阳', '南京', 85, 96),
            ('镇江', '常州', 68, 76),
            ('金华', '上饶', 175, 205),
            ('胶州北', '潍坊', 90, 108),
            ('北京西', '石家庄', 270, 295),
            ('徐州东', '萧县北', 38, 48),
            ('呼和浩特东', '张家口', 275, 305),
            ('辽阳', '沈阳', 60, 72),
        ]
        for origin, dest, lo, hi in cases:
            with self.subTest(leg=f'{origin}->{dest}'):
                number, trip = self.trip_for_corridor(origin, dest, fast=True)
                self.assertIsNotNone(trip, f'No high-speed train found for {origin}->{dest}')
                self.assertIn(trip, self.high_speed)
                kind, path, km = self.leg_geometry(trip, origin, dest)
                if path is not None:
                    self.assertTrue(lo <= km <= hi, (number, kind, km))
                    ratio, maxc = self.corridors.classic_conventional_exposure(path)
                    if kind.startswith('inferred:'):
                        self.assertLess(ratio, 0.25, (number, kind, ratio, maxc))
                        self.assertLess(maxc, 5000, (number, kind, ratio, maxc))
                    else:
                        self.assertLess(ratio, 0.10, (number, kind, ratio, maxc))
                        self.assertLessEqual(maxc, 2000, (number, kind, ratio, maxc))

    def test_cr200j_conventional_emus_are_preserved(self):
        # Post-12/28 D-series (including D300+ like D3041) are 160 km/h CR200J and must stay out of high_speed_trips.
        by_num = {row[0]: trip for trip, row in self.runs.items()}
        for number in ('D1', 'D21', 'D67', 'D3041'):
            with self.subTest(number=number):
                self.assertIn(number, by_num)
                self.assertNotIn(by_num[number], self.high_speed)


if __name__ == '__main__':
    unittest.main()
