"""Snapshot acceptance cases for reciprocal passes and split-route order changes."""
from datetime import date
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'build/app'))
from snapshot_case import case_day
from train_relations import relations, timetable


class TrainRelationsTest(unittest.TestCase):
    day = case_day()

    def view(self, number, day=None):
        runs, calendar, _ = timetable()
        use_day = day or self.day
        ordinal = date.fromisoformat(use_day).toordinal()
        cands = [i for i, row in runs.items() if row[0] == number]
        trip = next((i for i in cands if ordinal in calendar.get(runs[i][1], ())), cands[0])
        return relations(trip, use_day)

    def pair(self, number, other, day=None):
        runs, calendar, _ = timetable()
        use_day = day
        if use_day is None:
            common = set()
            for row in runs.values():
                if row[0] != number:
                    continue
                s1 = calendar.get(row[1], set())
                for row2 in runs.values():
                    if row2[0] == other:
                        common |= s1 & calendar.get(row2[1], set())
            use_day = date.fromordinal(max(common)).isoformat() if common else self.day
        view = self.view(number, use_day)
        idx, peer = next((i, p) for i, p in enumerate(view['peers'])
                         if p['number'] == other and p['offset'] == 0)
        return peer, [e for e in view['events'] if e['peer'] == idx]

    def test_jingguang_headways(self):
        peer, _ = self.pair('G1', 'G7')
        gaps = {name: (arr, dep) for name, _, arr, _, dep in peer['gaps']}
        self.assertIn('北京西', gaps)
        self.assertIn('石家庄', gaps)
        self.assertIn('郑州东', gaps)
        self.assertGreater(gaps['北京西'][1], 0)
        self.assertGreater(gaps['石家庄'][0], 0)
        self.assertGreater(gaps['郑州东'][0], 0)

    def test_humen_reciprocal_overtaking_event(self):
        _, (forward,) = self.pair('G386', 'G396')
        _, (reverse,) = self.pair('G396', 'G386')
        self.assertTrue(forward['fast'])
        self.assertFalse(reverse['fast'])
        self.assertEqual(forward['pass'], reverse['pass'])
        site, at, arrival, departure = forward['pass']
        self.assertEqual(site, '虎门')
        self.assertLess(arrival, at)
        self.assertLess(at, departure)

    def test_divergent_geometry(self):
        for train, other in [('G1441', 'G2371'), ('G2371', 'G1441')]:
            _, (event,) = self.pair(train, other)
            self.assertEqual((event['up'], event['down']), ('成都东', '重庆西'))
            self.assertNotIn('pass', event)


if __name__ == '__main__':
    unittest.main()
