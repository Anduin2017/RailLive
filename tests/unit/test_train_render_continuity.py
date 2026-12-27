"""Unit tests for explicit piecewise-continuous track geometry and bounded carriage rendering."""
import math
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'backend'))
sys.path.insert(0, str(ROOT / 'tools/snapshot'))


class TrainRenderContinuityUnitTest(unittest.TestCase):
    def test_space_tiles_continuous_runs_split_all_structural_breaks(self):
        """Verify space_tiles._continuous_runs never bridges Class 1/2/4 boundaries."""
        from space_tiles import _continuous_runs, _slice_refs

        # Class 1: disjoint station tracks (i1_0=2 != i0_1=3) -> 2 separate runs, zero bridge 2->3
        coords_c1 = [(120.60, 31.30), (120.61, 31.30), (120.62, 31.30),
                     (120.62, 31.30025), (120.63, 31.30025), (120.64, 31.30025)]
        spans_c1 = [[0, 2, 0.0, 2000.0, 3], [3, 5, 2000.0, 4000.0, 3]]
        self.assertEqual(_continuous_runs(coords_c1, spans=spans_c1), [(0, 2), (3, 5)])

        # Class 2: inferredLegs gap (None between [0,2] and [3,5]) -> 2 separate runs, zero phantom chord
        self.assertEqual(_continuous_runs(coords_c1, inferred_legs=[[0, 2], None, [3, 5]]), [(0, 2), (3, 5)])

        # Class 4: zero-gap 180 deg reversal at shared vertex idx=2 -> split into 2 runs (0,2) & (2,4)
        coords_c4 = [(120.60, 31.30), (120.61, 31.30), (120.62, 31.30),
                     (120.61, 31.30), (120.60, 31.30)]
        spans_c4 = [[0, 2, 0.0, 2000.0, 3], [2, 4, 2000.0, 4000.0, 3]]
        self.assertEqual(_continuous_runs(coords_c4, spans=spans_c4), [(0, 2), (2, 4)])

        # Normal continuous shared vertex (straight continuation) -> merged into 1 run (0,4)
        coords_ok = [(120.60, 31.30), (120.61, 31.30), (120.62, 31.30),
                     (120.63, 31.30), (120.64, 31.30)]
        self.assertEqual(_continuous_runs(coords_ok, spans=spans_c4), [(0, 4)])

        # _slice_refs cleanly selects blocks overlapping a range across a disjoint seam
        blocks = ([0, 3], [2, 5], [('A', 0.0), ('B', 2000.0)])
        self.assertEqual(_slice_refs(blocks, 0, 2), [('A', 0.0)])
        self.assertEqual(_slice_refs(blocks, 0, 5), [('A', 0.0), ('B', 2000.0)])
        self.assertEqual(_slice_refs(blocks, 3, 5), [('B', 2000.0)])
        self.assertEqual(_slice_refs(blocks, 2, 2), [('A', 0.0)])

        # _endpoint_pose slices compact origin/terminal geometry refs with exact mileage & flags
        from space_tiles import _endpoint_pose
        ds_ep = [0.0, 100.0, 500.0, 1800.0, 2000.0]
        blocks_ep = ([0, 2], [2, 4], [(10, 0.0), (11, 500.0)])
        spans_ep = [[0, 4, 0.0, 2000.0, 3]]
        self.assertEqual(_endpoint_pose(ds_ep, blocks_ep, spans_ep, 0.0), [0.0, [(10, 0.0)], 3])
        self.assertEqual(_endpoint_pose(ds_ep, blocks_ep, spans_ep, 2000.0), [2000.0, [(11, 500.0)], 3])
        self.assertIsNone(_endpoint_pose(ds_ep, blocks_ep, spans_ep, None))

    def test_piecewise_bounded_curve_and_motion_path_prevent_all_four_bug_classes(self):
        node_code = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');

