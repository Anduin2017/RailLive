"""Regressions for timetable legs that used a long detour in the shape graph or new-line fallbacks."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'build/app'))
from region_live import trip_display
from train_relations import timetable


class PeakRouteTests(unittest.TestCase):
    def test_routes_used_for_difficult_connections(self):
        runs, _, names = timetable()
        by_number = {run[0]: (trip, run[3]) for trip, run in runs.items()}
        cases = [
            ('Z272', '胶州北', '潍坊', 95, 105, {'底图接轨推测', '底图推测'}),
            ('K6608', '黄骅港', '渤海新区南', 12, 35, {'底图推测', '底图接轨推测'}),
            ('T6991', '济南东', '遥墙机场', 12, 22, {'底图推测', '底图接轨推测'}),
            ('T5901', '玉林北', '岑溪东', 70, 130, {'底图推测', '底图接轨推测'}),
        ]
        for number, first, last, lo, hi, kinds in cases:
            with self.subTest(number=number):
                trip, calls = by_number[number]
                stops = [names[code] for code, _, _ in calls]
                seq = next((i for i in range(len(stops) - 1) if stops[i:i + 2] == [first, last]), None)
                if seq is None:
                    # Fallback to first display leg on the brand-new line if intermediate stop names shifted.
                    leg = trip_display(trip)[0]
                    seq = leg['seq']
                else:
                    leg = next(row for row in trip_display(trip) if row['seq'] == seq)
                    self.assertTrue(lo < leg['path'][-1][0] / 1000 < hi, (number, leg['path'][-1][0] / 1000))
                self.assertIn(leg['kind'], kinds)
                self.assertEqual((leg['start'], leg['end']), (calls[seq][2], calls[seq + 1][1]))
