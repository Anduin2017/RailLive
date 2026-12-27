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

    def test_osm_diagram_exclusions_rules_and_js_leg_filtering(self):
        import collections
        import sys
        sys.path.insert(0, str(ROOT / 'tools/snapshot'))
        from osm_routing.diagram_lines import classify_diagram_exclusions

        line_meta = {
            '京沪高速线': ('高速铁路', {'京沪高速线'}),
            '石济客专线': ('高速铁路', {'石济客专线'}),
            '京沪线': ('普速铁路', {'京沪线'}),
            '贵广客运专线': ('高速铁路', {'贵广客专线'}),
            '南广线': ('快速铁路', {'南广线'}),
        }
        station_to_lines = {
            'DIP': {'京沪高速线', '石济客专线'},
            'JGK': {'京沪高速线', '济郑高速线'},
            'YSK': {'石济客专线'},  # Single-line station unique to 石济客专线
            'NJH': {'京沪线', '沪宁城际线'},
            'SZH': {'京沪线', '沪宁城际线'},
            'FOQ': {'贵广客运专线', '南广线'},
            'IZQ': {'贵广客运专线', '南广线'},
            'GYD': {'贵广客运专线'},
        }
        type_by_name = {
            '京沪高速线': collections.Counter({'HSR': 100}),
            '石济客专线': collections.Counter({'HSR': 100}),
            '京沪线': collections.Counter({'R': 100}),
            '贵广客专线': collections.Counter({'HSR': 100}),
            '南广线': collections.Counter({'RR': 100}),
        }
        obs = [
            # Genuine 京沪高速线 anchor trips on DIP->JGK (ensures DIP->JGK is NOT treated as shared with 石济)
            ('G1', 'hsr_strict', 2, 'DIP', 'JGK', ['京沪高速线'], (92.0, 20, 20, {'京沪高速线': 20})),
            ('G1', 'hsr_strict', 3, 'JGK', 'NJH', ['京沪高速线'], (600.0, 20, 20, {'京沪高速线': 20})),
            ('G2', 'hsr_strict', 2, 'DIP', 'JGK', ['京沪高速线'], (92.0, 20, 20, {'京沪高速线': 20})),
            ('G2', 'hsr_strict', 3, 'JGK', 'NJH', ['京沪高速线'], (600.0, 20, 20, {'京沪高速线': 20})),
            # 1. Parallel-corridor leak: D1603 runs 100% 石济客专线 on DIP->JGK -> MUST exclude from 京沪高速线
            ('D1603', 'mixed_emu', 4, 'DIP', 'JGK', ['京沪高速线'], (93.2, 20, 16, {'石济客专线': 16})),
            # 2. Single-line station immunity: G1194 stops at YSK (only on 石济客专线) -> NEVER exclude even if OSM hits 京沪高速
            ('G1194', 'hsr_strict', 17, 'DIP', 'YSK', ['石济客专线'], (43.8, 16, 16, {'京沪高速线': 16})),
            ('SJ_ANCHOR', 'hsr_strict', 1, 'DIP', 'YSK', ['石济客专线'], (43.8, 16, 16, {'石济客专线': 16})),
            # 3. Half-leg cross-line preservation: 45% 京沪高速 + 55% rival -> MUST NOT exclude
            ('G_HALF', 'hsr_strict', 3, 'DIP', 'JGK', ['京沪高速线'], (92.0, 20, 20, {'京沪高速线': 9, '石济客专线': 11})),
            # 4. Shared-track corridor auto-whitelist: Guiguang-anchored trips ride 南广线 on FOQ->IZQ -> MUST protect!
            ('GG1', 'hsr_strict', 1, 'GYD', 'FOQ', ['贵广客运专线'], (500.0, 20, 20, {'贵广客专线': 20})),
            ('GG1', 'hsr_strict', 2, 'FOQ', 'IZQ', ['贵广客运专线', '南广线'], (32.0, 14, 14, {'南广线': 14})),
            ('GG2', 'hsr_strict', 1, 'GYD', 'FOQ', ['贵广客运专线'], (500.0, 20, 20, {'贵广客专线': 20})),
            ('GG2', 'hsr_strict', 2, 'FOQ', 'IZQ', ['贵广客运专线', '南广线'], (32.0, 14, 14, {'南广线': 14})),
            # 5. 3% fallback leg degradation: unrouted G train on 京沪线 (with parallel HSR) excluded; unrouted conv kept!
            ('CONV_ANCHOR', 'conv', 1, 'NJH', 'SZH', ['京沪线'], (210.0, 20, 20, {'京沪线': 20})),
            ('G_FB', 'hsr_strict', 1, 'DIP', 'JGK', ['京沪线', '京沪高速线'], None),
            ('K_FB', 'conv', 1, 'DIP', 'JGK', ['京沪线', '京沪高速线'], None),
        ]
        station_to_lines['DIP'].add('京沪线')
        station_to_lines['JGK'].add('京沪线')
        excl, stats = classify_diagram_exclusions(obs, line_meta, station_to_lines, type_by_name)
        self.assertEqual(excl.get('京沪高速线', {}).get('D1603'), [4])
        self.assertNotIn('G_HALF', excl.get('京沪高速线', {}))
        self.assertNotIn('G1194', excl.get('石济客专线', {}))
        self.assertNotIn('GG1', excl.get('贵广客运专线', {}))
        self.assertEqual(excl.get('京沪线', {}).get('G_FB'), [1])
        self.assertEqual(excl.get('京沪高速线', {}).get('K_FB'), [1])
        self.assertNotIn('K_FB', excl.get('京沪线', {}))
        self.assertGreaterEqual(stats['sharedPairsProtected'], 1)

        # Verify JS buildDiagramTrains filters only the excluded leg while preserving valid legs of the same trip.
        js_check = r"""
const assert = require('node:assert/strict');
const core = require(process.argv[1]);
const stations = [
  {idx: 0, id: 'DIP', name: '德州东', km: 314},
  {idx: 1, id: 'JGK', name: '济南西', km: 406},
  {idx: 2, id: 'TAH', name: '泰安', km: 465},
];
const stationRecords = new Map([
  ['DIP', {trains: [
    {id: 'D1603', number: 'D1603', service: 'S1', sequence: 4, origin: '石家庄', destination: '济南西', arrival: '15:42:00', departure: '15:44:00'},
    {id: 'G_CROSS', number: 'G2816', service: 'S1', sequence: 4, origin: '石家庄', destination: '上海虹桥', arrival: '10:00:00', departure: '10:02:00'},
  ]}],
  ['JGK', {trains: [
    {id: 'D1603', number: 'D1603', service: 'S1', sequence: 5, origin: '石家庄', destination: '济南西', arrival: '16:21:00', departure: '16:21:00'},
    {id: 'G_CROSS', number: 'G2816', service: 'S1', sequence: 5, origin: '石家庄', destination: '上海虹桥', arrival: '10:39:00', departure: '10:42:00'},
  ]}],
  ['TAH', {trains: [
    {id: 'G_CROSS', number: 'G2816', service: 'S1', sequence: 6, origin: '石家庄', destination: '上海虹桥', arrival: '11:00:00', departure: '11:02:00'},
  ]}],
]);
const active = new Map([[0, new Set(['S1'])], [-1, new Set()], [-2, new Set()]]);
const out = core.buildDiagramTrains({
  stations, stationRecords, activeServicesByOffset: active, dateStr: '2026-12-27', railType: '高速铁路',
  excludedLegs: {D1603: [4], G_CROSS: [4]},
});
assert.equal(out.trains.some(t => t.id === 'D1603'), false, 'D1603 off-line leg must be removed completely');
const gc = out.trains.find(t => t.id === 'G_CROSS');
assert.ok(gc, 'G_CROSS genuine on-line leg JGK->TAH must be preserved');
assert.deepEqual(gc.stops.map(s => s.name), ['济南西', '泰安']);
console.log('OK');
"""
        proc = subprocess.run(
            ['node', '-e', js_check, str(ROOT / 'web/line-diagram-core.js')],
            capture_output=True, text=True, check=True,
        )
        self.assertEqual(proc.stdout.strip(), 'OK')

    def test_extract_line_stations_handles_commas_map_positions_sections_descending_and_outliers(self):
        node_code = r"""
const assert = require('node:assert/strict');
const diag = require(process.argv[1]);

// 1. Comma-formatted mileages (e.g., GTFS "1,022km", "1,665km") must not parse as 1 km.
assert.equal(diag.parseMileageKm('1,022km'), 1022);
assert.equal(diag.parseMileageKm('1,665.5 km'), 1665.5);

// 2. mapPosition-only CNRAIL line without lon/lat or mileage uses decoded coordinates, not fake 15 km/station.
const xulian = diag.extractLineStations([
  {name: '徐州东', stationId: 'UUH', mapPosition: [114.056, 35.796]},
  {name: '邳州东', stationId: 'PIU', mapPosition: [114.775, 35.853]},
  {name: '新沂南', stationId: 'XYU', mapPosition: [115.098, 35.858]},
  {name: '东海县', stationId: 'DQH', mapPosition: [115.542, 36.048]},
  {name: '连云港', stationId: 'UIH', mapPosition: [115.943, 36.141]},
]);
assert.ok(xulian.at(-1).km > 170 && xulian.at(-1).km < 230, `expected ~204 km, got ${xulian.at(-1).km}`);

// 3. Multi-section mileage reset (京哈高速线: 京沈段 0..696 -> 沈哈段 0..545).
const jingha = diag.extractLineStations([
  {name: '北京朝阳', stationId: 'IFP', section: '京沈段', mileage: '0 km', mapPosition: [113.245, 41.538]},
  {name: '沈阳', stationId: 'SYT', section: '京沈段', mileage: '696 km', mapPosition: [120.241, 43.409]},
  {name: '沈阳北', stationId: 'SBT', section: '沈哈段', mileage: '0 km', mapPosition: [120.284, 43.434]},
  {name: '哈尔滨', stationId: 'HBB', section: '沈哈段', mileage: '545 km', mapPosition: [123.531, 47.426]},
]);
assert.equal(jingha[1].km, 696);
assert.ok(jingha[2].km > 698 && jingha[2].km < 710, `expected ~701 km at Shenyang North, got ${jingha[2].km}`);
assert.ok(jingha[3].km > 1240 && jingha[3].km < 1260, `expected ~1246 km at Harbin, got ${jingha[3].km}`);

// 4. Strictly decreasing mileages (沈大线: 400 -> 381 -> 160 -> 0).
const shenda = diag.extractLineStations([
  {name: '沈阳北', stationId: 'SBT', mileage: '400 km', mapPosition: [120.284, 43.434]},
  {name: '苏家屯', stationId: 'SXT', mileage: '381 km', mapPosition: [120.201, 43.275]},
  {name: '大石桥', stationId: 'DQT', mileage: '240 km', mapPosition: [119.341, 42.247]},
  {name: '大连', stationId: 'DLT', mileage: '0 km', mapPosition: [118.453, 40.504]},
]);
assert.deepEqual(shenda.map(s => s.km), [0, 19, 160, 400]);

// 5. Isolated single-station typo (沪昆高速线 芷江 1149 km between 怀化南 1415 and 新晃西 1503).
const hukun = diag.extractLineStations([
  {name: '上海虹桥', stationId: 'AOH', mileage: '0 km', mapPosition: [118.138, 32.686]},
  {name: '怀化南', stationId: 'KAQ', mileage: '1415 km', mapPosition: [106.627, 28.962]},
  {name: '芷江', stationId: 'ZPQ', mileage: '1149 km', mapPosition: [106.289, 28.904]},
  {name: '新晃西', stationId: 'EWQ', mileage: '1503 km', mapPosition: [105.774, 28.808]},
  {name: '昆明南', stationId: 'KOM', mileage: '2252 km', mapPosition: [99.387, 26.287]},
]);
assert.equal(hukun[1].km, 1415);
assert.ok(hukun[2].km > 1425 && hukun[2].km < 1490, `outlier Zhijiang should interpolate cleanly, got ${hukun[2].km}`);
assert.equal(hukun[3].km, 1503);
assert.equal(hukun[4].km, 2252);

process.stdout.write('OK\n');
"""
        proc = subprocess.run(
            ['node', '-e', node_code, str(ROOT / 'web/line-diagram-core.js')],
            capture_output=True, text=True, check=True,
        )
        self.assertEqual(proc.stdout.strip(), 'OK')


if __name__ == '__main__':
    unittest.main()
