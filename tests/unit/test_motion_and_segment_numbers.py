"""Unit tests for segment train-number switching and calibrated train kinematics."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'backend'))


class SegmentNumberAndMotionTests(unittest.TestCase):
    def test_trip_number_changes_matches_timetable_semantics(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / 'trains.sqlite'
            with closing(sqlite3.connect(db_path)) as db, db:
                db.executescript("""
                    CREATE TABLE trips(id TEXT PRIMARY KEY, number TEXT, service TEXT, shape TEXT);
                    CREATE TABLE times(trip TEXT, station TEXT, seq INTEGER, arrival TEXT, departure TEXT,
                                       PRIMARY KEY(trip, seq));
                    CREATE TABLE trip_numbers(trip TEXT, seq INTEGER, number TEXT, PRIMARY KEY(trip, seq));
                """)
                # Single-number train should be omitted to keep catalog.gz compact.
                db.execute("INSERT INTO trips VALUES('SINGLE','G7027','S1','SH1')")
                db.executemany(
                    'INSERT INTO times VALUES(?,?,?,?,?)',
                    [
                        ('SINGLE', 'NJH', 1, '19:58:00', '19:58:00'),
                        ('SINGLE', 'SZH', 2, '21:18:00', '21:20:00'),
                    ],
                )
                db.execute("INSERT INTO trip_numbers VALUES('SINGLE',1,'G7027')")

                # Single mid-run switch at Nanjing South (D638 -> D635 on arrival 19:50).
                db.execute("INSERT INTO trips VALUES('D638_ID','D638','S1','SH2')")
                db.executemany(
                    'INSERT INTO times VALUES(?,?,?,?,?)',
                    [
                        ('D638_ID', 'ICW', 1, '07:05:00', '07:05:00'),
                        ('D638_ID', 'NKH', 19, '19:50:00', '19:56:00'),
                        ('D638_ID', 'SZH', 24, '21:35:00', '21:37:00'),
                    ],
                )
                db.executemany(
                    'INSERT INTO trip_numbers VALUES(?,?,?)',
                    [('D638_ID', 1, 'D638'), ('D638_ID', 19, 'D635')],
                )

                # Multi-switch + invalid intermediate arrival>departure fallback (G1942 <-> G1939).
                db.execute("INSERT INTO trips VALUES('G1942_ID','G1942','S1','SH3')")
                db.executemany(
                    'INSERT INTO times VALUES(?,?,?,?,?)',
                    [
                        ('G1942_ID', 'EAY', 1, '15:56:00', '15:56:00'),
                        ('G1942_ID', 'SQF', 6, '19:06:00', '19:09:00'),
                        ('G1942_ID', 'HFH', 11, '21:20:00', '21:18:00'),  # invalid arrival > departure -> fallback to dep
                        ('G1942_ID', 'NKH', 12, '22:16:00', '22:21:00'),
                        ('G1942_ID', 'AOH', 16, '24:00:00', '24:00:00'),
                    ],
                )
                db.executemany(
                    'INSERT INTO trip_numbers VALUES(?,?,?)',
                    [
                        ('G1942_ID', 1, 'G1942'),
                        ('G1942_ID', 6, 'G1939'),
                        ('G1942_ID', 11, 'G1942'),
                        ('G1942_ID', 12, 'G1939'),
                    ],
                )
                db.commit()

            # Load trip_number_changes without triggering snapshot-only imports.
            from region_live import trip_number_changes

            trip_number_changes.cache_clear()
            try:
                changes = trip_number_changes(db_path)
            finally:
                trip_number_changes.cache_clear()

            self.assertNotIn('SINGLE', changes)
            self.assertEqual(changes['D638_ID'], [[19 * 3600 + 50 * 60, 'D635']])
            self.assertEqual(
                changes['G1942_ID'],
                [
                    [19 * 3600 + 6 * 60, 'G1939'],
                    [21 * 3600 + 18 * 60, 'G1942'],
                    [22 * 3600 + 16 * 60, 'G1939'],
                ],
            )

    def test_active_run_number_parity_and_spotter_resolution(self):
        script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const ctx = {
  Math, Number, Array, Object, Map, Set, Date, String, Boolean, RegExp, Infinity, NaN, isFinite,
  console,
  timetableSeconds: v => v ? v.split(':').reduce((n, x) => n * 60 + Number(x), 0) : null,
};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), ctx);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);
vm.runInContext(fs.readFileSync(process.argv[3], 'utf8'), ctx);

const trip = {number: 'G1942', numbers: ['G1942', 'G1939']};
const calls = [
  {trainNumber: 'G1942', arrive: 15 * 3600 + 56 * 60, depart: 15 * 3600 + 56 * 60},
  {trainNumber: 'G1939', arrive: 19 * 3600 + 6 * 60, depart: 19 * 3600 + 9 * 60},
  {trainNumber: 'G1942', arrive: null, depart: 21 * 3600 + 18 * 60},
  {trainNumber: 'G1939', arrive: 22 * 3600 + 16 * 60, depart: 22 * 3600 + 21 * 60},
  {trainNumber: 'G1939', arrive: 24 * 3600, depart: 24 * 3600},
];
const run = {
  number: 'G1942',
  numberChanges: [
    [19 * 3600 + 6 * 60, 'G1939'],
    [21 * 3600 + 18 * 60, 'G1942'],
    [22 * 3600 + 16 * 60, 'G1939'],
  ],
};

// Exhaustive parity check across every transition boundary (-1s, exact, +1s, mid-leg, dwell, terminal).
const probes = [
  15 * 3600, 15 * 3600 + 56 * 60, 18 * 3600,
  19 * 3600 + 6 * 60 - 1, 19 * 3600 + 6 * 60, 19 * 3600 + 7 * 60, 19 * 3600 + 9 * 60,
  21 * 3600 + 18 * 60 - 1, 21 * 3600 + 18 * 60, 21 * 3600 + 30 * 60,
  22 * 3600 + 16 * 60 - 1, 22 * 3600 + 16 * 60, 23 * 3600, 24 * 3600 + 120,
];
for (const sec of probes) {
  assert.equal(ctx.activeRunNumber(run, sec), ctx.activeTrainNumber(trip, calls, sec), `mismatch at sec=${sec}`);
}
assert.equal(ctx.activeRunNumber({number: 'G7027'}, 77241), 'G7027');

// Spotter hit extraction must emit active segment number for both modeled (rowType 0) and display (rowType 1).
const midnight = Date.parse('2026-12-27T00:00:00+08:00');
const piece = [[0, 120.60, 31.33], [1000, 120.61, 31.33]];
const hits = ctx.extractHitsFromEntries([
  {
    rowType: 0, id: 'D638_ID', number: 'D638', numberChanges: [[71400, 'D635']],
    destination: '上海', serviceDate: '2026-12-27', midnight,
    row: [0, 'D638_ID', 0, [[77000, 0], [77100, 1000]], [], [], [[77500, '苏州']], [], 3],
    pieces: [piece],
  },
  {
    rowType: 1, id: 'G7220_ID', number: 'G7220', numberChanges: [[72360, 'G7217']],
    destination: '上海', serviceDate: '2026-12-27', midnight,
    row: [1, 'G7220_ID', 0, 6, 77200, 77300, 'route', 1000, [], '昆山南', 3],
    pieces: [piece],
  },
], {lon: 120.605, lat: 31.33, radiusM: 100, startMs: midnight, endMs: midnight + 86400000});

assert.equal(hits.length, 2);
assert.equal(hits[0].number, 'D635');
assert.equal(hits[1].number, 'G7217');
console.log(JSON.stringify({checkedProbes: probes.length, spotterNumbers: hits.map(h => h.number)}));
"""
        proc = subprocess.run(
            [
                'node', '-e', script,
                str(ROOT / 'web/train-render.js'),
                str(ROOT / 'web/train-panel.js'),
                str(ROOT / 'web/spotter.js'),
            ],
            capture_output=True, text=True, check=True,
        )
        out = json.loads(proc.stdout.strip())
        self.assertEqual(out['spotterNumbers'], ['D635', 'G7217'])

    def test_calibrated_motion_leg_physics(self):
        script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const ctx = {
  Math, Number, Array, Object, Map, Set, Infinity, NaN, isFinite,
  timetableSeconds: v => v ? v.split(':').reduce((n, x) => n * 60 + Number(x), 0) : null,
  hasPosition: () => true,
  fromMapCoordinates: (x, y) => [x, y],
};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), ctx);

