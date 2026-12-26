"""Unit tests for rigid-body train carriage continuity and seam-safe track bearings."""
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[2]


class TrainRenderContinuityUnitTest(unittest.TestCase):
    def test_seam_guard_prevents_train_splitting_and_bearing_twist(self):
        node_code = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');

let zoomLevel = 16.2;
const sandbox = {
  Math,
  Number,
  Object,
  Array,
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

const {geoDistM, bearingDeltaDeg, trackBearingAt, leftTrackCurve, trainCarriages} = sandbox;
const lat = 22.54;
const mLon = 111320 * Math.cos(lat * Math.PI / 180);
const mLat = 111320;

// 1. Disjoint 215 m station seam at s = 1000 (like G6525 Futian):
//    s <= 1000 on north siding ending at x=785m, y=+55m;
//    s >  1000 on south main track starting at x=1000m, y=0m, going due East (bearing 90 deg).
const seamPointAt = s => s <= 1000
  ? [114.0 + (s - 215) / mLon, lat + 55 / mLat]
  : [114.0 + s / mLon, lat];

// Bearing right before and right after the 215 m seam must stay ~90 deg (never twisted diagonally).
assert.ok(bearingDeltaDeg(trackBearingAt(seamPointAt, 995, 30), 90) < 1.0);
assert.ok(bearingDeltaDeg(trackBearingAt(seamPointAt, 1005, 30), 90) < 1.0);

// leftTrackCurve near seam must remain smooth without kicking sideways.
const leftCurve = leftTrackCurve(seamPointAt, true);
assert.ok(Math.abs((leftCurve(1005)[1] - lat) * mLat - 2.5) < 0.25);
assert.ok(Math.abs((leftCurve(995)[1] - (lat + 55 / mLat)) * mLat - 2.5) < 0.25);

// 1a. Mid-consist crossing (head 120 m past seam -> car ~12 crosses seam)
for (const at of [1120, 1002]) {
  const head = {
    type: 'Feature',
    geometry: {type: 'Point', coordinates: seamPointAt(at)},
    properties: {id: 'G6525', day: '2026-12-26', state: 'run', parked: false, prefix: 'G', bearing: trackBearingAt(seamPointAt, at, 30), opacity: 1},
  };
  const cars = trainCarriages(head, at, seamPointAt, -Infinity, 1);
  assert.ok(cars.length >= 16, `expected high-zoom consist, got ${cars.length}`);
  for (let i = 1; i < cars.length; i++) {
    const d = geoDistM(cars[i - 1].geometry.coordinates, cars[i].geometry.coordinates);
    assert.ok(d > 5 && d < 20, `at=${at} car ${i} jumped ${d.toFixed(1)}m`);
    // Rear cars must stay on the departing southern track (y == lat), never teleporting to y+55m!
    const yOff = Math.abs((cars[i].geometry.coordinates[1] - lat) * mLat);
    assert.ok(yOff < 1.0, `at=${at} car ${i} teleported laterally by ${yOff.toFixed(1)}m`);
    assert.ok(bearingDeltaDeg(cars[i].properties.bearing, 90) < 1.0);
  }
}

// 2. Zero-gap 180 deg station reversal at s = 1000 (arriving West -> departing East from exact same vertex).
const revPointAt = s => s <= 1000
  ? [114.0 + (2000 - s) / mLon, lat]   // moving West toward x=1000
  : [114.0 + s / mLon, lat];           // reversing East from x=1000
const revHead = {
  type: 'Feature',
  geometry: {type: 'Point', coordinates: revPointAt(1060)},
  properties: {id: 'REV1', day: '2026-12-26', state: 'run', parked: false, prefix: 'G', bearing: trackBearingAt(revPointAt, 1060, 30), opacity: 1},
};
const revCars = trainCarriages(revHead, 1060, revPointAt, -Infinity, 1);
for (let i = 1; i < revCars.length; i++) {
  // Every trailing car must stay strictly behind (west of) the car ahead — never folding East onto the head!
  assert.ok(
    revCars[i].geometry.coordinates[0] < revCars[i - 1].geometry.coordinates[0],
    `car ${i} folded back onto arrival track`
  );
  assert.ok(bearingDeltaDeg(revCars[i].properties.bearing, 90) < 1.0);
}

// 3. Normal 300 m radius curve at high zoom (z=16) must curve faithfully without triggering extrapolation.
zoomLevel = 16;
const R = 300;
const curvedAt = s => {
  const th = s / R;
  return [114.0 + (R * Math.sin(th)) / mLon, lat + (R * (1 - Math.cos(th))) / mLat];
};
const cHead = {
  type: 'Feature',
  geometry: {type: 'Point', coordinates: curvedAt(250)},
  properties: {id: 'CURVE', day: '2026-12-26', state: 'run', parked: false, prefix: 'G', bearing: trackBearingAt(curvedAt, 250, 30), opacity: 1},
};
const cCars = trainCarriages(cHead, 250, curvedAt, -Infinity, 1);
const tailExpected = curvedAt(250 - (cCars.length - 1) * geoDistM(cCars[0].geometry.coordinates, cCars[1].geometry.coordinates));
assert.ok(geoDistM(cCars.at(-1).geometry.coordinates, tailExpected) < 3.0, 'curved consist must hug the 300 m arc');

// 4. Low zoom (z=7) with large pitch must NOT trigger false jump guard on a curved trunk line.
zoomLevel = 7;
const wideAt = s => {
  const th = s / 80000;
  return [114.0 + (80000 * Math.sin(th)) / mLon, lat + (80000 * (1 - Math.cos(th))) / mLat];
};
const wHead = {
  type: 'Feature',
  geometry: {type: 'Point', coordinates: wideAt(100000)},
  properties: {id: 'WIDE', day: '2026-12-26', state: 'run', parked: false, prefix: 'G', bearing: trackBearingAt(wideAt, 100000, 30), opacity: 1},
};
const wCars = trainCarriages(wHead, 100000, wideAt, -Infinity, 1);
assert.equal(wCars.length, 5);
assert.ok(bearingDeltaDeg(wCars[0].properties.bearing, wCars[4].properties.bearing) > 5.0);

process.stdout.write('OK\n');
"""
        proc = subprocess.run(
            ['node', '-e', node_code, str(ROOT / 'web/train-render.js')],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc.stdout.strip(), 'OK')


if __name__ == '__main__':
    unittest.main()
