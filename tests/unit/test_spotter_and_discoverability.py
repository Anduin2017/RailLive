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
assert.equal(
  spotter.buildSpotShareSelection({lon: 121.3512, lat: 31.083, radiusM: 350, windowId: 'all', fromGps: true}, '2027-01-02'),
  null,
  'GPS-originated spot must not emit URL share params by default'
);
assert.deepEqual(
  spotter.buildSpotShareSelection({lon: 121.3512, lat: 31.083, radiusM: 150, windowId: 'morning', fromGps: false}, '2027-01-02'),
  {spot: '121.35120,31.08300,150,morning', date: '2027-01-02'}
);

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
            ':root[data-theme=dark] .spotter-privacy-note',
            ':root[data-theme=dark] .showcase-chip',
            ':root[data-theme=dark] .spotter-row',
        ):
            self.assertIn(sel, theme_css)

        theme_js = (ROOT / 'web/theme.js').read_text(encoding='utf-8')
        for layer_id in ('spotter-radius-fill', 'spotter-radius-ring', 'spotter-pin'):
            self.assertIn(f"'{layer_id}'", theme_js)

    def test_spotter_gps_privacy_and_route_view_source_url_allowlist(self):
        node_code = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');

// 1. Verify safeExternalUrl in web/route-view.js enforces strict http:/https: protocol allowlist.
const routeViewSrc = fs.readFileSync(process.argv[3], 'utf-8');
assert.ok(routeViewSrc.includes('safeExternalUrl(line.facts?.sourceUrl)'), 'route-view.js must sanitize sourceUrl');
const fnMatch = routeViewSrc.match(/function safeExternalUrl\([\s\S]*?\n\}/);
assert.ok(fnMatch, 'safeExternalUrl helper must exist in route-view.js');
const rvCtx = {URL};
vm.runInNewContext(fnMatch[0] + '\nthis.safeExternalUrl = safeExternalUrl;', rvCtx);
assert.equal(rvCtx.safeExternalUrl('https://www.beijing.gov.cn/a.html'), 'https://www.beijing.gov.cn/a.html');
assert.equal(rvCtx.safeExternalUrl('http://example.org/doc'), 'http://example.org/doc');
assert.equal(rvCtx.safeExternalUrl('javascript:alert(1)'), '');
assert.equal(rvCtx.safeExternalUrl('JAVASCRIPT:alert(1)'), '');
assert.equal(rvCtx.safeExternalUrl('data:text/html,<script>alert(1)</script>'), '');
assert.equal(rvCtx.safeExternalUrl('file:///etc/passwd'), '');
assert.equal(rvCtx.safeExternalUrl('/relative/path'), '');
assert.equal(rvCtx.safeExternalUrl(''), '');
assert.equal(rvCtx.safeExternalUrl(null), '');

// 2. Verify live railSpotter + app.js syncShareState GPS privacy flow.
const appSrc = fs.readFileSync(process.argv[2], 'utf-8');
const syncMatch = appSrc.match(/function syncShareState\([\s\S]*?\n\}/);
assert.ok(syncMatch, 'syncShareState must exist in app.js');

function makeNode(tag, text = '', className = '') {
  const node = {
    tagName: tag.toUpperCase(),
    textContent: text || '',
    className: className || '',
    id: '',
    children: [],
    dataset: {},
    attrs: {},
    style: {setProperty() {}},
    isConnected: true,
    append(...kids) {
      for (const k of kids) {
        this.children.push(k);
        k.parentNode = this;
      }
    },
    replaceChildren() { this.children = []; },
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return this.attrs[k] ?? null; },
    click() { if (this.onclick) this.onclick(); },
  };
  return node;
}

function findAll(root, pred, out = []) {
  if (pred(root)) out.push(root);
  for (const child of root.children || []) findAll(child, pred, out);
  return out;
}

