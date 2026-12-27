"""Pure unit tests for China Railway train-class prefixes and timetable transitions."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'backend'))

import train_classes as tc


class TrainClassesUnitTest(unittest.TestCase):
    def test_compact_date_normalization(self):
        self.assertEqual(tc.compact_date('2026-12-28'), '20261228')
        self.assertEqual(tc.compact_date('20261125'), '20261125')
        self.assertEqual(tc.compact_date(''), '')
        self.assertEqual(tc.compact_date(None), '')

    def test_conventional_prefix_transition(self):
        pre = tc.conventional_prefixes('20261124')
        post = tc.conventional_prefixes('20261125')
        self.assertIn('K', pre)
        self.assertIn('T', pre)
        self.assertIn('Z', pre)
        self.assertIn('0', pre)
        self.assertEqual(post, frozenset('ZNV'))

    def test_emu_and_fast_prefix_transition(self):
        for pre_day in ('', '20261102', '2026-12-27'):
            self.assertEqual(tc.emu_prefixes(pre_day), frozenset('GDC'))
            self.assertEqual(tc.fast_prefixes(pre_day), frozenset('GDCS'))
            self.assertTrue(tc.is_fast_train_number('G1', pre_day))
            self.assertTrue(tc.is_fast_train_number('D101', pre_day))
            self.assertTrue(tc.is_fast_train_number('C2001', pre_day))
            self.assertFalse(tc.is_fast_train_number('T712', pre_day))
            self.assertFalse(tc.is_fast_train_number('K7933', pre_day))
            self.assertFalse(tc.is_fast_train_number('Z16', pre_day))

        for post_day in ('20261228', '2026-12-28', '20270115'):
            self.assertEqual(tc.emu_prefixes(post_day), frozenset('GTKDC'))
            self.assertEqual(tc.fast_prefixes(post_day), frozenset('GTKDCS'))
            self.assertTrue(tc.is_fast_train_number('T712', post_day))
            self.assertTrue(tc.is_fast_train_number('K7933', post_day))
            self.assertTrue(tc.is_emu_train_number('t10', post_day))
            self.assertFalse(tc.is_fast_train_number('Z16', post_day))
            self.assertFalse(tc.is_fast_train_number('N4', post_day))
            self.assertFalse(tc.is_fast_train_number('V866', post_day))

    def test_normalize_and_classify_train_tier(self):
        self.assertEqual(tc.normalize_train_tier('hsr'), 'hsr_strict')
        self.assertEqual(tc.normalize_train_tier('hsr_strict'), 'hsr_strict')
        self.assertEqual(tc.normalize_train_tier('mixed_emu'), 'mixed_emu')
        self.assertEqual(tc.normalize_train_tier('conv'), 'conv')
        self.assertEqual(tc.normalize_train_tier('unknown'), 'conv')

        high_speed = {'G1', 'T712_post', 'K7933_post', 'D301'}
        ordinary = {'T18_pre', 'K5131_pre', 'Z16', 'N4', 'V101'}
        self.assertEqual(tc.classify_train_tier('G1', 'G1', high_speed, ordinary, '20261102'), 'hsr_strict')
        self.assertEqual(tc.classify_train_tier('T712_post', 'T712', high_speed, ordinary, '20261228'), 'hsr_strict')
        self.assertEqual(tc.classify_train_tier('K7933_post', 'K7933', high_speed, ordinary, '20261228'), 'hsr_strict')
        self.assertEqual(tc.classify_train_tier('T18_pre', 'T18', high_speed, ordinary, '20261102'), 'conv')
        self.assertEqual(tc.classify_train_tier('D_cr200j', 'D1', high_speed, ordinary, '20261102'), 'mixed_emu')
        self.assertEqual(tc.classify_train_tier('S201', 'S201', high_speed, ordinary, '20261102'), 'mixed_emu')
        self.assertEqual(tc.classify_train_tier('unlisted_T', 'T88', set(), set(), '20261228'), 'hsr_strict')
        self.assertEqual(tc.classify_train_tier('unlisted_T_pre', 'T88', set(), set(), '20261227'), 'conv')

    def test_plausible_leg_average_kmh_tiers(self):
        # EMU services stay high; loco-hauled conventional classes enforce physical ceilings to reject 2x detours.
        self.assertEqual(tc.plausible_leg_average_kmh('G1211', '20261228'), 350.0)
        self.assertEqual(tc.plausible_leg_average_kmh('T1', '20261228'), 350.0)
        self.assertEqual(tc.plausible_leg_average_kmh('K5', '20261228'), 350.0)
        self.assertEqual(tc.plausible_leg_average_kmh('Z104', '20261228', is_ordinary=True), 150.0)
        self.assertEqual(tc.plausible_leg_average_kmh('N242', '20261228', is_ordinary=True), 150.0)
        self.assertEqual(tc.plausible_leg_average_kmh('T18', '20261120', is_ordinary=True), 150.0)
        self.assertEqual(tc.plausible_leg_average_kmh('V644', '20261228', is_ordinary=True), 132.0)
        self.assertEqual(tc.plausible_leg_average_kmh('K5', '20261120', is_ordinary=True), 132.0)
        self.assertEqual(tc.plausible_leg_average_kmh('6001', '20261120', is_ordinary=True), 132.0)

    def test_trip_first_days_handles_present_and_absent_dates_table(self):
        with closing(sqlite3.connect(':memory:')) as empty_db:
            self.assertEqual(tc.trip_first_days(empty_db), {})

        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript("""
                CREATE TABLE trips(id TEXT, service TEXT);
                CREATE TABLE dates(service TEXT, date TEXT, kind INTEGER);
                INSERT INTO trips VALUES ('t1', 's1'), ('t2', 's2');
                INSERT INTO dates VALUES ('s1', '20261228', 1), ('s1', '20261229', 1), ('s1', '20261227', 2);
                INSERT INTO dates VALUES ('s2', '20261125', 1);
            """)
            self.assertEqual(tc.trip_first_days(db), {'t1': '20261228', 't2': '20261125'})


if __name__ == '__main__':
    unittest.main()
