"""Pure unit tests for local favorites, recent history, keyboard shortcuts, and trip-to-diagram linkage."""
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[2]


class QuickAccessAndTripDiagramUnitTest(unittest.TestCase):
    def test_favorites_recent_and_shortcuts_logic(self):
        node_code = r"""
const assert = require('node:assert/strict');
const qa = require(process.argv[1]);

// 1. Normalization & deduplication
assert.equal(qa.normalizeQuickItem(null), null);
assert.equal(qa.normalizeQuickItem({kind: 'invalid', id: '1', label: 'X'}), null);
assert.equal(qa.normalizeQuickItem({kind: 'train', id: '', label: 'G1'}), null);
const g1 = qa.normalizeQuickItem({kind: 'train', id: '24000000G10R', label: 'G1', sub: '北京南 → 上海虹桥'});
assert.deepEqual(g1, {kind: 'train', id: '24000000G10R', label: 'G1', sub: '北京南 → 上海虹桥'});

// 2. Favorite toggle & max cap
let favs = [];
let res = qa.toggleFavoriteList(favs, g1, 3, 100);
assert.equal(res.favorited, true);
assert.equal(res.list.length, 1);
favs = res.list;

const bjn = {kind: 'station', id: 'VNP', label: '北京南', sub: '北京'};
const jh = {kind: 'line', id: '京沪高速线', label: '京沪高速线', sub: '北京南 → 上海虹桥'};
const d1603 = {kind: 'train', id: '26000D16030P', label: 'D1603', sub: '石家庄 → 济南西'};
favs = qa.toggleFavoriteList(favs, bjn, 3, 200).list;
favs = qa.toggleFavoriteList(favs, jh, 3, 300).list;
assert.equal(favs.length, 3);
// Adding 4th trims oldest (g1)
favs = qa.toggleFavoriteList(favs, d1603, 3, 400).list;
assert.equal(favs.length, 3);
assert.equal(favs[0].id, '26000D16030P');
assert.equal(favs.some(x => x.id === g1.id), false);

// Toggle existing removes it
res = qa.toggleFavoriteList(favs, jh, 3, 500);
assert.equal(res.favorited, false);
assert.equal(res.list.length, 2);

// 3. Recent MRU order & dedup
let rec = [];
rec = qa.recordRecentList(rec, g1, 3, 10);
rec = qa.recordRecentList(rec, bjn, 3, 20);
rec = qa.recordRecentList(rec, g1, 3, 30);
assert.equal(rec.length, 2);
assert.equal(rec[0].id, g1.id);
assert.equal(rec[1].id, bjn.id);

// 4. Keyboard shortcuts: safe isolation when typing, composing, in dialog, or holding modifiers
assert.deepEqual(qa.resolveShortcutAction({key: '/'}, {}), {action: 'focus-search'});
assert.deepEqual(qa.resolveShortcutAction({key: 'n'}, {}), {action: 'jump-live'});
assert.deepEqual(qa.resolveShortcutAction({key: 'N'}, {}), {action: 'jump-live'});
assert.deepEqual(qa.resolveShortcutAction({key: 't'}, {}), {action: 'toggle-theme'});
assert.deepEqual(qa.resolveShortcutAction({key: 'h'}, {}), {action: 'toggle-trains'});
assert.deepEqual(qa.resolveShortcutAction({key: 'c'}, {}), {action: 'toggle-clock'});
assert.deepEqual(qa.resolveShortcutAction({key: '?'}, {}), {action: 'toggle-help'});
assert.deepEqual(qa.resolveShortcutAction({key: '['}, {}), {action: 'step-time', deltaSec: -300});
assert.deepEqual(qa.resolveShortcutAction({key: ']'}, {}), {action: 'step-time', deltaSec: 300});
assert.deepEqual(qa.resolveShortcutAction({key: '{', shiftKey: true}, {}), {action: 'step-time', deltaSec: -1800});
assert.deepEqual(qa.resolveShortcutAction({key: '}', shiftKey: true}, {}), {action: 'step-time', deltaSec: 1800});

// Must NOT hijack browser shortcuts (Ctrl+T, Cmd+N, Alt+H), IME composing, or inputs/dialogs
assert.equal(qa.resolveShortcutAction({key: 't', ctrlKey: true}, {}), null);
assert.equal(qa.resolveShortcutAction({key: 'n', metaKey: true}, {}), null);
assert.equal(qa.resolveShortcutAction({key: 'h', altKey: true}, {}), null);
assert.equal(qa.resolveShortcutAction({key: 't', isComposing: true}, {}), null);
assert.equal(qa.resolveShortcutAction({key: 't', repeat: true}, {}), null);
assert.equal(qa.resolveShortcutAction({key: 'h'}, {inEditable: true}), null);
assert.equal(qa.resolveShortcutAction({key: '/'}, {inEditable: true}), null);
assert.equal(qa.resolveShortcutAction({key: 'n'}, {inDialog: true}), null);

// Escape precedence: dialog / spotter pick stay untouched; search query blurs; open panel closes
assert.equal(qa.resolveShortcutAction({key: 'Escape'}, {inDialog: true, panelWindow: 'info'}), null);
assert.equal(qa.resolveShortcutAction({key: 'Escape'}, {pickingSpot: true, panelWindow: 'info'}), null);
assert.deepEqual(qa.resolveShortcutAction({key: 'Escape'}, {queryFocused: true, panelWindow: 'search'}), {action: 'blur-search'});
assert.deepEqual(qa.resolveShortcutAction({key: 'Escape'}, {panelWindow: 'info'}), {action: 'close-panel'});
assert.equal(qa.resolveShortcutAction({key: 'Escape'}, {panelWindow: 'closed'}), null);

process.stdout.write('OK\n');
"""
        proc = subprocess.run(
            ['node', '-e', node_code, str(ROOT / 'web/quick-access.js')],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc.stdout.strip(), 'OK')

    def test_trip_diagram_line_ranking_and_focus_selection(self):
        node_code = r"""
const assert = require('node:assert/strict');
const core = require(process.argv[1]);

// 1. Rank lines from matched path sections, filter < 5km artifacts, and prune subsumed shared corridors
const fakeTrip = {
  id: '24000000G10R',
  motionLines: [{name: '京沪高速线'}, {name: '沪宁城际线'}, {name: '石济客专线'}, {name: '宁杭高速线'}],
  matchedPath: {path: {length: 1450000}},
  stops: []
};
const fakeSections = () => [
  {start: 0, end: 1200000, ratio: 1.0, line: {name: '京沪高速线'}},
  {start: 1200000, end: 1310000, ratio: 1.0, line: {name: '京沪高速线'}},
  {start: 1300000, end: 1303000, ratio: 1.0, line: {name: '沪宁城际线'}}, // 3 km overlap artifact -> filtered
  {start: 314000, end: 406000, ratio: 1.0, line: {name: '石济客专线'}}, // 92 km subsumed inside 京沪高速线 -> pruned!
  {start: 1310000, end: 1450000, ratio: 1.0, line: {name: '宁杭高速线'}} // 140 km uncovered continuation -> kept!
];
const ranked = core.extractTripDiagramLines(fakeTrip, fakeSections, 4);
assert.equal(ranked.length, 2);
assert.equal(ranked[0].name, '京沪高速线');
assert.equal(ranked[0].km, 1310);
assert.equal(ranked[1].name, '宁杭高速线');

// 2. Stop-coordinate fallback when geometry/matchedPath is absent
const inferredTrip = {
  id: 'fallback1',
  motionLines: [
    {name: '石济客专线', points: [[114.48, 38.01, 0, 1], [115.67, 37.75, 110, 2], [116.37, 37.44, 180, 3]]},
    {name: '京广线', points: [[114.48, 38.01, 0, 1], [114.48, 39.50, 200, 2]]}
  ],
  stops: [
    {lon: 114.481, lat: 38.011},
    {lon: 115.671, lat: 37.751},
    {lon: 116.371, lat: 37.441}
  ]
};
const fallbackRanked = core.extractTripDiagramLines(inferredTrip);
assert.equal(fallbackRanked.length, 1);
assert.equal(fallbackRanked[0].name, '石济客专线');

// 3. Pick focused train by tripId + exact serviceDate, falling back to trainNumber
const trains = [
  {key: 't1|-1|0', id: 'T1', serviceDate: '2026-12-27', displayNumber: 'G1', dir: 1, firstTime: 25200, lastTime: 41400},
  {key: 't1|0|0', id: 'T1', serviceDate: '2026-12-28', displayNumber: 'G1', dir: 1, firstTime: 25200, lastTime: 41400},
  {key: 't2|0|0', id: 'T2', serviceDate: '2026-12-28', displayNumber: 'G2', dir: -1, firstTime: 32400, lastTime: 36000}
];
assert.equal(core.pickDiagramFocusTrain(trains, {tripId: 'T1', trainNumber: 'G1'}, '2026-12-28')?.key, 't1|0|0');
assert.equal(core.pickDiagramFocusTrain(trains, {tripId: 'OTHER', trainNumber: 'G2'}, '2026-12-28')?.key, 't2|0|0');
assert.equal(core.pickDiagramFocusTrain(trains, {tripId: 'NONE', trainNumber: 'G999'}, '2026-12-28'), null);

// 4. Smart zoom window: long run (>= 4h) stays full 24h; short run (< 4h) frames 6h centered window
assert.deepEqual(core.computeFocusZoomWindow(trains[1]), {startSec: 0, endSec: 86400});
const shortWin = core.computeFocusZoomWindow(trains[2]); // 09:00..10:00 -> center 09:30 -> 06:30..12:30
assert.equal(shortWin.endSec - shortWin.startSec, 6 * 3600);
assert.equal(shortWin.startSec, 23400);
assert.equal(shortWin.endSec, 45000);

process.stdout.write('OK\n');
"""
        proc = subprocess.run(
            ['node', '-e', node_code, str(ROOT / 'web/line-diagram-core.js')],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc.stdout.strip(), 'OK')

    def test_index_html_wires_quick_access_and_shortcuts_help(self):
        index_html = (ROOT / 'web/index.html').read_text(encoding='utf-8')
        self.assertIn('<script defer src="./quick-access.js"></script>', index_html)
        self.assertIn('id="quick-access-strip"', index_html)
        self.assertIn('id="quick-toast"', index_html)
        self.assertIn('id="about-shortcuts"', index_html)
        self.assertNotIn('quick-access.js?v=', index_html)


if __name__ == '__main__':
    unittest.main()