let zoomLevel = 16.2;
const sandbox = {
  Math,
  Number,
  String,
  Object,
  Array,
  Uint8Array,
  map: {
    getZoom: () => zoomLevel,
    hasImage: () => true,
    addImage: () => {},
    getBounds: () => ({getWest: () => 0, getEast: () => 180, getSouth: () => 0, getNorth: () => 60}),
    getCanvas: () => ({clientWidth: 1440, clientHeight: 900}),
  },
  toMapCoordinates: c => c,
};
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf-8'), sandbox);
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf-8'), sandbox);

const {
  motionPath,
  geoDistM,
  bearingDeltaDeg,
  boundedPieceCurve,
  trackBearingAt,
  leftTrackCurve,
  trainCarriages,
} = sandbox;

const lat = 31.33;
const mLon = 111320 * Math.cos(lat * Math.PI / 180);
const mLat = 111320;
const pt = (xM, yM) => [120.61 + xM / mLon, lat + yM / mLat];

// Helper to build a dense straight piece going East from xStartM at lateral yM over mileage [dStart, dEnd].
function straightPiece(dStart, dEnd, xStartM, yM, bearingDeg = 90) {
  const rad = bearingDeg * Math.PI / 180;
  const vx = Math.sin(rad), vy = Math.cos(rad);
  const out = [];
  const len = dEnd - dStart;
  const steps = Math.max(2, Math.ceil(len / 50));
  for (let k = 0; k <= steps; k++) {
    const u = len * k / steps;
    out.push([dStart + u, ...pt(xStartM + vx * u, yM + vy * u)]);
  }
  return out;
}

function assertCleanConsist(cars, expectedBearing, expectedYFn, label) {
  assert.ok(cars.length >= 16, `${label}: expected high-zoom consist, got ${cars.length}`);
  const pitch = geoDistM(cars[0].geometry.coordinates, cars[1].geometry.coordinates);
  assert.ok(pitch > 8 && pitch < 18, `${label}: unexpected pitch ${pitch.toFixed(1)}m`);
  for (let i = 0; i < cars.length; i++) {
    assert.ok(
      bearingDeltaDeg(cars[i].properties.bearing, expectedBearing) < 1.5,
      `${label}: car ${i} bearing ${cars[i].properties.bearing.toFixed(1)} != ${expectedBearing}`
    );
    if (expectedYFn) {
      const errM = expectedYFn(cars[i].geometry.coordinates);
      assert.ok(errM < 1.0, `${label}: car ${i} lateral error ${errM.toFixed(2)}m`);
    }
    if (i > 0) {
      const step = geoDistM(cars[i - 1].geometry.coordinates, cars[i].geometry.coordinates);
      assert.ok(Math.abs(step - pitch) < 1.5, `${label}: car ${i} step ${step.toFixed(1)}m vs pitch ${pitch.toFixed(1)}m`);
    }
  }
}

// 1. Class 1: Disjoint parallel-track seams at 5 m, 27 m (G7009 Suzhou), and 215 m (G6525 Futian).
for (const gapM of [5, 27, 215]) {
  const pieces = [
    straightPiece(0, 1000, 0, gapM, 90),
    straightPiece(1000, 2500, 1000, 0, 90),
  ];
  for (const at of [1002, 1060, 1120]) {
    const curve = boundedPieceCurve(pieces, at, 1000, 2500);
    const head = {
      type: 'Feature',
      geometry: {type: 'Point', coordinates: curve(at)},
      properties: {id: `SEAM_${gapM}`, day: '2026-12-27', state: 'run', parked: false, prefix: 'G', bearing: trackBearingAt(curve, at, 30), opacity: 1},
    };
    const cars = trainCarriages(head, at, curve, -Infinity, 1);
    assertCleanConsist(cars, 90, ([, y]) => Math.abs((y - lat) * mLat), `Class1 gap=${gapM}m at=${at}`);
  }
  // Verify leftTrackCurve remains smooth right across the seam too.
  const leftAfter = leftTrackCurve(boundedPieceCurve(pieces, 1005, 1000, 2500), true);
  assert.ok(Math.abs((leftAfter(1005)[1] - lat) * mLat - 2.5) < 0.25);
}

