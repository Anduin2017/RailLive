"""Pure unit tests for Split-Screen Diagram Mirror (#4), Dispatch Theater Mode & Light Trails (#5),
and Station Direct-Train Isochrone Reachability Wave (#6)."""
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[2]


class MirrorTheaterIsochroneUnitTest(unittest.TestCase):
    def test_split_diagram_mirror_projection_and_crossing_detection(self):
        node_code = r"""
const assert = require('node:assert/strict');
const mirror = require(process.argv[1]);

const approx = (a, b, eps = 1e-4) => assert.ok(Math.abs(a - b) <= eps, `expected ${a} ~= ${b}`);

const stations = [
  {id: 'VNP', name: '北京南', km: 0, lon: 116.378, lat: 39.865},
  {id: 'JGK', name: '济南西', km: 406, lon: 116.891, lat: 36.668},
  {id: 'NKH', name: '南京南', km: 1023, lon: 118.798, lat: 31.969},
  {id: 'AOH', name: '上海虹桥', km: 1318, lon: 121.320, lat: 31.194}
];

// 1. Midpoint km interpolation + nearest station lookup
const mid = mirror.interpolateLineGeoAtKm(stations, 203, null, p => p);
assert.ok(mid);
approx(mid.lon, (116.378 + 116.891) / 2);
approx(mid.lat, (39.865 + 36.668) / 2);
assert.equal(mid.nearestStation.name, '北京南');

// Track snapping pulls interpolated coordinate cleanly onto curved track geometry within 15km
const curvedTrack = [[[116.65, 38.28], [116.66, 38.25]]];
const snapped = mirror.interpolateLineGeoAtKm(stations, 203, curvedTrack, p => p);
assert.ok(snapped.mapCoord[0] >= 116.649 && snapped.mapCoord[0] <= 116.661);

// 2. Inverse Y -> km mapping
const layout = {width: 1000, height: 420, left: 100, right: 20, top: 30, bottom: 10, padY: 10};
approx(mirror.kmFromDiagramY(40, layout, 1318), 0);
approx(mirror.kmFromDiagramY(400, layout, 1318), 1318);
approx(mirror.kmFromDiagramY(220, layout, 1318), 659);

// 3. Meet & overtake crossing detection in (time, km) space
const xOfTime = t => 100 + (t / 86400) * 880;
const yOfKm = k => 40 + (k / 1318) * 360;
const trains = [
  {key: 'G1', number: 'G1', dir: 'down', segments: [{t0: 7 * 3600, km0: 0, t1: 11 * 3600, km1: 1318}]},
  {key: 'G2', number: 'G2', dir: 'up', segments: [{t0: 7 * 3600, km0: 1318, t1: 11 * 3600, km1: 0}]},
  {key: 'K10', number: 'K10', dir: 'down', segments: [{t0: 6 * 3600, km0: 0, t1: 14 * 3600, km1: 1318}]}
];
// Meet at (9:00, 659km)
const meetX = xOfTime(9 * 3600);
const meetY = yOfKm(659);
const meet = mirror.findDiagramCrossing(trains, meetX + 2, meetY - 1, xOfTime, yOfKm, 14);
assert.ok(meet);
assert.equal(meet.kind, 'meet');
approx(meet.timeSec, 9 * 3600, 1);
approx(meet.km, 659, 0.5);

// Overtake between G1 (down, faster) and K10 (down, slower): t=8:00, km=329.5
const ovX = xOfTime(8 * 3600);
const ovY = yOfKm(329.5);
const overtake = mirror.findDiagramCrossing([trains[0], trains[2]], ovX - 1, ovY + 2, xOfTime, yOfKm, 14);
assert.ok(overtake);
assert.equal(overtake.kind, 'overtake');
approx(overtake.timeSec, 8 * 3600, 1);

process.stdout.write('OK\n');
"""
        proc = subprocess.run(
            ['node', '-e', node_code, str(ROOT / 'web/line-diagram-mirror.js')],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc.stdout.strip(), 'OK')

    def test_theater_mode_speed_cycle_trails_and_shortcuts(self):
        node_code = r"""
const assert = require('node:assert/strict');
const th = require(process.argv[1]);
const qa = require(process.argv[2]);

// 1. Speed cycling 1 -> 4 -> 8 -> 16 -> 32 -> 1
assert.equal(th.cycleTheaterSpeed(1), 4);
assert.equal(th.cycleTheaterSpeed(4), 8);
assert.equal(th.cycleTheaterSpeed(8), 16);
assert.equal(th.cycleTheaterSpeed(16), 32);
assert.equal(th.cycleTheaterSpeed(32), 1);

// 2. Trail wake length scales smoothly with playback speed & train speed (extending well past 418m consists)
const len1x = th.computeTrailLengthMeters(1, 300);
const len16x = th.computeTrailLengthMeters(16, 300);
assert.ok(len1x >= 1100 && len16x > len1x && len16x <= 6000);

// 3. Light trail generator emits 3 tapered bands, skips parked trains, and truncates seam jumps
const head = {type: 'Feature', properties: {prefix: 'G', parked: false, opacity: 1}};
const smoothCurve = d => [118.8 + d / 111320, 32.0];
const segs = th.buildTrainLightTrailFeatures(head, 5000, smoothCurve, 8, 300);
assert.equal(segs.length, 3);
assert.ok(segs[0].properties.opacity > segs[1].properties.opacity);
assert.ok(segs[1].properties.opacity > segs[2].properties.opacity);
assert.equal(segs[0].properties.prefix, 'G');

// Parked train produces 0 trail features
assert.deepEqual(
  th.buildTrainLightTrailFeatures({properties: {prefix: 'G', parked: true}}, 5000, smoothCurve, 8, 0),
  []
);

// Discontinuous seam jump (>2km instant leap) must truncate cleanly instead of drawing straight teleport line
const seamCurve = d => d < 4200 ? [120.5, 34.0] : [118.8 + d / 111320, 32.0];
const seamSegs = th.buildTrainLightTrailFeatures(head, 5000, seamCurve, 16, 300);
for (const s of seamSegs) {
  for (const pt of s.geometry.coordinates) {
    assert.ok(pt[0] < 119.5, `unexpected teleport jump coord ${pt}`);
  }
}

// 4. Hotkey F toggles theater mode; Escape exits theater mode before closing sidebar
assert.deepEqual(qa.resolveShortcutAction({key: 'f'}, {}), {action: 'toggle-theater'});
assert.deepEqual(qa.resolveShortcutAction({key: 'F'}, {}), {action: 'toggle-theater'});
assert.equal(qa.resolveShortcutAction({key: 'f', ctrlKey: true}, {}), null);
assert.deepEqual(qa.resolveShortcutAction({key: 'Escape'}, {theaterMode: true, panelWindow: 'info'}), {action: 'exit-theater'});

process.stdout.write('OK\n');
"""
        proc = subprocess.run(
            ['node', '-e', node_code, str(ROOT / 'web/theater-mode.js'), str(ROOT / 'web/quick-access.js')],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc.stdout.strip(), 'OK')

    def test_station_isochrone_planner_aggregator_and_bands(self):
        node_code = r"""
const assert = require('node:assert/strict');
const iso = require(process.argv[1]);

// 1. Band classification
assert.equal(iso.classifyIsochroneBand(1800).id, '1h');
assert.equal(iso.classifyIsochroneBand(5400).id, '2h');
assert.equal(iso.classifyIsochroneBand(12000).id, '4h');
assert.equal(iso.classifyIsochroneBand(20000).id, '8h');
assert.equal(iso.classifyIsochroneBand(40000).id, 'overnight');

// 2. Representative trip selector filters active service & balances destinations
const calls = [
  {id: 't1', number: 'G1', service: 'S1', sequence: 1, destination: '上海虹桥', departure: '08:00:00'},
  {id: 't2', number: 'K10', service: 'S1', sequence: 5, destination: '上海虹桥', departure: '09:00:00'},
  {id: 't3', number: 'G99', service: 'OLD', sequence: 1, destination: '北京南', departure: '10:00:00'},
  {id: 't4', number: 'G2', service: 'S1', sequence: 1, destination: '杭州东', departure: '08:30:00'},
  {id: 't5', number: 'G3', service: 'S1', sequence: 9, destination: '南京南', departure: '09:00:00'} // origin itself -> excluded
];
const picked = iso.selectIsochroneRepresentativeTrips(calls, '南京南', new Set(['S1']), 10);
assert.deepEqual(picked.map(t => t.id).sort(), ['t1', 't2', 't4']);

// 3. Trip accumulation & fast vs conv filtering + slider threshold
const reach = new Map();
iso.mergeTripIntoReachMap(reach, '南京南', {
  id: 't1', number: 'G1',
  stops: [
    {id: 'NKH', name: '南京南', departure: '08:00:00', lon: 118.80, lat: 31.97},
    {id: 'OHH', name: '苏州北', arrival: '08:45:00', departure: '08:47:00', lon: 120.64, lat: 31.42},
    {id: 'AOH', name: '上海虹桥', arrival: '09:12:00', departure: '09:12:00', lon: 121.32, lat: 31.19}
  ]
}, '2026-12-28', p => p);
iso.mergeTripIntoReachMap(reach, '南京南', {
  id: 't2', number: 'Z21',
  stops: [
    {id: 'NKH', name: '南京南', departure: '09:00:00', lon: 118.80, lat: 31.97},
    {id: 'AOH', name: '上海虹桥', arrival: '12:30:00', departure: '12:30:00', lon: 121.32, lat: 31.19},
    {id: 'LSO', name: '拉萨', arrival: '45:00:00', departure: '45:00:00', lon: 91.07, lat: 29.63}
  ]
}, '2026-12-28', p => p);

const origin = {id: 'NKH', name: '南京南', coord: [118.80, 31.97]};
// Within 2h (all): Suzhou North (45m) & Shanghai Hongqiao (1h12m) visible; Lhasa (36h) hidden!
const v2h = iso.buildIsochroneView(origin, reach, 2, 'all');
assert.equal(v2h.stats.visibleCount, 2);
assert.equal(v2h.stats.bandCounts['1h'], 1);
assert.equal(v2h.stats.bandCounts['2h'], 1);
assert.equal(v2h.stats.fastest.name, '苏州北');

// Within 2h (conv only): 0 stations (Z21 takes 3.5h to Shanghai Hongqiao)
const v2hConv = iso.buildIsochroneView(origin, reach, 2, 'conv');
assert.equal(v2hConv.stats.visibleCount, 0);

// Full direct (13 = Infinity, all): all 3 stations including overnight Lhasa visible!
const vAll = iso.buildIsochroneView(origin, reach, 13, 'all');
assert.equal(vAll.stats.visibleCount, 3);
assert.equal(vAll.stats.bandCounts.overnight, 1);

process.stdout.write('OK\n');
"""
        proc = subprocess.run(
            ['node', '-e', node_code, str(ROOT / 'web/station-isochrone.js')],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc.stdout.strip(), 'OK')

    def test_index_html_wires_new_modules_without_manual_cache_busters(self):
        html = (ROOT / 'web/index.html').read_text(encoding='utf-8')
        for name in ('theater-mode.js', 'station-isochrone.js', 'line-diagram-mirror.js'):
            self.assertIn(f'<script defer src="./{name}"></script>', html)
            self.assertNotIn(f'{name}?v=', html)
        self.assertIn('id="live-theater-btn"', html)
        self.assertIn('id="map-light-trails"', html)
        self.assertIn('<kbd>F</kbd>', html)


if __name__ == '__main__':
    unittest.main()
