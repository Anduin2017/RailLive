"""Unit tests for pure-frontend Real OSM Station Yard Track Allocator & Parked Consist Spreading."""
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[2]


class StationYardTracksUnitTest(unittest.TestCase):
    def test_yard_extraction_platform_tiering_and_fragment_stitching(self):
        node_code = r"""
const assert = require('node:assert/strict');
const yd = require(process.argv[1]);

const refLon = 113.7732, refLat = 34.7602;
const frame = yd.makeYardFrame(refLon, refLat, 0); // pure N-S station (like Zhengzhou East)
const pt = (u, v) => frame.fromXY(frame.uvToXY(u, v));

const makePlatformPoly = (u0, u1, v0, v1) => ({
  type: 'Feature',
  properties: {},
  geometry: {
    type: 'Polygon',
    coordinates: [[pt(u0, v0), pt(u1, v0), pt(u1, v1), pt(u0, v1), pt(u0, v0)]],
  },
});

const makeTrack = (u0, u1, v, props) => ({
  type: 'Feature',
  properties: props,
  geometry: {type: 'LineString', coordinates: [pt(u0, v), pt((u0 + u1) * 0.5, v), pt(u1, v)]},
});

// Realistic station cross-section:
//   v = -24 : Platform siding 1 (adjacent to Platform A [-21..-12])
//   v = -9  : Platform siding 2 (adjacent to Platform A [-21..-12], split into 2 OSM way fragments!)
//   v =  0  : Platform-less HSR through mainline (no platform within 7.5 m -> tier 3!)
//   v = +10 : Platform siding 3 (adjacent to Platform B [+13..+22])
//   v = +25 : Platform siding 4 (adjacent to Platform B [+13..+22])
//   Crossing E-W subway/track (90 deg off axis -> must be excluded!)
const platforms = [
  makePlatformPoly(-225, 225, -21, -12),
  makePlatformPoly(-225, 225, 13, 22),
];
const rails = [
  makeTrack(-260, 260, -24, {type: 'YARD', service: 'siding', trunk: '0'}),
  // Split into two collinear way fragments at u=0 to test stitching!
  makeTrack(-260, 0, -9, {type: 'YARD', service: 'siding', trunk: '0'}),
  makeTrack(0, 260, -9.2, {type: 'YARD', service: 'siding', trunk: '0'}),
  // Platform-less center through mainline (9m from Platform A, 13m from Platform B)
  makeTrack(-350, 350, 0, {type: 'HSR', trunk: '1'}),
  makeTrack(-260, 260, 10, {type: 'YARD', service: 'siding', trunk: '0'}),
  makeTrack(-260, 260, 25, {type: 'YARD', service: 'siding', trunk: '0'}),
  // Crossover & perpendicular track must be rejected
  makeTrack(-50, 50, -4, {type: 'YARD', service: 'crossover', trunk: '0'}),
  {
    type: 'Feature',
    properties: {type: 'R', trunk: '1'},
    geometry: {type: 'LineString', coordinates: [pt(0, -150), pt(0, 150)]},
  },
];

const yard = yd.extractYardTracks(rails, platforms, refLon, refLat, 0);
assert.equal(yard.tracks.length, 5, 'Should stitch the 2 fragments into 1 and exclude crossover + E-W track');

const tier0 = yard.tracks.filter(t => t.tier === 0);
const tier3 = yard.tracks.filter(t => t.tier === 3);
assert.equal(tier0.length, 4, 'All 4 platform-bordered sidings must be tier 0');
assert.equal(tier3.length, 1, 'Platform-less center HSR through mainline must be tier 3');
assert.ok(tier0.every(t => t.hasPlatform && t.platU1 - t.platU0 >= 440));

// 4 trains all originally routed onto the center mainline (v=0), including one hanging at u=-220!
const sticky = new Map();
const candidates = [
  {visitKey: 'G1|2026-12-28|dep:1000', dwellStartSec: 900, dwellRank: 0, dwellRemaining: 100, origCoord: pt(0, 0), origBearing: 0, isSelected: false},
  {visitKey: 'G2|2026-12-28|dep:1100', dwellStartSec: 920, dwellRank: 0, dwellRemaining: 180, origCoord: pt(-20, 0), origBearing: 0, isSelected: false},
  {visitKey: 'G3|2026-12-28|dep:1200', dwellStartSec: 940, dwellRank: 0, dwellRemaining: 260, origCoord: pt(-220, 0), origBearing: 180, isSelected: false},
  {visitKey: 'G4|2026-12-28|dep:1300', dwellStartSec: 960, dwellRank: 0, dwellRemaining: 340, origCoord: pt(5, 0), origBearing: 180, isSelected: false},
];

const movingCoords = [pt(0, 0)]; // nonstop through train blasting down v=0!
const alloc1 = yd.allocateYardSlots(candidates, yard, movingCoords, sticky);
assert.equal(alloc1.size, 4);

// All 4 must land on 4 DISTINCT tier-0 platform sidings (ZERO on v=0 through mainline!)
const trackIds = new Set([...alloc1.values()].map(p => p.trackId));
assert.equal(trackIds.size, 4, 'Every simultaneously parked train gets its own distinct real platform track');
assert.ok([...alloc1.values()].every(p => p.tier === 0), 'No parked train sits on the platform-less through mainline');

// Verify consist centering: even G3 (originally hanging at u=-220) is centered cleanly inside [-225, +225]!
const g3Pose = alloc1.get('G3|2026-12-28|dep:1200');
const g3HeadUV = frame.toUV(frame.toXY(g3Pose.coord(0)));
const g3TailUV = frame.toUV(frame.toXY(g3Pose.coord(-210)));
assert.ok(g3HeadUV[0] >= -225 && g3HeadUV[0] <= 225, `G3 head u=${g3HeadUV[0]} inside platform`);
assert.ok(g3TailUV[0] >= -225 && g3TailUV[0] <= 225, `G3 tail u=${g3TailUV[0]} inside platform`);

// Sticky stability: when G1 departs, G2/G3/G4 MUST keep their EXACT SAME tracks (zero hopping!)
const alloc2 = yd.allocateYardSlots(candidates.slice(1), yard, movingCoords, sticky);
for (const k of ['G2|2026-12-28|dep:1100', 'G3|2026-12-28|dep:1200', 'G4|2026-12-28|dep:1300']) {
  assert.equal(alloc2.get(k).trackId, alloc1.get(k).trackId, `${k} must not hop tracks after neighbor departs`);
}

// Smooth throat ease: at stopAt (d=0), shift is 100%; at d=95m (halfway), shift is 50%; at d>=190m, shift is 0%!
const base = s => [113.7732, 34.7602 + s / 111320];
const eased = yd.applyThroatEaseCurve(base, 0, 0, 0.0002, 0.0001, 190);
assert.ok(Math.abs(eased(0)[0] - (113.7732 + 0.0002)) < 1e-9);
assert.ok(Math.abs(eased(95)[0] - (113.7732 + 0.0001)) < 1e-9);
assert.ok(Math.abs(eased(190)[0] - 113.7732) < 1e-9);

// Unmapped-platform yard (like Shenzhen North): tier-2 sidings evacuate tier-3 through mainline,
// spread across wider bays before doubling up on 5 m pairs, and center opposite-direction consists.
const noPlatRails = [
  makeTrack(-350, 350, -20, {type: 'YARD', service: 'siding', trunk: '0'}),
  makeTrack(-350, 350, -5, {type: 'YARD', service: 'siding', trunk: '0'}),
  makeTrack(-350, 350, 0, {type: 'HSR', trunk: '1'}),
  makeTrack(-350, 350, 15, {type: 'YARD', service: 'siding', trunk: '0'}),
  makeTrack(-350, 350, 20, {type: 'YARD', service: 'siding', trunk: '0'}),
  makeTrack(-350, 350, 35, {type: 'YARD', service: 'siding', trunk: '0'}),
];
const noPlatYard = yd.extractYardTracks(noPlatRails, [], refLon, refLat, 0);
const noPlatAlloc = yd.allocateYardSlots(
  [
    {visitKey: 'S1|d|dep:100', dwellStartSec: 10, dwellRank: 0, dwellRemaining: 90, origCoord: pt(0, 0), origBearing: 0, isSelected: false},
    {visitKey: 'S2|d|dep:200', dwellStartSec: 20, dwellRank: 0, dwellRemaining: 180, origCoord: pt(0, 15), origBearing: 180, isSelected: false},
    {visitKey: 'S3|d|dep:300', dwellStartSec: 30, dwellRank: 0, dwellRemaining: 270, origCoord: pt(0, 18), origBearing: 180, isSelected: false},
  ],
  noPlatYard,
  [pt(0, 0)],
  new Map(),
);
assert.equal(noPlatAlloc.size, 3);
assert.ok([...noPlatAlloc.values()].every(p => p.tier === 2), 'All 3 evacuate tier-3 mainline onto tier-2 sidings');
const s1HeadU = frame.toUV(frame.toXY(noPlatAlloc.get('S1|d|dep:100').coord(0)))[0];
const s2HeadU = frame.toUV(frame.toXY(noPlatAlloc.get('S2|d|dep:200').coord(0)))[0];
assert.ok(s1HeadU > 90 && s1HeadU < 120, `Northbound centered head u=${s1HeadU}`);
assert.ok(s2HeadU < -90 && s2HeadU > -120, `Southbound centered head u=${s2HeadU}`);

process.stdout.write('OK\n');
"""
        proc = subprocess.run(
            ['node', '-e', node_code, str(ROOT / 'web/station-yard-tracks.js')],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc.stdout.strip(), 'OK')

    def test_frontend_wiring_for_station_yard_tracks(self):
        index_html = (ROOT / 'web/index.html').read_text(encoding='utf-8')
        self.assertIn('./station-yard-tracks.js', index_html)
        self.assertLess(index_html.index('./station-yard-tracks.js'), index_html.index('./region-live.js'))
        self.assertLess(index_html.index('./station-yard-tracks.js'), index_html.index('./train-panel.js'))

        region_live = (ROOT / 'web/region-live.js').read_text(encoding='utf-8')
        self.assertIn('stationYardSlots.resolveFrame', region_live)
        self.assertIn('stationYardSlots.applyThroatEase', region_live)

        train_panel = (ROOT / 'web/train-panel.js').read_text(encoding='utf-8')
        self.assertIn('stationYardSlots.resolveSelectedParked', train_panel)
        self.assertIn('stationYardSlots.applyThroatEase', train_panel)


if __name__ == '__main__':
    unittest.main()
