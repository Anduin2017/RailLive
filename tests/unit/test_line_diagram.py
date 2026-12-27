"""Unit tests for pure-frontend single-line Time-Distance Running Diagram."""
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[2]


class LineDiagramUnitTest(unittest.TestCase):
    def test_line_diagram_math_overnight_wrap_and_hit_testing_in_node(self):
        node_code = r"""
const assert = require('node:assert/strict');
const diag = require(process.argv[1]);

// 1. Station extraction: skips 32-char hex junctions, deduplicates, and interpolates missing mileage.
const rawPoints = [
  {name: '济南', stationId: 'JNK', mileage: '0 km', lon: 116.99, lat: 36.67},
  {name: '五里堂所', stationId: '1fd01d5b5a944dddbb983791c12f05c7', mileage: '32 km', lon: 117.30, lat: 36.70},
  {name: '章丘', stationId: 'ZTK', mileage: '49 km', lon: 117.53, lat: 36.72},
  {name: '周村东', stationId: 'ZCK', mileage: null, lon: 117.80, lat: 36.76},
  {name: '淄博', stationId: 'ZBK', mileage: '110 km', lon: 118.06, lat: 36.80},
  {name: '淄博', stationId: 'ZBK', mileage: '110 km', lon: 118.06, lat: 36.80}, // duplicate
];
const stations = diag.extractLineStations(rawPoints);
assert.equal(stations.length, 4, 'must skip hex junction and duplicate station');
assert.deepEqual(stations.map(s => s.id), ['JNK', 'ZTK', 'ZCK', 'ZBK']);
assert.equal(stations[0].km, 0);
assert.equal(stations[1].km, 49);
assert.ok(stations[2].km > 70 && stations[2].km < 90, `interpolated km should sit mid-way, got ${stations[2].km}`);
assert.equal(stations[3].km, 110);

// 2. Build running diagram trains: express nonstop + local with dwell + up train + detour rejection + overnight wrap.
const testStations = [
  {idx: 0, id: 'A', name: '北京南', km: 0, hasMileage: true},
  {idx: 1, id: 'B', name: '济南西', km: 406, hasMileage: true},
  {idx: 2, id: 'C', name: '南京南', km: 1023, hasMileage: true},
  {idx: 3, id: 'D', name: '上海虹桥', km: 1318, hasMileage: true},
];
const records = new Map([
  ['A', {id: 'A', trains: [
    // G1 express down (A -> C -> D, skipping B, with seq=1,2,3)
    {id: 'G1', number: 'G1', service: 'S1', sequence: 1, origin: '北京南', destination: '上海虹桥', arrival: null, departure: '07:00:00'},
    // G2 up (D -> C -> B -> A)
    {id: 'G2', number: 'G2', service: 'S1', sequence: 4, origin: '上海虹桥', destination: '北京南', arrival: '13:30:00', departure: null},
    // Detour train with seq jump 1 -> 8 (must be rejected)
    {id: 'DETOUR', number: 'G999', service: 'S1', sequence: 1, origin: '北京南', destination: '上海虹桥', arrival: null, departure: '08:00:00'},
    // Overnight Z16 departing Dec 27 at 23:00 -> B at 26:00 (02:00 Dec 28) -> C at 31:00 (07:00 Dec 28)
    {id: 'Z16', number: 'Z16', service: 'SY', sequence: 1, origin: '北京', destination: '上海', arrival: null, departure: '23:00:00'},
  ]}],
  ['B', {id: 'B', trains: [
    {id: 'G2', number: 'G2', service: 'S1', sequence: 3, origin: '上海虹桥', destination: '北京南', arrival: '11:55:00', departure: '11:58:00'},
    {id: 'Z16', number: 'Z16', service: 'SY', sequence: 2, origin: '北京', destination: '上海', arrival: '26:00:00', departure: '26:10:00'},
  ]}],
  ['C', {id: 'C', trains: [
    {id: 'G1', number: 'G1', service: 'S1', sequence: 2, origin: '北京南', destination: '上海虹桥', arrival: '10:15:00', departure: '10:17:00'},
    {id: 'G2', number: 'G2', service: 'S1', sequence: 2, origin: '上海虹桥', destination: '北京南', arrival: '10:00:00', departure: '10:03:00'},
    {id: 'Z16', number: 'Z16', service: 'SY', sequence: 3, origin: '北京', destination: '上海', arrival: '31:00:00', departure: null},
  ]}],
  ['D', {id: 'D', trains: [
    {id: 'G1', number: 'G1', service: 'S1', sequence: 3, origin: '北京南', destination: '上海虹桥', arrival: '11:28:00', departure: null},
    {id: 'G2', number: 'G2', service: 'S1', sequence: 1, origin: '上海虹桥', destination: '北京南', arrival: null, departure: '08:50:00'},
    {id: 'DETOUR', number: 'G999', service: 'S1', sequence: 8, origin: '北京南', destination: '上海虹桥', arrival: '15:00:00', departure: null},
  ]}],
]);

const activeByOffset = new Map([
  [0, new Set(['S1'])],
  [-1, new Set(['SY'])],
  [-2, new Set()],
]);

const built = diag.buildDiagramTrains({
  stations: testStations,
  stationRecords: records,
  activeServicesByOffset: activeByOffset,
  dateStr: '2026-12-28',
  railType: '高速铁路',
  fastCheckFn: num => num.startsWith('G'),
});

assert.equal(built.totalKm, 1318);
assert.equal(built.stats.total, 3, 'DETOUR must be excluded while G1, G2, and wrapped Z16 remain');
assert.equal(built.stats.down, 2);
assert.equal(built.stats.up, 1);
assert.equal(built.stats.fast, 2);
assert.equal(built.stats.conv, 1);
assert.equal(built.defaultFilter, 'fast', 'HSR line should default to fast trains');

const g1 = built.trains.find(t => t.id === 'G1');
assert.ok(g1 && g1.dir === 1 && g1.stopCount === 3);
assert.ok(g1.segments.some(s => s.dwell && s.km0 === 1023 && s.t0 === 10 * 3600 + 15 * 60 && s.t1 === 10 * 3600 + 17 * 60));

const z16 = built.trains.find(t => t.id === 'Z16');
assert.ok(z16 && z16.serviceDate === '2026-12-27' && z16.isFast === false);
// Overnight Z16 segment A(23:00 prev = -3600s, km=0) -> B(02:00 = 7200s, km=406) must clip cleanly at t=0!
const firstSeg = z16.segments[0];
assert.equal(firstSeg.t0, 0);
assert.ok(Math.abs(firstSeg.km0 - (406 / 3)) < 0.5, `expected midnight crossing at ~135.3km, got ${firstSeg.km0}`);

// 3. Geometric hit testing in screen coordinates.
const xOfTime = t => 100 + (t / 86400) * 800;
const yOfKm = km => 30 + (km / 1318) * 500;
const midT = (7 * 3600 + 10 * 3600 + 15 * 60) / 2;
const midKm = 1023 / 2;
const hit = diag.hitTestDiagram(built.trains, xOfTime(midT), yOfKm(midKm), xOfTime, yOfKm, 8);
assert.equal(hit?.id, 'G1');
const miss = diag.hitTestDiagram(built.trains, xOfTime(20 * 3600), yOfKm(500), xOfTime, yOfKm, 8);
assert.equal(miss, null);

// 4. Adaptive time grid (10-min 十分格 when zoomed <= 5h).
assert.equal(diag.chooseTimeStep(4 * 3600).minor, 600);
assert.equal(diag.chooseTimeStep(4 * 3600).showTenMin, true);
assert.equal(diag.chooseTimeStep(24 * 3600).showTenMin, false);
assert.equal(diag.formatDiagramClock(3665, true), '01:01:05');

process.stdout.write('OK\n');
"""
        proc = subprocess.run(
            ['node', '-e', node_code, str(ROOT / 'web/line-diagram-core.js')],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f'Node line-diagram tests failed:\n{proc.stderr}\n{proc.stdout}')
        self.assertEqual(proc.stdout.strip(), 'OK')

    def test_html_css_and_llms_txt_wiring_for_line_diagram(self):
        index_html = (ROOT / 'web/index.html').read_text(encoding='utf-8')
        self.assertIn('<link rel="stylesheet" href="./line-diagram.css">', index_html)
        self.assertIn('<script defer src="./line-diagram-core.js"></script>', index_html)
        self.assertIn('<script defer src="./line-diagram.js"></script>', index_html)

        diag_css = (ROOT / 'web/line-diagram.css').read_text(encoding='utf-8')
        for sel in (
            ':root[data-theme=dark] .line-diagram-open-btn',
            ':root[data-theme=dark] .diagram-toolbar',
            ':root[data-theme=dark] .diagram-inspector',
            '@media (max-width: 680px)',
        ):
            self.assertIn(sel, diag_css)

        llms_txt = (ROOT / 'web/llms.txt').read_text(encoding='utf-8')
        self.assertIn('&diagram=1', llms_txt)
        self.assertIn('单线斜线运行图', llms_txt)
        self.assertNotIn('aiursoft.com', llms_txt.lower())


if __name__ == '__main__':
    unittest.main()
