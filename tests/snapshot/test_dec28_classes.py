"""Verify 2026-12-28 high-speed T (高T) and K (高K) train classification across Python and JS."""
from contextlib import closing
import json
import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / 'build/app'
sys.path.insert(0, str(APP if (APP / 'departure_paths.py').exists() else ROOT / 'backend'))

from departure_paths import (
    conventional_prefixes,
    conventional_trips,
    emu_prefixes,
    fast_prefixes,
    high_speed_trips,
)


def _memory_timetable():
    db = sqlite3.connect(':memory:')
    db.executescript("""
        CREATE TABLE stops(id TEXT, name TEXT, lat REAL, lon REAL);
        CREATE TABLE trips(id TEXT, number TEXT, service TEXT, shape TEXT);
        CREATE TABLE times(trip TEXT, station TEXT, seq INTEGER, arrival TEXT, departure TEXT);
        CREATE TABLE dates(service TEXT, date TEXT, kind INTEGER);
    """)
    db.executemany(
        'INSERT INTO stops VALUES(?,?,?,?)',
        [
            ('BXP', '北京西', 39.8949, 116.3213),
            ('ZZF', '郑州东', 34.7590, 113.7785),
            ('SJP', '石家庄', 38.0110, 114.4840),
        ],
    )
    db.executemany(
        'INSERT INTO dates VALUES(?,?,1)',
        [
            ('S_OLD', '20261120'),
            ('S_NOV', '20261125'),
            ('S_DEC28', '20261228'),
        ],
    )
    db.executemany(
        'INSERT INTO trips VALUES(?,?,?,?)',
        [
            ('old_t1', 'T1', 'S_OLD', ''),
            ('old_k5', 'K5', 'S_OLD', ''),
            ('nov_z16', 'Z16', 'S_NOV', ''),
            ('nov_n3', 'N3', 'S_NOV', ''),
            ('nov_v5', 'V5', 'S_NOV', ''),
            ('dec_g1', 'G1', 'S_DEC28', ''),
            ('dec_t1', 'T1', 'S_DEC28', ''),
            ('dec_k5', 'K5', 'S_DEC28', ''),
            ('dec_d1', 'D1', 'S_DEC28', ''),
            ('dec_d301', 'D301', 'S_DEC28', ''),
        ],
    )
    # BXP -> SJP straight-line is ~265 km:
    # dec_d1 takes 2h30m (~106 km/h straight-line, 160 km/h CR200J);
    # dec_d301 takes 1h15m (~212 km/h straight-line, 250 km/h EMU).
    db.executemany(
        'INSERT INTO times VALUES(?,?,?,?,?)',
        [
            ('dec_d1', 'BXP', 1, '08:00:00', '08:00:00'),
            ('dec_d1', 'SJP', 2, '10:30:00', '10:30:00'),
            ('dec_d301', 'BXP', 1, '08:00:00', '08:00:00'),
            ('dec_d301', 'SJP', 2, '09:15:00', '09:15:00'),
        ],
    )
    return db


class Dec28TrainClassTest(unittest.TestCase):
    def test_prefix_sets_by_timetable_era(self):
        self.assertIn('T', conventional_prefixes('20261120'))
        self.assertIn('K', conventional_prefixes('20261120'))
        self.assertNotIn('T', emu_prefixes('20261120'))
        self.assertNotIn('K', emu_prefixes('20261120'))

        self.assertEqual(conventional_prefixes('20261125'), frozenset('ZNV'))
        self.assertEqual(emu_prefixes('20261209'), frozenset('GDC'))
        self.assertEqual(fast_prefixes('20261209'), frozenset('GDCS'))

        self.assertEqual(conventional_prefixes('20261228'), frozenset('ZNV'))
        self.assertEqual(emu_prefixes('20261228'), frozenset('GTKDC'))
        self.assertEqual(fast_prefixes('20261228'), frozenset('GTKDCS'))

    def test_high_speed_and_conventional_trip_sets(self):
        with closing(_memory_timetable()) as db:
            ordinary = conventional_trips(db)
            hsr = high_speed_trips(db)

        self.assertEqual(ordinary, {'old_t1', 'old_k5', 'nov_z16', 'nov_n3', 'nov_v5'})
        self.assertEqual(hsr, {'dec_g1', 'dec_t1', 'dec_k5', 'dec_d301'})
        self.assertTrue(ordinary.isdisjoint(hsr))

    def test_js_train_motion_matches_dec28_scheme(self):
        script = f"""
        const fs = require('fs');
        const vm = require('vm');
        const env = {{}};
        vm.runInNewContext(fs.readFileSync({json.dumps(str(ROOT / 'web/train-motion.js'))}, 'utf8'), env);
        const out = {{
          oldT_fast: env.isFastTrainNumber('T1', '20261120'),
          oldK_fast: env.isFastTrainNumber('K5', '20261120'),
          decT_fast: env.isFastTrainNumber('T1', '20261228'),
          decK_fast: env.isFastTrainNumber('K5', '2026-12-28'),
          decZ_fast: env.isFastTrainNumber('Z16', '20261228'),
          oldT_approach: Math.round(env.approachProfile('T1', 0, false, '20261120').speed * 3.6),
          decT_approach: Math.round(env.approachProfile('T1', 0, false, '20261228').speed * 3.6),
          decK_approach: Math.round(env.approachProfile('K5', 0, false, '20261228').speed * 3.6),
        }};
        console.log(JSON.stringify(out));
        """
        raw = subprocess.check_output(['node', '-e', script], text=True)
        result = json.loads(raw)
        self.assertFalse(result['oldT_fast'])
        self.assertFalse(result['oldK_fast'])
        self.assertTrue(result['decT_fast'])
        self.assertTrue(result['decK_fast'])
        self.assertFalse(result['decZ_fast'])
        self.assertEqual(result['oldT_approach'], 45)
        self.assertEqual(result['decT_approach'], 80)
        self.assertEqual(result['decK_approach'], 75)


if __name__ == '__main__':
    unittest.main()
