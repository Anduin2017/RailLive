"""Unit tests for Station-to-Station (A -> B) Direct Train Search & Multi-Corridor Comparison."""
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[2]


class StationPairUnitTest(unittest.TestCase):
    def test_pair_query_parsing(self):
        node_code = r"""
const assert = require('node:assert/strict');
const sp = require(process.argv[1]);

// Explicit arrow queries
assert.deepEqual(sp.parseStationPairQuery('南京南→成都东'), {
  fromRaw: '南京南', toRaw: '成都东', explicit: true, arrow: true,
});
assert.deepEqual(sp.parseStationPairQuery('北京南 -> 上海虹桥'), {
  fromRaw: '北京南', toRaw: '上海虹桥', explicit: true, arrow: true,
});
assert.deepEqual(sp.parseStationPairQuery('VNP=>AOH'), {
  fromRaw: 'VNP', toRaw: 'AOH', explicit: true, arrow: true,
});

// Explicit Chinese preposition queries (arrow=false so standard search fallback stays safe)
assert.deepEqual(sp.parseStationPairQuery('南京南到成都东'), {
  fromRaw: '南京南', toRaw: '成都东', explicit: true, arrow: false,
});
assert.deepEqual(sp.parseStationPairQuery('广州南 至 长沙南'), {
  fromRaw: '广州南', toRaw: '长沙南', explicit: true, arrow: false,
});

// Loose space / hyphen queries
assert.deepEqual(sp.parseStationPairQuery('上海虹桥 北京南'), {
  fromRaw: '上海虹桥', toRaw: '北京南', explicit: false, arrow: false,
});
assert.deepEqual(sp.parseStationPairQuery('VNP AOH'), {
  fromRaw: 'VNP', toRaw: 'AOH', explicit: false, arrow: false,
});
assert.deepEqual(sp.parseStationPairQuery('南京南 - 成都东'), {
  fromRaw: '南京南', toRaw: '成都东', explicit: false, arrow: false,
});

// Reject single tokens, identical tokens, train numbers, and railway line names
assert.equal(sp.parseStationPairQuery('北京南'), null);
assert.equal(sp.parseStationPairQuery('东至'), null);
assert.equal(sp.parseStationPairQuery('北京南 北京南'), null);
assert.equal(sp.parseStationPairQuery('G1234'), null);
assert.equal(sp.parseStationPairQuery('G1234 北京南'), null);
assert.equal(sp.parseStationPairQuery('K10/K11 上海'), null);
assert.equal(sp.parseStationPairQuery('京沪高速线 北京南'), null);
assert.equal(sp.parseStationPairQuery('石济客专线 德州东'), null);

process.stdout.write('OK\n');
"""
        proc = subprocess.run(
            ['node', '-e', node_code, str(ROOT / 'web/station-pair-core.js')],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc.stdout.strip(), 'OK')

    def test_exact_intersection_overnight_shift_and_calendar_projection(self):
        node_code = r"""
const assert = require('node:assert/strict');
const sp = require(process.argv[1]);

const stationA = {
  id: 'NKH', name: '南京南',
  trains: [
    // Normal daytime direct train A -> B
    {id: 't1', number: 'G1974', service: 's-day', sequence: 3, origin: '上海虹桥', destination: '成都东', departure: '08:15:00', arrival: '08:12:00'},
    // Reverse train (B -> A, seqA > seqB -> must be excluded)
    {id: 't-rev', number: 'G1975', service: 's-day', sequence: 14, origin: '成都东', destination: '上海虹桥', departure: '19:00:00', arrival: '18:55:00'},
    // Overnight train departing A past midnight (25:10:00 on day 2 of origin run)
    {id: 't-night', number: 'Z122', service: 's-prev', sequence: 8, origin: '广州', destination: '成都东', departure: '25:10:00', arrival: '25:02:00'},
    // Train inactive on 2026-12-29
    {id: 't-off', number: 'D3072', service: 's-off', sequence: 2, origin: '上海虹桥', destination: '成都东', departure: '09:00:00', arrival: '08:57:00'},
    // Duplicate entry of t1
    {id: 't1', number: 'G1974', service: 's-day', sequence: 3, origin: '上海虹桥', destination: '成都东', departure: '08:15:00', arrival: '08:12:00'},
  ],
};
const stationB = {
  id: 'ICW', name: '成都东',
  trains: [
    {id: 't1', number: 'G1974', service: 's-day', sequence: 15, arrival: '18:45:00', departure: '18:45:00'},
    {id: 't-rev', number: 'G1975', service: 's-day', sequence: 1, arrival: '08:00:00', departure: '08:00:00'},
    {id: 't-night', number: 'Z122', service: 's-prev', sequence: 20, arrival: '38:30:00', departure: '38:30:00'},
    {id: 't-off', number: 'D3072', service: 's-off', sequence: 18, arrival: '21:10:00', departure: '21:10:00'},
  ],
};

const calA = {
  start: '20261201',
  end: '20261231',
  calendars: {
    's-day': '20261229,20261230',
    's-prev': '20261228',
    's-off': '20261230',
  },
};

const res = sp.intersectDirectStationTrains(stationA, stationB, calA, '2026-12-29', null);
assert.equal(res.allCount, 3);
assert.equal(res.extended, false);
assert.deepEqual(res.trains.map(t => t.id), ['t-night', 't1']);

const night = res.trains[0];
assert.equal(night.depClock, '01:10');
assert.equal(night.arrClock, '14:30');
assert.equal(night.dayDelta, 0);
assert.equal(night.originServiceDate, '2026-12-28');
assert.equal(night.fast, false);
assert.equal(sp.formatPairDuration(night.durationSec), '13h20m');

const day = res.trains[1];
assert.equal(day.depClock, '08:15');
assert.equal(day.arrClock, '18:45');
assert.equal(day.originServiceDate, '2026-12-29');
assert.equal(day.fast, true);
assert.equal(sp.formatPairDuration(day.durationSec), '10h30m');

// Post-horizon 28-day projection check
const horizon = {
  windowStartCompact: '20261204',
  horizonCompact: '20261231',
  projectMidnight: (ms) => ms - 28 * 86400000,
};
const proj = sp.intersectDirectStationTrains(stationA, stationB, calA, '2027-01-26', horizon);
assert.equal(proj.extended, true);
assert.deepEqual(proj.trains.map(t => t.id), ['t-night', 't1']);

process.stdout.write('OK\n');
"""
        proc = subprocess.run(
            ['node', '-e', node_code, str(ROOT / 'web/station-pair-core.js')],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc.stdout.strip(), 'OK')

    def test_leg_slicing_corridor_clustering_and_representative_sampling(self):
        node_code = r"""
const assert = require('node:assert/strict');
const sp = require(process.argv[1]);

// Build two geographically distinct corridors between Nanjing South (118.80, 31.97) and Chengdu East (104.14, 30.63):
// Corridor North (via Xuzhou / Zhengzhou / Xi'an): arcs north around lat 34.3
// Corridor South (via Hefei / Hankou / Chongqing): arcs south around lat 30.6
const densify = (pts, steps = 12) => {
  const out = [];
  for (let i = 0; i < pts.length - 1; i++) {
    const [x0, y0] = pts[i], [x1, y1] = pts[i + 1];
    for (let s = 0; s < steps; s++) {
      const f = s / steps;
      out.push([x0 + (x1 - x0) * f, y0 + (y1 - y0) * f]);
    }
  }
  out.push(pts[pts.length - 1]);
  return out;
};

const northGeom = densify([
  [121.32, 31.19], // Shanghai Hongqiao (before A)
  [118.80, 31.97], // Nanjing South (A)
  [117.30, 34.26], // Xuzhou East
  [113.78, 34.76], // Zhengzhou East
  [108.94, 34.38], // Xi'an North
  [104.14, 30.63], // Chengdu East (B)
], 30);
const northGeomExpress = northGeom.map(([x, y], i) => i === 60 ? [x + 0.01, y + 0.01] : [x, y]);
const southGeom = densify([
  [118.80, 31.97], // Nanjing South (A)
  [117.29, 31.80], // Hefei South
  [114.26, 30.62], // Hankou
  [106.55, 29.61], // Chongqing North
  [104.14, 30.63], // Chengdu East (B)
], 30);

const northTripSlow = {
  id: 'n1',
  osmRouted: true,
  geometry: northGeom,
  stops: [
    {id: 'AOH', name: '上海虹桥', sequence: 1, lon: 121.32, lat: 31.19},
    {id: 'NKH', name: '南京南', sequence: 2, lon: 118.80, lat: 31.97},
    {id: 'UUH', name: '徐州东', sequence: 3, lon: 117.30, lat: 34.26},
    {id: 'ZAF', name: '郑州东', sequence: 4, lon: 113.78, lat: 34.76},
    {id: 'EAY', name: '西安北', sequence: 5, lon: 108.94, lat: 34.38},
    {id: 'ICW', name: '成都东', sequence: 6, lon: 104.14, lat: 30.63},
  ],
};
const northTripFast = {
  id: 'n2',
  osmRouted: true,
  geometry: northGeomExpress,
  stops: [
    {id: 'AOH', name: '上海虹桥', sequence: 1, lon: 121.32, lat: 31.19},
    {id: 'NKH', name: '南京南', sequence: 2, lon: 118.80, lat: 31.97},
    {id: 'ZAF', name: '郑州东', sequence: 3, lon: 113.78, lat: 34.76},
    {id: 'ICW', name: '成都东', sequence: 4, lon: 104.14, lat: 30.63},
  ],
};
const southTrip = {
  id: 's1',
  osmRouted: true,
  geometry: southGeom,
  stops: [
    {id: 'NKH', name: '南京南', sequence: 1, lon: 118.80, lat: 31.97},
    {id: 'ENH', name: '合肥南', sequence: 2, lon: 117.29, lat: 31.80},
    {id: 'HKN', name: '汉口', sequence: 3, lon: 114.26, lat: 30.62},
    {id: 'CUW', name: '重庆北', sequence: 4, lon: 106.55, lat: 29.61},
    {id: 'ICW', name: '成都东', sequence: 5, lon: 104.14, lat: 30.63},
  ],
};

const legN1 = sp.sliceTripLegGeometry(northTripSlow, '南京南', '成都东', 'NKH', 'ICW', p => p);
const legN2 = sp.sliceTripLegGeometry(northTripFast, '南京南', '成都东', 'NKH', 'ICW', p => p);
const legS1 = sp.sliceTripLegGeometry(southTrip, '南京南', '成都东', 'NKH', 'ICW', p => p);

// Slicing dropped the Shanghai -> Nanjing prefix
assert.ok(Math.abs(legN1.coords[0][0] - 118.80) < 0.02);
assert.ok(Math.abs(legN1.coords[legN1.coords.length - 1][0] - 104.14) < 0.02);
assert.deepEqual(legN1.intermediateStops, ['徐州东', '郑州东', '西安北']);
assert.deepEqual(legS1.intermediateStops, ['合肥南', '汉口', '重庆北']);

// Longitudinal arc-length shift along the same trunk (~25 km shorter due to slightly trimmed
// endpoint) MUST still merge into the same corridor via symmetric transverse distance!
const northTrimmed = densify([
  [118.60, 32.25], // shifted ~35 km along the exact same line
  [117.30, 34.26],
  [113.78, 34.76],
  [108.94, 34.38],
  [104.14, 30.63],
], 30);
const legN3 = {coords: northTrimmed, mapCoords: northTrimmed, distanceKm: legN1.distanceKm - 35, intermediateStops: ['郑州东'], osmRouted: false};

// Inferred-leg stitching via displayLegs replaces null gaps cleanly and rejects unpatched gaps!
const seg0 = densify([[118.80, 31.97], [117.29, 31.80]], 12);
const seg2 = densify([[114.26, 30.62], [104.14, 30.63]], 36);
const stitchedTrip = {
  id: 'inf1',
  osmRouted: true,
  geometry: [...seg0, ...seg2],
  inferredLegs: [[0, seg0.length - 1], null, [seg0.length, seg0.length + seg2.length - 1]],
  stops: [
    {id: 'NKH', name: '南京南', sequence: 1, lon: 118.80, lat: 31.97},
    {id: 'ENH', name: '合肥南', sequence: 2, lon: 117.29, lat: 31.80},
    {id: 'HKN', name: '汉口', sequence: 3, lon: 114.26, lat: 30.62},
    {id: 'ICW', name: '成都东', sequence: 4, lon: 104.14, lat: 30.63},
  ],
};
assert.equal(sp.tripNeedsDisplayLegs(stitchedTrip, '南京南', '成都东', 'NKH', 'ICW'), true);
// Without displayLegs, missing middle leg must NOT collapse into a straight ruler chord
const unpatched = sp.sliceTripLegGeometry(stitchedTrip, '南京南', '成都东', 'NKH', 'ICW', p => p);
assert.equal(unpatched.coords.length, 0);
// With displayLegs patched in, produces complete stitched geometry!
const midPatch = densify([[117.29, 31.80], [114.26, 30.62]], 10).map(([x, y], i) => [i * 30000, x, y]);
const patched = sp.sliceTripLegGeometry({...stitchedTrip, displayLegs: [{seq: 1, path: midPatch}]}, '南京南', '成都东', 'NKH', 'ICW', p => p);
assert.ok(patched.coords.length > 35 && patched.distanceKm > 1400);

// Clustering merges n1, n2, n3 (same physical northern corridor) and separates s1 (southern corridor)
const corridors = sp.clusterCorridors([
  {tripId: 'n1', train: {durationSec: 11 * 3600, fast: true}, ...legN1},
  {tripId: 'n2', train: {durationSec: 10 * 3600, fast: true}, ...legN2},
  {tripId: 'n3', train: {durationSec: 10.2 * 3600, fast: true}, ...legN3},
  {tripId: 's1', train: {durationSec: 10.5 * 3600, fast: true}, ...legS1},
]);
assert.equal(corridors.length, 2);
assert.equal(corridors[0].sampledCount, 3);
assert.ok(corridors[0].label.includes('郑州东'));
assert.equal(corridors[1].sampledCount, 1);
assert.ok(corridors[1].label.includes('汉口'));
assert.notEqual(corridors[0].color, corridors[1].color);

// Representative sampler keeps distinct train classes and endpoints when > maxTrips
const many = [];
for (let i = 0; i < 45; i++) {
  many.push({id: `g-${i}`, number: `G${i + 1}`, origin: '北京南', destination: '上海虹桥', durationSec: 16000 + i * 120});
}
many.push({id: 'k-slow', number: 'K101', origin: '北京', destination: '上海', durationSec: 52000});
const reps = sp.selectRepresentativePairTrips(many, 16);
assert.equal(reps.length, 16);
assert.ok(reps.some(r => r.id === 'k-slow'));
assert.ok(reps.some(r => r.id === 'g-0'));

process.stdout.write('OK\n');
"""
        proc = subprocess.run(
            ['node', '-e', node_code, str(ROOT / 'web/station-pair-core.js')],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc.stdout.strip(), 'OK')

    def test_frontend_hooks_and_theme_rules(self):
        index_html = (ROOT / 'web/index.html').read_text(encoding='utf-8')
        self.assertIn('./station-pair-core.js', index_html)
        self.assertIn('./station-pair.js', index_html)
        self.assertIn('./station-pair-picker.js', index_html)
        self.assertIn('data-search-mode="pair"', index_html)
        self.assertIn('id="pair-pick-banner"', index_html)

        app_js = (ROOT / 'web/app.js').read_text(encoding='utf-8')
        self.assertIn("stationPair.parseQuery", app_js)
        self.assertIn("stationPair.openByNames", app_js)
        self.assertIn("stationPair.handleMapClick", app_js)
        self.assertIn("stationPair.clear()", app_js)
        self.assertIn("stationPairPicker.install()", app_js)
        self.assertIn("stationPairPicker.handleMapClick", app_js)

        station_view = (ROOT / 'web/station-view.js').read_text(encoding='utf-8')
        self.assertIn("['info', '车站信息']", station_view)
        self.assertIn("['reach', '通达范围']", station_view)
        self.assertIn("['timetable', '时刻表']", station_view)
        self.assertIn("['stats', '统计']", station_view)
        self.assertNotIn('open-station-pair', station_view)
        self.assertNotIn('createInlinePicker', station_view)

        app_css = (ROOT / 'web/app.css').read_text(encoding='utf-8')
        self.assertIn('.pair-corridor-card', app_css)
        self.assertIn('.pair-dual-picker', app_css)
        self.assertIn('.search-mode-tabs', app_css)
        self.assertNotIn('.station-panel-switch', app_css)

        theme_css = (ROOT / 'web/theme.css').read_text(encoding='utf-8')
        self.assertIn(':root[data-theme=dark] .pair-corridor-card', theme_css)
        self.assertIn(':root[data-theme=dark] .pair-row', theme_css)
        self.assertIn(':root[data-theme=dark] .pair-dual-row', theme_css)

    def test_dual_picker_candidate_filtering_and_keyboard_stepping(self):
        node_code = r"""
const assert = require('node:assert/strict');
const pk = require(process.argv[1]);

assert.ok(Array.isArray(pk.PAIR_HOT_PRESETS) && pk.PAIR_HOT_PRESETS.length >= 3);

const filtered = pk.filterStationCandidates([
  {id: 'NKH', name: '南京南'},
  {id: 'NJH', name: '南京'},
  {id: 'NKH', name: '南京南'}, // duplicate
  {id: 'ghost', name: '南京北', sourceOnly: true}, // sourceOnly excluded
  {id: 'ICW', name: '成都东'}, // excluded opposite station
], 'ICW', 6);
assert.deepEqual(filtered.map(s => s.id), ['NKH', 'NJH']);

// Keyboard highlight stepping wraps cleanly in both directions
assert.equal(pk.stepPickerHighlight(-1, 1, 4), 0);
assert.equal(pk.stepPickerHighlight(-1, -1, 4), 3);
assert.equal(pk.stepPickerHighlight(3, 1, 4), 0);
assert.equal(pk.stepPickerHighlight(0, -1, 4), 3);
assert.equal(pk.stepPickerHighlight(0, 1, 0), -1);

process.stdout.write('OK\n');
"""
        proc = subprocess.run(
            ['node', '-e', node_code, str(ROOT / 'web/station-pair-picker.js')],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc.stdout.strip(), 'OK')


if __name__ == '__main__':
    unittest.main()