const panel = makeNode('div');
const locationObj = {href: 'https://raillive.anduinlab.com/'};
const historyCalls = [];
const sandbox = {
  Math, Number, Array, Object, Map, Set, Boolean, String, Date, URL, AbortController,
  performance: {now: () => 1000},
  isFinite, parseFloat, parseInt,
  defaultPageTitle: '中国铁路实况',
  pageBrandSuffix: ' · 中国铁路实况',
  shareQueryKeys: ['trip', 'train', 'station', 'line', 'q', 'spot', 'date', 'from', 'to', 'diagram'],
  location: locationObj,
  history: {
    replaceState(_s, _t, url) {
      locationObj.href = String(url);
      historyCalls.push(locationObj.href);
    },
  },
  document: {
    title: '',
    querySelector(sel) {
      if (sel === '#spotter-body') return findAll(panel, n => n.id === 'spotter-body')[0] || null;
      return null;
    },
    createElement(tag) { return makeNode(tag); },
    addEventListener() {},
  },
  window: {},
  panel,
  panelVersion: 0,
  route: {type: 'FeatureCollection', features: []},
  map: {
    getSource() { return null; },
    getCanvas() { return {style: {}}; },
    getZoom() { return 15; },
    easeTo() {},
  },
  trainClasses: {},
  ordinaryTrainColor: '#1f7a5a',
  toMapCoordinates: p => p,
  fromMapCoordinates: (x, y) => [x, y],
  mapPadding: () => ({top: 0, right: 0, bottom: 0, left: 0}),
  clearStationHighlight() {},
  refreshRoute() {},
  section() { panel.replaceChildren(); },
  setPanelWindow() {},
  clearMapSelection() {},
  el(tag, text, parent, cls) {
    const n = makeNode(tag, text, cls);
    if (parent) parent.append(n);
    return n;
  },
  action(parent, label, handler, cls) {
    const btn = makeNode('button', label, cls);
    btn.onclick = handler;
    if (parent) parent.append(btn);
    return btn;
  },
  liveTimeline: {
    time: () => Date.parse('2027-01-02T08:30:00+08:00'),
    iso: () => '2027-01-02T08:30:00+08:00',
    midnight: () => Date.parse('2027-01-02T00:00:00+08:00'),
    detachTrip() {},
    attachBoard() {},
  },
  spaceTime: {
    async loadSpotRange() {},
  },
  gpsLocate: {
    state: 'tracking',
    position: {lon: 121.49012, lat: 31.23456},
    onUpdate() { return () => {}; },
  },
};
sandbox.window = sandbox;

vm.runInNewContext(syncMatch[0], sandbox);
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf-8'), sandbox);

(async () => {
  const rs = sandbox.window.railSpotter;
  assert.ok(rs, 'railSpotter must initialize in browser-like window');

  // Step A: Map-picked spot writes ?spot= normally.
  await rs.openSpot(121.3512, 31.083, 350, {trackName: '沪昆线'});
  assert.ok(locationObj.href.includes('spot=121.35120%2C31.08300%2C350'), `expected spot param, got ${locationObj.href}`);
  assert.equal(rs.active.fromGps, false);

  // Step B: Clicking "当前 GPS" scrubs the old ?spot=, never writes GPS coords, and keeps panel active.
  const gpsBtn = findAll(panel, n => n.tagName === 'BUTTON' && n.textContent === '当前 GPS')[0];
  assert.ok(gpsBtn, '当前 GPS button must be rendered');
  gpsBtn.click();
  await new Promise(r => setImmediate(r));
  assert.ok(rs.active, 'GPS spot must stay active and not be cleared by syncShareState');
  assert.equal(rs.active.fromGps, true);
  assert.ok(!locationObj.href.includes('spot='), `GPS spot leaked into URL: ${locationObj.href}`);
  assert.ok(!locationObj.href.includes('121.49012'), `GPS lon leaked into URL: ${locationObj.href}`);
  assert.ok(
    findAll(panel, n => n.className === 'spotter-privacy-note').length === 1,
    'privacy notice must be shown for local GPS spot'
  );

  // Step C: Changing radius and window while on GPS spot keeps URL clean.
  const r150 = findAll(panel, n => n.tagName === 'BUTTON' && n.textContent === '150m')[0];
  assert.ok(r150, '150m chip must exist');
  r150.click();
  await new Promise(r => setImmediate(r));
  const morning = findAll(panel, n => n.tagName === 'BUTTON' && n.textContent === '上午')[0];
  assert.ok(morning, '上午 chip must exist');
  morning.click();
  await new Promise(r => setImmediate(r));
  assert.equal(rs.active.radiusM, 150);
  assert.equal(rs.active.windowId, 'morning');
  assert.ok(!locationObj.href.includes('spot='), `radius/window change leaked GPS into URL: ${locationObj.href}`);

  // Step D: Explicit opt-in button writes shareable ?spot= URL.
  const shareBtn = findAll(panel, n => n.tagName === 'BUTTON' && n.textContent === '写入分享链接')[0];
  assert.ok(shareBtn, 'explicit opt-in share button must exist');
  shareBtn.click();
  assert.equal(rs.active.fromGps, false);
  assert.ok(
    locationObj.href.includes('spot=121.49012%2C31.23456%2C150%2Cmorning'),
    `opt-in share should write spot param, got ${locationObj.href}`
  );
  assert.equal(findAll(panel, n => n.className === 'spotter-privacy-note').length, 0);

  // Step E: Navigating away (syncShareState(null)) still clears active spotter as before.
  sandbox.syncShareState(null);
  assert.equal(rs.active, null, 'syncShareState(null) must still clear active spotter');

  process.stdout.write('OK\n');
})().catch(err => {
  console.error(err);
  process.exit(1);
});
"""
        proc = subprocess.run(
            [
                'node', '-e', node_code,
                str(ROOT / 'web/spotter.js'),
                str(ROOT / 'web/app.js'),
                str(ROOT / 'web/route-view.js'),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f'Node GPS privacy / sourceUrl test failed:\n{proc.stderr}\n{proc.stdout}')
        self.assertEqual(proc.stdout.strip(), 'OK')


if __name__ == '__main__':
    unittest.main()
