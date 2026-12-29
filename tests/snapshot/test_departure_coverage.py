"""Audit every scheduled departure against the two layers used by the map."""
from bisect import bisect_left, bisect_right
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'build/app'))
from departure_paths import geographic, metres
from region_live import (
    DAY,
    INDEX,
    WINDOW,
    indexed_profile,
    region_window,
    station_locations,
    timetable,
    trip_display,
    unpack,
)
from snapshot_case import case_day
from train_relations import shape_path


class DepartureCoverageTest(unittest.TestCase):
    def test_every_departure(self):
        locations = station_locations()
        with closing(sqlite3.connect(INDEX)) as db:
            primary = {(trip, bucket, offset): (w, s, e, n) for bucket, trip, offset, w, s, e, n in db.execute('SELECT * FROM windows')}
            display = {(trip, seq, bucket, offset): (w, s, e, n) for bucket, offset, trip, seq, w, s, e, n in db.execute('SELECT * FROM display_windows')}
            legs = {(trip, seq): (start, end, kind, unpack(blob)) for trip, seq, start, end, kind, blob in db.execute('SELECT * FROM display_legs')}
        self.assertFalse({leg[2] for leg in legs.values()} & {'站间示意', '站序示意'})
        for trip, (num, _, shape, calls) in timetable()[0].items():
            curve, times, _ = indexed_profile(trip) if shape else ([], [], [])
            for seq, ((code, _, departure), (_, arrival, next_dep)) in enumerate(zip(calls, calls[1:])):
                end = min(arrival, next_dep) if seq + 2 < len(calls) else arrival
                mapped, gtfs = locations[code]
                valid_pts = []
                if mapped:
                    valid_pts.append(geographic(mapped))
                if gtfs:
                    valid_pts.append(gtfs)
                leg = legs.get((trip, seq))
                for t in range(departure // WINDOW * WINDOW, end, WINDOW):
                    bucket, offset = t % DAY, t // DAY
                    box = display.get((trip, seq, bucket, offset)) if leg else primary.get((trip, bucket, offset))
                    self.assertIsNotNone(box, (num, seq, t))
                    if t <= departure:
                        w, s, e, n = box
                        # Display legs anchor on mapped/gtfs endpoint; primary GTFS shapes follow
                        # true OSM/GTFS coordinates even when legacy CNRail POIs are shifted (e.g. SXX).
                        check_pts = valid_pts[:1] if leg else valid_pts
                        self.assertTrue(
                            any(w - .04 <= lon <= e + .04 and s - .025 <= lat <= n + .025 for lon, lat in check_pts),
                            (num, seq, box, check_pts),
                        )
                if leg:
                    self.assertEqual((departure, end), leg[:2], (num, seq))
                    self.assertGreater(leg[3][-1][0], 0, (num, seq))
                    self.assertTrue(all(a[0] < b[0] for a, b in zip(leg[3], leg[3][1:])), (num, seq))
                else:
                    a, b = bisect_right(times, departure) - 1, bisect_left(times, end)
                    self.assertEqual(curve[a][0], departure, (num, seq))
                    self.assertTrue(all(v is not None for _, v in curve[a:b + 1]), (num, seq))
                    self.assertGreater(curve[b][1], curve[a][1], (num, seq))
                    if end - departure >= 60 and curve[b][1] - curve[a][1] >= 1000:
                        self.assertTrue(
                            any(curve[a][1] < v < curve[b][1] for _, v in curve[a + 1:b]),
                            (num, seq, 'no movement between scheduled stops'),
                        )

    def test_every_qiongzhou_crossing_uses_both_rail_ports(self):
        checked = set()
        south = (110.149805, 20.039405)
        north = (110.124136, 20.227533)
        for trip, (number, _, shape, calls) in timetable()[0].items():
            for seq, (a, b) in enumerate(zip(calls, calls[1:])):
                if {a[0], b[0]} not in ({'VUQ', 'XJQ'}, {'VUQ', 'ZWQ'}):
                    continue
                leg = next((row for row in trip_display(trip) if row['seq'] == seq), None)
                if leg is not None:
                    coords = [v[1:] for v in leg['path']]
                else:
                    self.assertTrue(shape, (number, seq))
                    _, coords = shape_path(shape)
                self.assertLess(min(metres(p, south) for p in coords), 2500, number)
                self.assertLess(min(metres(p, north) for p in coords), 2500, number)
                checked.add(number)
        self.assertTrue({'Z112', 'Z114', 'V512'} <= checked, checked)

    def test_new_dec28_lines_use_osm_corridor_fallback_and_appear_in_region_window(self):
        runs = timetable()[0]
        by_num = {row[0]: (trip, row) for trip, row in runs.items()}
        day = case_day()
        for num, min_km, max_km in [
            ('K6608', 85.0, 105.0),   # 石衡沧港城际 黄骅港 -> 沧州西
            ('T6991', 155.0, 185.0),  # 济滨高铁 济南 -> 滨州
            ('T5901', 260.0, 300.0),  # 南玉岑城际 南宁东 -> 岑溪东
        ]:
            with self.subTest(number=num):
                trip, (_, _, _, calls) = by_num[num]
                legs = trip_display(trip)
                self.assertEqual(len(legs), len(calls) - 1, num)
                total_km = sum(leg['path'][-1][0] for leg in legs) / 1000.0
                self.assertTrue(min_km <= total_km <= max_km, (num, total_km))
                first_leg = legs[0]
                mid = first_leg['path'][len(first_leg['path']) // 2]
                _, x, y = mid
                mid_t = (first_leg['start'] + first_leg['end']) // 2
                region = region_window(dict(
                    day=[day],
                    start=[str((mid_t % DAY) // WINDOW * WINDOW)],
                    box=[f'{x - .25},{y - .25},{x + .25},{y + .25}'],
                ))
                self.assertTrue(any(row['id'] == trip for row in region['display']), (num, trip))

    def test_overnight_conventional_display_window(self):
        runs = timetable()[0]
        trip = next(t for t, r in runs.items() if r[0] == 'Z112')
        overnight_leg = next(leg for leg in trip_display(trip) if leg['start'] >= DAY)
        path = overnight_leg['path']
        _, x, y = path[len(path) // 2]
        mid_t = (overnight_leg['start'] + overnight_leg['end']) // 2
        offset_days = mid_t // DAY
        start_day = date.fromisoformat(case_day())
        query_day = (start_day + timedelta(days=offset_days)).isoformat()
        region = region_window(dict(
            day=[query_day],
            start=[str((mid_t % DAY) // WINDOW * WINDOW)],
            box=[f'{x - .3},{y - .3},{x + .3},{y + .3}'],
        ))
        run = next(row for row in region['display'] if row['id'] == trip)
        self.assertEqual(run['day'], start_day.isoformat())
        self.assertEqual(run['length'], path[-1][0])

    def test_projected_stations_on_simplified_map(self):
        from departure_paths import SegmentNetwork
        bend = (120.05, 40)
        network = SegmentNetwork([[(120, 40), bend, (120.05, 40.06)],
                                  [(120.02, 39.95), (120.02, 40.06)]])
        start, end = (120.025, 40.0001), (120.0501, 40.035)
        path = network.projected_route(start, end)
        self.assertIn(bend, path)
        self.assertEqual((start, end), (path[0], path[-1]))
        self.assertIsNone(network.projected_route(start, (120.02, 40.04)))
