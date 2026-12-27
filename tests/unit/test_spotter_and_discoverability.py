"""Unit tests for Railfan Spotter math, curated 2 m showcase landmarks, and /llms.txt discoverability."""
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[2]


class SpotterAndDiscoverabilityUnitTest(unittest.TestCase):
    def test_spotter_geometry_solvers_and_deduplication_in_node(self):
        node_code = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');

const spotter = require(process.argv[1]);

// Load displayMotion from web/train-render.js to verify exact inverse parity.
const renderSandbox = {
  Math,
  Number,
  Array,
  Object,
  Map,
  Set,
  Boolean,
  String,
  isFinite,
  parseFloat,
  parseInt,
  toMapCoordinates: p => p,
};
vm.runInNewContext(
  fs.readFileSync(process.argv[2], 'utf-8') + '\nthis._exports = {displayMotion};',
  renderSandbox
);
const {displayMotion} = renderSandbox._exports;

// 1. Parallel track separation at 50 m radius: HSR track 12 m away vs conventional track 78 m away.
const lat0 = 31.083;
const lon0 = 121.3512;
const degLat = 1 / 111194.9266;
const degLon = degLat / Math.cos(lat0 * Math.PI / 180);

const hsrPiece = [
  [0, lon0 - 500 * degLon, lat0 + 12 * degLat],
  [500, lon0, lat0 + 12 * degLat],
  [1000, lon0 + 500 * degLon, lat0 + 12 * degLat],
];
const convPiece = [
  [0, lon0 - 500 * degLon, lat0 + 78 * degLat],
  [500, lon0, lat0 + 78 * degLat],
  [1000, lon0 + 500 * degLon, lat0 + 78 * degLat],
];

const hsr50 = spotter.projectPointToPieces([hsrPiece], lon0, lat0, 50);
const conv50 = spotter.projectPointToPieces([convPiece], lon0, lat0, 50);
const conv150 = spotter.projectPointToPieces([convPiece], lon0, lat0, 150);

assert.equal(hsr50.length, 1);
assert.ok(Math.abs(hsr50[0].distM - 12) < 0.5, `expected ~12m, got ${hsr50[0].distM}`);
assert.ok(Math.abs(hsr50[0].atM - 500) < 0.5, `expected ~500m, got ${hsr50[0].atM}`);
assert.ok(Math.abs(hsr50[0].bearing - 90) < 1.0, `expected east ~90 deg, got ${hsr50[0].bearing}`);
assert.equal(spotter.bearingToCompass(hsr50[0].bearing), '→东');
assert.equal(conv50.length, 0, '50m radius must isolate HSR track from 78m parallel conventional track');
assert.equal(conv150.length, 1);
assert.ok(Math.abs(conv150[0].distM - 78) < 0.5);

// 2. Curve pass solver: moving interpolation + station dwell detection.
const curve = [
  [36000, 0],      // 10:00:00 at 0 m
  [36020, 1000],   // 10:00:20 at 1000 m -> 50 m/s = 180 km/h
  [36140, 1000],   // dwell for 120 s at 1000 m
  [36160, 2000],   // depart at 180 km/h
];
const midPass = spotter.solveCurvePass(curve, 500);
assert.equal(midPass.length, 1);
assert.ok(Math.abs(midPass[0].passSec - 36010) < 1e-6);
assert.ok(Math.abs(midPass[0].speedKmh - 180) < 1e-6);
assert.equal(midPass[0].stopped, false);

const dwellPass = spotter.solveCurvePass(curve, 1000);
assert.ok(dwellPass.some(p => p.stopped && p.passSec === 36020 && p.dwellEndSec === 36140));

// 3. Exact closed-form inverse of displayMotion across ramp-up, cruise, and ramp-down.
const leg = {
  start: 28800,
  end: 29400,
  length: 42000,
  pieces: [[[0, lon0, lat0], [42000, lon0 + 0.4, lat0]]],
};
assert.equal(spotter.solveDisplayPass(leg.start, leg.end, leg.length, 0).passSec, leg.start);
assert.equal(spotter.solveDisplayPass(leg.start, leg.end, leg.length, leg.length).passSec, leg.end);
for (const sampleAt of [10, 350, 1800, 12000, 21000, 40200, 41850, 41990]) {
  const solved = spotter.solveDisplayPass(leg.start, leg.end, leg.length, sampleAt);
  assert.ok(solved, `solveDisplayPass failed at ${sampleAt}`);
  const forward = displayMotion(leg, solved.passSec);
  assert.ok(forward, `displayMotion returned null at ${solved.passSec}`);
  assert.ok(
    Math.abs(forward.at - sampleAt) < 0.25,
    `round-trip mismatch at ${sampleAt}: got ${forward.at}`
  );
  assert.ok(
    Math.abs(forward.speed - solved.speedKmh) < 0.25,
    `speed mismatch at ${sampleAt}: got ${solved.speedKmh} vs ${forward.speed}`
  );
}