// 2. Class 2: 69.3 km inferredLegs=None phantom gap (like G7586 Shanghai Hongqiao -> Suzhou).
//    Build via motionPath(points, trackSpans, inferredLegs) and verify ZERO phantom chord is created!
{
  const g7586Pts = [
    pt(69300, -30000), pt(69000, -30000), // prev leg ending at Shanghai Hongqiao (idx 0..1)
    pt(0, 0), pt(-100, -23), pt(-500, -115), pt(-2000, -460), // departing Suzhou at ~257 deg (idx 2..5)
  ];
  const g7586Spans = [
    [0, 1, 566184, 566484, 3],
    [2, 5, 635740, 637792, 3],
  ];
  const g7586Legs = [[0, 1], null, [2, 5]];
  const mp = motionPath(g7586Pts, g7586Spans, g7586Legs);
  assert.equal(mp.pieces.length, 2, 'Class2: motionPath must split across inferredLegs=None gap');
  // betweenPieces over entire trip must return 2 separate polylines (never connecting Hongqiao->Suzhou).
  const drawn = mp.betweenPieces(566184, 637792);
  assert.equal(drawn.length, 2);
  assert.ok(geoDistM(drawn[0].at(-1), drawn[1][0]) > 50000);

  const at = 635755; // 15 m after departing Suzhou (car 1..16 behind 635740!)
  const curve = boundedPieceCurve(mp.pieces, at, 635740, 637792);
  const expectedBearing = trackBearingAt(curve, 636500, 30);
  const head = {
    type: 'Feature',
    geometry: {type: 'Point', coordinates: curve(at)},
    properties: {id: 'G7586', day: '2026-12-27', state: 'run', parked: false, prefix: 'G', bearing: trackBearingAt(curve, at, 30), opacity: 1},
  };
  const cars = trainCarriages(head, at, curve, -Infinity, 1);
  assertCleanConsist(cars, expectedBearing, null, 'Class2 G7586 69km gap');
}

// 3. Class 3: Stop anchor vs seam quantization offset (G7009 d_dep=216308 < seam=216309.6, and arrival overshoot).
{
  const pieces = [
    straightPiece(200000, 216309.6, -16309.6, 27.0, 90),
    straightPiece(216309.6, 250000, 0, 0.0, 90),
  ];
  // Departing at d=216308.0 and 216308.8 (BEFORE the 216309.6 seam!): must already bind to departing piece (y=0)!
  for (const at of [216308.0, 216308.8, 216310.0, 216350.0]) {
    const curve = boundedPieceCurve(pieces, at, 216308.0, 250000.0);
    assert.equal(curve.piece, pieces[1], `Class3 dep at=${at} must bind directly to departing piece`);
    const head = {
      type: 'Feature',
      geometry: {type: 'Point', coordinates: curve(at)},
      properties: {id: 'G7009', day: '2026-12-27', state: 'run', parked: false, prefix: 'G', bearing: trackBearingAt(curve, at, 30), opacity: 1},
    };
    const cars = trainCarriages(head, at, curve, -Infinity, 1);
    assertCleanConsist(cars, 90, ([, y]) => Math.abs((y - lat) * mLat), `Class3 G7009 dep at=${at}`);
  }
  // Arriving with d_arr=216311.5 (1.9 m PAST seam=216309.6): must stay on incoming piece (y=27) right up to arrival!
  for (const at of [216305.0, 216310.5, 216311.5]) {
    const curve = boundedPieceCurve(pieces, at, 200000.0, 216311.5);
    assert.equal(curve.piece, pieces[0], `Class3 arr at=${at} must stay on incoming piece`);
    assert.ok(Math.abs((curve(at)[1] - (lat + 27.0 / mLat)) * mLat) < 0.5);
  }
}

