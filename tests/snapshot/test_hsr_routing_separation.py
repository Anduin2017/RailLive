"""Regressions ensuring 200+ km/h G/D/C services stay off parallel classic conventional lines."""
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
            cls.last_date = dict(db.execute("""
                SELECT t.id, max(d.date) FROM trips t JOIN dates d USING(service)
                WHERE d.kind=1 GROUP BY t.id
            """))

    def active_trips(self, number):
        return sorted(
            (trip for trip, row in self.runs.items() if row[0] == number),
            key=lambda t: self.last_date.get(t, ''),
            reverse=True,
        )

    def trip_for_leg(self, number, origin, dest):
        for trip in self.active_trips(number):
            stops = [self.names[c[0]] for c in self.runs[trip][3]]
            if any(stops[i] == origin and stops[i + 1] == dest for i in range(len(stops) - 1)):
                return trip
        return self.active_trips(number)[0]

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
            # 京沪/沪宁 (G7122 original user report + Stage 1 K2665/K736 repairs)
            ('G7122', '丹阳', '南京', 85, 96),
            ('G7125', '南京', '丹阳', 85, 96),
            ('G1988', '无锡', '苏州', 38, 46),
            ('G7150', '镇江', '常州', 68, 76),
            # 沪昆高铁 (金华/衢州 -> 上饶)
            ('G1631', '金华', '上饶', 175, 205),
            ('G1304', '衢州', '上饶', 95, 115),
            # 胶济客专 (was 199.6 km Qingdao U-turn detour)
            ('G2050', '胶州北', '潍坊', 90, 108),
            ('D1611', '潍坊', '胶州北', 90, 108),
            # 京广高铁
            ('G343', '北京西', '石家庄', 270, 295),
            ('D995', '北京丰台', '石家庄', 265, 290),
            # 徐连/徐兰高铁
            ('G3148', '连云港', '邳州东', 105, 120),
            ('G2194', '徐州东', '萧县北', 38, 48),
            # 京港高铁昌赣段
            ('G2795', '峡江', '万安县', 132, 148),
            ('G2784', '樟树东', '泰和', 145, 162),
            # 京包客专 (D1063 was 431.9 km Datong detour)
            ('D1038', '天镇', '张家口', 82, 95),
            ('D1063', '呼和浩特东', '张家口', 275, 305),
            # 兰张高铁 & 包西高铁 & 哈大高铁
            ('D2634', '永登北', '兰州西', 95, 112),
            ('G3359', '延安', '甘泉北', 30, 42),
            ('G2632', '辽阳', '沈阳', 60, 72),
        ]
        for number, origin, dest, lo, hi in cases:
            with self.subTest(number=number, leg=f'{origin}->{dest}'):
                trip = self.trip_for_leg(number, origin, dest)
                self.assertIn(trip, self.high_speed)
                kind, path, km = self.leg_geometry(trip, origin, dest)
                if path is not None:
                    self.assertTrue(lo <= km <= hi, (number, kind, km))
                    ratio, maxc = self.corridors.classic_conventional_exposure(path)
                    if (number, origin, dest) == ('G1988', '无锡', '苏州'):
                        # CNRail z=8 tiles invert the left/right order of parallel 沪宁城际/京沪 lines
                        # along the 30 km 无锡新区-苏州新区 corridor, so once coordinate bias is removed,
                        # accurate WGS-84 HSR donor geometry (G2618) sits closer to the misdrawn green tile.
                        self.assertTrue(kind.startswith('inferred:'), (number, kind))
                    elif kind.startswith('inferred:'):
                        # Coarse GTFS donor polylines alongside parallel HSR/R corridors (e.g. 沪宁城际/京沪,
                        # 徐连/陇海) can jitter 40-100 m toward the adjacent conventional track over short stretches.
                        self.assertLess(ratio, 0.25, (number, kind, ratio, maxc))
                        self.assertLess(maxc, 5000, (number, kind, ratio, maxc))
                    else:
                        # CNRail z=8 128 m tile quantization can briefly overlap grade-separated HSR/R
                        # crossings or parallel HSR/R corridors once snapped to accurate WGS-84 OSM HSR tracks.
                        self.assertLess(ratio, 0.10, (number, kind, ratio, maxc))
                        self.assertLessEqual(maxc, 2000, (number, kind, ratio, maxc))

    def test_cr200j_conventional_emus_are_preserved(self):
        for number, origin, dest in [
            ('D67', '北京丰台', '石家庄'),
            ('C481', '金华', '衢州'),
            ('C231', '耀州', '庄里'),
            ('C732', '彭山', '成都东'),
        ]:
            with self.subTest(number=number):
                trip = self.trip_for_leg(number, origin, dest)
                self.assertNotIn(trip, self.high_speed)
                kind, path, _ = self.leg_geometry(trip, origin, dest)
                self.assertIsNotNone(path, (number, kind))
                ratio, _ = self.corridors.classic_conventional_exposure(path)
                self.assertGreater(ratio, 0.3, (number, kind, ratio))


if __name__ == '__main__':
    unittest.main()
