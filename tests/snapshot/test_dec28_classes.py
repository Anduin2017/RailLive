"""Verify post-2026-12-28 high-speed G/T/K and CR200J D/C classification across Python and JS."""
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
    db.execute("INSERT INTO dates VALUES('S1', '20261228', 1)")
    db.executemany(
        'INSERT INTO trips VALUES(?,?,?,?)',
        [
            ('z16', 'Z16', 'S1', ''),
            ('n3', 'N3', 'S1', ''),
            ('v5', 'V5', 'S1', ''),
            ('g1', 'G1', 'S1', ''),
            ('t1', 'T1', 'S1', ''),
            ('k5', 'K5', 'S1', ''),
            ('d1', 'D1', 'S1', ''),
            ('d3041_slow', 'D3041', 'S1', ''),
            ('d301_fast', 'D301', 'S1', ''),
        ],
    )
    # BXP -> SJP straight-line is ~265 km:
    # d1 and d3041_slow take 2h30m (~106 km/h straight-line, 160 km/h CR200J);
    # d301_fast takes 1h15m (~212 km/h straight-line, 250 km/h EMU).
    db.executemany(
        'INSERT INTO times VALUES(?,?,?,?,?)',
        [
            ('d1', 'BXP', 1, '08:00:00', '08:00:00'),
            ('d1', 'SJP', 2, '10:30:00', '10:30:00'),
            ('d3041_slow', 'BXP', 1, '08:00:00', '08:00:00'),
            ('d3041_slow', 'SJP', 2, '10:30:00', '10:30:00'),
            ('d301_fast', 'BXP', 1, '08:00:00', '08:00:00'),
            ('d301_fast', 'SJP', 2, '09:15:00', '09:15:00'),
        ],
    )
    return db


class Dec28TrainClassTest(unittest.TestCase):
    def test_canonical_prefix_sets(self):
        self.assertEqual(conventional_prefixes(), frozenset('ZNV'))
        self.assertEqual(emu_prefixes(), frozenset('GTKDC'))
        self.assertEqual(fast_prefixes(), frozenset('GTKDCS'))

    def test_high_speed_and_conventional_trip_sets(self):
        with closing(_memory_timetable()) as db:
            ordinary = conventional_trips(db)
            hsr = high_speed_trips(db)

        self.assertEqual(ordinary, {'z16', 'n3', 'v5'})
        # Regression: 160 km/h CR200J D3041 must NOT be forced into hsr_strict by number alone.
        self.assertEqual(hsr, {'g1', 't1', 'k5', 'd301_fast'})
        self.assertNotIn('d3041_slow', hsr)
        self.assertTrue(ordinary.isdisjoint(hsr))

    def test_js_train_motion_matches_post_dec28_scheme(self):
        script = f"""
        const fs = require('fs');
        const vm = require('vm');
        const env = {{}};
        vm.runInNewContext(fs.readFileSync({json.dumps(str(ROOT / 'web/train-motion.js'))}, 'utf8'), env);
        const out = {{
          g_fast: env.isFastTrainNumber('G1'),
          t_fast: env.isFastTrainNumber('T1'),
          k_fast: env.isFastTrainNumber('K5'),
          d_fast: env.isFastTrainNumber('D101'),
          z_fast: env.isFastTrainNumber('Z16'),
          n_fast: env.isFastTrainNumber('N3'),
          v_fast: env.isFastTrainNumber('V866'),
          t_approach: Math.round(env.approachProfile('T1', 0, false).speed * 3.6),
          k_approach: Math.round(env.approachProfile('K5', 0, false).speed * 3.6),
          z_approach: Math.round(env.approachProfile('Z16', 0, false).speed * 3.6),
        }};
        console.log(JSON.stringify(out));
        """
        raw = subprocess.check_output(['node', '-e', script], text=True)
        result = json.loads(raw)
        self.assertTrue(result['g_fast'])
        self.assertTrue(result['t_fast'])
        self.assertTrue(result['k_fast'])
        self.assertTrue(result['d_fast'])
        self.assertFalse(result['z_fast'])
        self.assertFalse(result['n_fast'])
        self.assertFalse(result['v_fast'])
        self.assertEqual(result['t_approach'], 80)
        self.assertEqual(result['k_approach'], 75)
        self.assertEqual(result['z_approach'], 45)


if __name__ == '__main__':
    unittest.main()