// G7027-like 78.5 km 22-minute HSR leg (Suzhou -> Shanghai West):
// after 7m21s (441s), real EMU should have cleared ~23-26 km (not 16 km under 0.175 m/s^2).
const hsrSections = [{start: 0, end: 78500, ratio: 1, line: {name: '沪宁城际线', speed: 300}}];
const hsrLeg = ctx.motionLeg(0, 78500, 22 * 60, hsrSections, true, ctx.approachProfile('G7027', 0.45, false));
assert.ok(hsrLeg, 'HSR leg must solve');
const at441 = hsrLeg.sample(441);
assert.ok(at441.at >= 22500 && at441.at <= 26500, `expected 22.5-26.5km at 441s, got ${at441.at}`);
assert.ok(hsrLeg.peakKmh >= 225 && hsrLeg.peakKmh <= 265, `expected realistic cruise ~245km/h, got ${hsrLeg.peakKmh}`);

// Tight 33.76 km 11-minute HSR leg (Kunshan South -> Suzhou): after 6m21s (381s), ~21-24 km.
const shortHsr = ctx.motionLeg(0, 33760, 11 * 60, [{start: 0, end: 33760, ratio: 1, line: {name: '沪宁城际线', speed: 300}}], true, ctx.approachProfile('G7202', 0.55, false));
assert.ok(shortHsr, 'Short tight HSR leg must solve');
const shortAt381 = shortHsr.sample(381);
assert.ok(shortAt381.at >= 21000 && shortAt381.at <= 24500, `expected 21-24.5km at 381s, got ${shortAt381.at}`);

// Conventional loco-hauled leg (83.6 km 67 min): smooth realistic ~80 km/h cruise.
const convLeg = ctx.motionLeg(0, 83600, 67 * 60, [{start: 0, end: 83600, ratio: 1, line: {name: '京沪线', speed: 160}}], false, ctx.approachProfile('K1505', 0.85, true));
assert.ok(convLeg, 'Conventional leg must solve');
assert.ok(convLeg.peakKmh >= 75 && convLeg.peakKmh <= 85, `expected ~79km/h, got ${convLeg.peakKmh}`);
console.log(JSON.stringify({
  hsrAt441Km: +(at441.at / 1000).toFixed(2),
  hsrPeakKmh: +hsrLeg.peakKmh.toFixed(1),
  shortAt381Km: +(shortAt381.at / 1000).toFixed(2),
  convPeakKmh: +convLeg.peakKmh.toFixed(1),
}));
"""
        proc = subprocess.run(
            ['node', '-e', script, str(ROOT / 'web/train-motion.js')],
            capture_output=True, text=True, check=True,
        )
        out = json.loads(proc.stdout.strip())
        self.assertGreater(out['hsrAt441Km'], 23.0)


if __name__ == '__main__':
    unittest.main()