// 4. End-to-end extraction + deduplication across adjacent 5-min tiles.
const midnight = Date.parse('2026-12-28T00:00:00+08:00');
const entries = [
  // Modeled hit in slot 120 (close, accurate)
  {
    rowType: 0,
    id: 'G1211-day',
    number: 'G1211',
    destination: '青岛北',
    serviceDate: '2026-12-28',
    midnight,
    slot: 120,
    row: [0, 'G1211-day', 0, curve, [], [], [[36500, '南京南']], [], 3],
    pieces: [hsrPiece],
  },
  // Duplicate modeled hit of same train in next tile 121 (slightly farther)
  {
    rowType: 0,
    id: 'G1211-day',
    number: 'G1211',
    destination: '青岛北',
    serviceDate: '2026-12-28',
    midnight,
    slot: 121,
    row: [0, 'G1211-day', 0, curve, [], [], [[36500, '南京南']], [], 3],
    pieces: [hsrPiece.map(([d, x, y]) => [d, x, y + 6 * degLat])],
  },
  // Estimated display leg hit for same train at same time (must lose to modeled)
  {
    rowType: 1,
    id: 'G1211-day',
    number: 'G1211',
    destination: '青岛北',
    serviceDate: '2026-12-28',
    midnight,
    slot: 120,
    row: [1, 'G1211-day', 0, 1, 35990, 36030, 'display', 1000, [], '南京南', 3],
    pieces: [hsrPiece],
  },
  // Overnight train from previous day passing at 00:10:00 of Dec 28
  {
    rowType: 0,
    id: 'Z16-night',
    number: 'Z16',
    destination: '北京',
    serviceDate: '2026-12-27',
    midnight: midnight - 86400000,
    slot: 2,
    row: [0, 'Z16-night', 1, [[86990, 0], [87010, 1000]], [], [], [[88000, '济南']], [], 2],
    pieces: [hsrPiece],
  },
];

const rawHits = spotter.extractHitsFromEntries(entries, {
  lon: lon0,
  lat: lat0,
  radiusM: 50,
  startMs: midnight,
  endMs: midnight + 86400000,
});
const deduped = spotter.dedupePassHits(rawHits);
assert.equal(deduped.length, 2, `expected 2 unique trains, got ${deduped.length}`);
assert.equal(deduped[0].number, 'Z16');
assert.equal(spotter.formatSpotClock(deduped[0].passTimeMs, midnight), '00:10:00');
assert.equal(deduped[0].osmRouted, true);
assert.equal(deduped[0].directedTrack, false);
assert.equal(deduped[1].number, 'G1211');
assert.equal(deduped[1].estimated, false);
assert.equal(deduped[1].nextStop, '南京南');
assert.ok(Math.abs(deduped[1].distM - 12) < 0.5);

// 5. URL parameter parsing & formatting (default 350m + all; optional window id + clamping).
assert.deepEqual(spotter.parseSpotParam('121.35120,31.08300'), {
  lon: 121.3512,
  lat: 31.083,
  radiusM: 350,
  windowId: 'all',
});
assert.deepEqual(spotter.parseSpotParam('121.35120,31.08300,150,around'), {
  lon: 121.3512,
  lat: 31.083,
  radiusM: 150,
  windowId: 'around',
});
assert.equal(spotter.parseSpotParam('10,20,150'), null, 'out-of-China coordinates must be rejected');
assert.equal(spotter.formatSpotParam(121.3512, 31.083, 350, 'all'), '121.35120,31.08300,350');
assert.equal(spotter.formatSpotParam(121.3512, 31.083, 50, 'morning'), '121.35120,31.08300,50,morning');

// 6. Showcase landmarks sanity + polygon ring closure.
assert.equal(spotter.SHOWCASE_LANDMARKS.length, 6);
for (const lm of spotter.SHOWCASE_LANDMARKS) {
  assert.ok(lm.lon >= 70 && lm.lon <= 140 && lm.lat >= 15 && lm.lat <= 56, `bad landmark coord: ${lm.id}`);
  assert.ok(lm.zoom >= 14 && lm.zoom <= 17, `landmark should show high-zoom 2m detail: ${lm.id}`);
}
const ring = spotter.spotterCirclePolygon(lon0, lat0, 150);
assert.equal(ring.length, 49);
assert.ok(Math.abs(ring[0][0] - ring[48][0]) < 1e-9 && Math.abs(ring[0][1] - ring[48][1]) < 1e-9);

process.stdout.write('OK\n');
"""
        proc = subprocess.run(
            ['node', '-e', node_code, str(ROOT / 'web/spotter.js'), str(ROOT / 'web/train-render.js')],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f'Node spotter tests failed:\n{proc.stderr}\n{proc.stdout}')
        self.assertEqual(proc.stdout.strip(), 'OK')

    def test_llms_txt_robots_html_and_dark_theme_wiring(self):
        llms_txt = (ROOT / 'web/llms.txt').read_text(encoding='utf-8')
        for token in (
            'https://raillive.anduinlab.com/',
            '?train=',
            '?station=',
            '?line=',
            '?spot=',
            '?view=',
            'CC BY-SA 4.0',
            'OpenStreetMap',
            '中国国家铁路集团有限公司',
        ):
            self.assertIn(token, llms_txt)
        self.assertNotIn('aiursoft.com', llms_txt.lower())

        robots_txt = (ROOT / 'web/robots.txt').read_text(encoding='utf-8')
        self.assertIn('https://raillive.anduinlab.com/llms.txt', robots_txt)

        index_html = (ROOT / 'web/index.html').read_text(encoding='utf-8')
        self.assertIn('<script defer src="./spotter.js"></script>', index_html)
        self.assertIn('id="spotter-pick-banner"', index_html)
        self.assertIn('id="showcase-strip"', index_html)

        theme_css = (ROOT / 'web/theme.css').read_text(encoding='utf-8')
        for sel in (
            ':root[data-theme=dark] .spotter-ctrl .spotter-ctrl-button',
            ':root[data-theme=dark] .spotter-pick-banner',
            ':root[data-theme=dark] .showcase-chip',
            ':root[data-theme=dark] .spotter-row',
        ):
            self.assertIn(sel, theme_css)

        theme_js = (ROOT / 'web/theme.js').read_text(encoding='utf-8')
        for layer_id in ('spotter-radius-fill', 'spotter-radius-ring', 'spotter-pin'):
            self.assertIn(f"'{layer_id}'", theme_js)


if __name__ == '__main__':
    unittest.main()