// 4. Class 4: Zero-gap 180 deg station reversal at shared vertex (like 7529 / D5447).
{
  // Build through motionPath with a shared reversal vertex idx=2!
  const revPts = [pt(1000, 0), pt(500, 0), pt(0, 0), pt(500, 0), pt(1500, 0)];
  const revSpans = [
    [0, 2, 0, 1000, 3],
    [2, 4, 1000, 2500, 3],
  ];
  const mp = motionPath(revPts, revSpans);
  assert.equal(mp.pieces.length, 2, 'Class4: motionPath must split 180 deg shared-vertex reversal');

  // Departing East at s=1060: every trailing car stays West of the car ahead (never folds back East).
  const depCurve = boundedPieceCurve(mp.pieces, 1060, 1000, 2500);
  const depHead = {
    type: 'Feature',
    geometry: {type: 'Point', coordinates: depCurve(1060)},
    properties: {id: 'D5447_DEP', day: '2026-12-27', state: 'run', parked: false, prefix: 'D', bearing: trackBearingAt(depCurve, 1060, 30), opacity: 1},
  };
  const depCars = trainCarriages(depHead, 1060, depCurve, -Infinity, 1);
  assertCleanConsist(depCars, 90, ([, y]) => Math.abs((y - lat) * mLat), 'Class4 reversal departure');
  for (let i = 1; i < depCars.length; i++) {
    assert.ok(depCars[i].geometry.coordinates[0] < depCars[i - 1].geometry.coordinates[0]);
  }

  // Arriving West at s=995 (5 m before reversal!): bearing at +30 m must stay ~270 deg (West), never flipping to 90 deg!
  const arrCurve = boundedPieceCurve(mp.pieces, 995, 0, 1000);
  assert.ok(bearingDeltaDeg(trackBearingAt(arrCurve, 995, 30), 270) < 1.0);
}

// 5. Normal 300 m radius curve at high zoom (z=16) must curve faithfully along the arc.
{
  zoomLevel = 16;
  const R = 300;
  const arcPiece = [];
  for (let s = 0; s <= 500; s += 5) {
    const th = s / R;
    arcPiece.push([s, ...pt(R * Math.sin(th), R * (1 - Math.cos(th)))]);
  }
  const curve = boundedPieceCurve([arcPiece], 250, 0, 500);
  const head = {
    type: 'Feature',
    geometry: {type: 'Point', coordinates: curve(250)},
    properties: {id: 'CURVE', day: '2026-12-27', state: 'run', parked: false, prefix: 'G', bearing: trackBearingAt(curve, 250, 30), opacity: 1},
  };
  const cars = trainCarriages(head, 250, curve, -Infinity, 1);
  for (const car of cars) {
    const [x, y] = car.geometry.coordinates;
    const dx = (x - 120.61) * mLon;
    const dy = (y - lat) * mLat - R;
    assert.ok(Math.abs(Math.hypot(dx, dy) - R) < 1.0, 'high-zoom consist must hug 300 m curve');
  }
}

// 6. Low zoom (z=7) trunk line bends cleanly with 5 cars.
{
  zoomLevel = 7;
  const R = 80000;
  const trunkPiece = [];
  for (let s = 0; s <= 150000; s += 500) {
    const th = s / R;
    trunkPiece.push([s, ...pt(R * Math.sin(th), R * (1 - Math.cos(th)))]);
  }
  const curve = boundedPieceCurve([trunkPiece], 100000, 0, 150000);
  const head = {
    type: 'Feature',
    geometry: {type: 'Point', coordinates: curve(100000)},
    properties: {id: 'WIDE', day: '2026-12-27', state: 'run', parked: false, prefix: 'G', bearing: trackBearingAt(curve, 100000, 30), opacity: 1},
  };
  const cars = trainCarriages(head, 100000, curve, -Infinity, 1);
  assert.equal(cars.length, 5);
  assert.ok(bearingDeltaDeg(cars[0].properties.bearing, cars[4].properties.bearing) > 5.0);
}

// 7. Phase 2: High-zoom parked consist anti-pile-up & arrival-piece binding on reversals.
{
  const {parkedTrackConflicts} = sandbox;
  assert.equal(vm.runInContext('parkedConsistMinZoom', sandbox), 14.5);
  const track3 = {coord: pt(0, 0), bearing: 90};
  // Same track exact overlap -> blocked
  assert.equal(parkedTrackConflicts([track3], pt(0, 0), 90), true);
  // Same track slight 120 m longitudinal offset or 180 deg reverse -> blocked
  assert.equal(parkedTrackConflicts([track3], pt(120, 1.5), 270), true);
  // Adjacent parallel track 5.0 m away -> allowed side-by-side!
  assert.equal(parkedTrackConflicts([track3], pt(0, 5.0), 90), false);
  // Across island platform 14.0 m away -> allowed side-by-side!
  assert.equal(parkedTrackConflicts([track3], pt(0, -14.0), 270), false);
  // Dual-berth mega platform 280 m ahead along same track -> allowed end-to-end!
  assert.equal(parkedTrackConflicts([track3], pt(280, 0), 90), false);

  // trainCarriages forwards parkedConsist onto every trailing carriage
  zoomLevel = 16.2;
  const platPiece = straightPiece(0, 1000, 0, 0, 90);
  const pCurve = boundedPieceCurve([platPiece], 500, 0, 500);
  const pHead = {
    type: 'Feature',
    geometry: {type: 'Point', coordinates: pCurve(500)},
    properties: {id: 'G7009', day: '2026-12-27', state: 'stop', parked: true, parkedConsist: true, prefix: 'G', bearing: 90, opacity: 1},
  };
  const pCars = trainCarriages(pHead, 500, pCurve, -Infinity, 1);
  assert.ok(pCars.length >= 16);
  assert.ok(pCars.every(c => c.properties.parked === true && c.properties.parkedConsist === true));

  // Phase 3: origin (at=0 backward C1 tangent) & terminal (at=1000) parked consists + clock formatting
  const {parkedClockText} = sandbox;
  assert.equal(parkedClockText(120), '02:00');
  assert.equal(parkedClockText(65.9), '01:05');
  assert.equal(parkedClockText(-5), '00:00');
  const origCurve = boundedPieceCurve([platPiece], 0, 0, 1000);
  const origHead = {
    type: 'Feature',
    geometry: {type: 'Point', coordinates: origCurve(0)},
    properties: {id: 'G7_ORIG', day: '2026-12-27', parked: true, parkedConsist: true, prefix: 'G', bearing: trackBearingAt(origCurve, 0, 30), opacity: 1},
  };
  const origCars = trainCarriages(origHead, 0, origCurve, -Infinity, 1);
  assertCleanConsist(origCars, 90, ([, y]) => Math.abs((y - lat) * mLat), 'Phase3 origin at=0');
  const termCurve = boundedPieceCurve([platPiece], 1000, 0, 1000);
  const termHead = {
    type: 'Feature',
    geometry: {type: 'Point', coordinates: termCurve(1000)},
    properties: {id: 'G7_TERM', day: '2026-12-27', parked: true, parkedConsist: true, prefix: 'G', bearing: trackBearingAt(termCurve, 1000, 30), opacity: 1},
  };
  const termCars = trainCarriages(termHead, 1000, termCurve, -Infinity, 1);
  assertCleanConsist(termCars, 90, ([, y]) => Math.abs((y - lat) * mLat), 'Phase3 terminal at=1000');

  // Seam gap detector: returns 0 for continuous single-piece tracks and exact distance for disjoint seams.
  const {pieceSeamGapM} = sandbox;
  assert.equal(pieceSeamGapM([platPiece], 500), 0);
  const disjointA = straightPiece(0, 500, 0, 0, 90);
  const disjointB = straightPiece(500, 1000, 500, 80, 90);
  assert.ok(pieceSeamGapM([disjointA, disjointB], 500) > 75 && pieceSeamGapM([disjointA, disjointB], 500) < 85);
  assert.equal(pieceSeamGapM([disjointA, disjointB], 250), 0);
}

process.stdout.write('OK\n');
"""
        proc = subprocess.run(
            [
                'node',
                '-e',
                node_code,
                str(ROOT / 'web/train-motion.js'),
                str(ROOT / 'web/train-render.js'),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc.stdout.strip(), 'OK')
        self.assertTrue(math.isfinite(1.0))


if __name__ == '__main__':
    unittest.main()
