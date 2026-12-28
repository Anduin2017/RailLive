"""Pure unit tests for the 30-hour cyclic dual-thumb overnight timeline scrubber
and selected-train chapter band / magnetic stop keyframes."""
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[2]


class CyclicTimelineScrubberUnitTest(unittest.TestCase):
    def test_scrubber_math_dual_handles_zero_release_jump_and_click_guards(self):
        node_code = r"""
const assert = require('node:assert/strict');
const sc = require(process.argv[1]);

const approx = (a, b, eps = 1e-6) => assert.ok(Math.abs(a - b) <= eps, `expected ${a} ~= ${b}`);

// 1. Exact 10% / 80% / 10% geometry
assert.equal(sc.SCRUB_WING_SEC, 10800);
assert.equal(sc.SCRUB_TOTAL_SEC, 108000);
approx(sc.SCRUB_WING_FRAC, 0.10);
approx(sc.SCRUB_DAY_FRAC, 0.80);

// 2. Daytime (03:00 < t < 21:00): single primary handle only
const noon = sc.computeScrubberHandles(12 * 3600);
assert.equal(noon.length, 1);
approx(noon[0].u, 0.50);
assert.equal(noon[0].role, 'primary');

// 3. Late night (23:30): primary near right (0.8833) + left-wing relay twin (0.0833)
const late = sc.computeScrubberHandles(23.5 * 3600);
assert.equal(late.length, 2);
approx(late[0].u, 26.5 / 30);
assert.equal(late[0].role, 'primary');
approx(late[1].u, 2.5 / 30);
assert.equal(late[1].role, 'relay');
assert.equal(late[1].wing, 'left');
approx(late[0].u - late[1].u, 0.80);

// 4. Early morning (00:30): primary near left (0.1167) + right-wing relay twin (0.9167)
const early = sc.computeScrubberHandles(0.5 * 3600);
assert.equal(early.length, 2);
approx(early[0].u, 3.5 / 30);
assert.equal(early[0].role, 'primary');
approx(early[1].u, 27.5 / 30);
assert.equal(early[1].role, 'relay');
assert.equal(early[1].wing, 'right');
approx(early[1].u - early[0].u, 0.80);

// 5. Drag across midnight forward (+1.5h from 23:30 -> next day 01:00) & zero-pixel jump on release!
const baseMs = Date.parse('2026-12-28T23:30:00+08:00');
const anchorU = late[0].u;
const trackW = 600;
const step1 = sc.computeDragTimestamp(baseMs, anchorU, (1.5 / 30) * trackW, trackW);
assert.equal(step1.timeMs, Date.parse('2026-12-29T01:00:00+08:00'));
approx(step1.heldU, 28 / 30);

const duringDrag = sc.computeScrubberHandles(3600, {heldU: step1.heldU});
const afterRelease = sc.computeScrubberHandles(3600, null);
const dragUs = duringDrag.map(h => h.u).sort((a, b) => a - b);
const idleUs = afterRelease.map(h => h.u).sort((a, b) => a - b);
assert.equal(dragUs.length, 2);
assert.equal(idleUs.length, 2);
approx(dragUs[0], idleUs[0]);
approx(dragUs[1], idleUs[1]);

// 6. Drag back left across midnight (-2h from 12-29 01:00 -> 12-28 23:00): date -1!
const stepBack = sc.computeDragTimestamp(step1.timeMs, step1.heldU, (-2 / 30) * trackW, trackW);
assert.equal(stepBack.timeMs, Date.parse('2026-12-28T23:00:00+08:00'));
approx(stepBack.heldU, 26 / 30);

// 7. Grab left-wing relay handle at 23:30 (u = 2.5/30) and drag right +3.5h -> next day 03:00!
const leftRelay = sc.computeDragTimestamp(baseMs, late[1].u, (3.5 / 30) * trackW, trackW);
assert.equal(leftRelay.timeMs, Date.parse('2026-12-29T03:00:00+08:00'));
approx(leftRelay.heldU, 6 / 30);

// 8. Track click guard:
//    - Wings (< 0.10 or > 0.90) are strictly drag-only (null)
assert.equal(sc.resolveTrackClick(0.05, 500, noon, 28), null);
assert.equal(sc.resolveTrackClick(0.95, 500, noon, 28), null);
//    - Safe daytime click (0.70 = 18:00) jumps cleanly to 18:00
assert.equal(sc.resolveTrackClick(0.70, 500, noon, 28), 18 * 3600);
//    - Click within 28px of a handle (e.g., missed left-wing handle at 0.0833 by landing at 0.105) is safely ignored!
assert.equal(sc.resolveTrackClick(0.105, 500, late, 28), null);
//    - Click far from late-night handles (e.g., 0.50 = 12:00) still works cleanly!
assert.equal(sc.resolveTrackClick(0.50, 500, late, 28), 12 * 3600);

process.stdout.write('OK\n');
"""
        proc = subprocess.run(
            ['node', '-e', node_code, str(ROOT / 'web/timeline-scrubber.js')],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc.stdout.strip(), 'OK')

    def test_trip_chapter_band_magnetic_snap_and_overnight_stop_stepping(self):
        node_code = r"""
const assert = require('node:assert/strict');
const sc = require(process.argv[1]);

const approx = (a, b, eps = 1e-6) => assert.ok(Math.abs(a - b) <= eps, `expected ${a} ~= ${b}`);

const day28 = Date.parse('2026-12-28T00:00:00+08:00');
const day29 = Date.parse('2026-12-29T00:00:00+08:00');
const day30 = Date.parse('2026-12-30T00:00:00+08:00');

// 1. Daytime high-speed train (G1: 07:00 -> 11:29)
const g1Run = {
  key: 'g1-2026-12-28',
  serviceDate: '2026-12-28',
  serviceMidnight: day28,
  start: day28 + 7 * 3600 * 1000,
  end: day28 + (11 * 3600 + 29 * 60) * 1000
};
const g1Stops = [
  {name: '北京南', arrival: 7 * 3600, departure: 7 * 3600},
  {name: '济南西', arrival: 8 * 3600 + 22 * 60, departure: 8 * 3600 + 24 * 60},
  {name: '南京南', arrival: 10 * 3600 + 13 * 60, departure: 10 * 3600 + 15 * 60},
  {name: '上海虹桥', arrival: 11 * 3600 + 29 * 60, departure: 11 * 3600 + 29 * 60}
];

const g1Overlay = sc.buildTripKeyframeOverlay(g1Run, g1Stops, day28);
assert.ok(g1Overlay.band);
approx(g1Overlay.band.startU, 10 / 30);
approx(g1Overlay.band.endU, (14 + 29 / 60) / 30);
assert.equal(g1Overlay.band.continuesLeft, false);
assert.equal(g1Overlay.band.continuesRight, false);
assert.equal(g1Overlay.keyframes.length, 4);
assert.equal(g1Overlay.keyframes[0].label, '北京南 · 07:00 始发');
assert.equal(g1Overlay.keyframes[2].label, '南京南 · 10:13 到 / 10:15 开');
assert.equal(g1Overlay.keyframes[3].label, '上海虹桥 · 11:29 终到');

// 2. Magnetic snap capture, Shift bypass, and smooth escape outside radius
const trackW = 600;
const nanjing = g1Overlay.keyframes[2];
// 4 px left of Nanjing South (~12 min early) -> snaps cleanly onto 10:13!
const nearU = nanjing.u - 4 / trackW;
const nearMs = day28 + Math.round((nearU * sc.SCRUB_TOTAL_SEC - sc.SCRUB_WING_SEC) * 1000);
const snapped = sc.applyMagneticKeyframeSnap(nearMs, nearU, g1Overlay.keyframes, trackW);
assert.equal(snapped.snapped, true);
assert.equal(snapped.timeMs, nanjing.snapMs);
approx(snapped.heldU, nanjing.u);
assert.equal(snapped.keyframe.name, '南京南');

// Holding Shift bypasses magnetic snapping completely
const bypassed = sc.applyMagneticKeyframeSnap(nearMs, nearU, g1Overlay.keyframes, trackW, {bypass: true});
assert.equal(bypassed.snapped, false);
assert.equal(bypassed.timeMs, nearMs);

// 12 px away (> 7 px snap radius) escapes cleanly with zero drag stickiness
const farU = nanjing.u - 12 / trackW;
const farMs = day28 + Math.round((farU * sc.SCRUB_TOTAL_SEC - sc.SCRUB_WING_SEC) * 1000);
const escaped = sc.applyMagneticKeyframeSnap(farMs, farU, g1Overlay.keyframes, trackW);
assert.equal(escaped.snapped, false);
assert.equal(escaped.timeMs, farMs);

// Dense commuter stops (12 min = 4 px apart on 600px rail): midpoint MUST NOT be trapped!
const denseStops = [
  {name: '站甲', arrival: 10 * 3600, departure: 10 * 3600},
  {name: '站乙', arrival: 10 * 3600 + 12 * 60, departure: 10 * 3600 + 14 * 60}
];
const denseRun = {serviceMidnight: day28, start: day28 + 10 * 3600 * 1000, end: day28 + (10 * 3600 + 14 * 60) * 1000};
const denseOv = sc.buildTripKeyframeOverlay(denseRun, denseStops, day28);
const midDenseU = (denseOv.keyframes[0].u + denseOv.keyframes[1].u) / 2;
const midDenseRes = sc.applyMagneticKeyframeSnap(day28 + (10 * 3600 + 6 * 60) * 1000, midDenseU, denseOv.keyframes, trackW);
assert.equal(midDenseRes.snapped, false);

// 3. Multi-day overnight train (Z21: 12-28 19:22 -> 12-30 11:36) spanning +/-3h wings!
const z21Run = {
  key: 'z21-2026-12-28',
  serviceDate: '2026-12-28',
  serviceMidnight: day28,
  start: day28 + (19 * 3600 + 22 * 60) * 1000,
  end: day28 + (48 * 3600 + 11 * 3600 + 36 * 60) * 1000 // 12-30 11:36
};
const z21Stops = [
  {name: '北京西', arrival: null, departure: 19 * 3600 + 22 * 60},
  {name: '石家庄北', arrival: 22 * 3600 + 5 * 60, departure: 22 * 3600 + 11 * 60},
  {name: '太原', arrival: 24 * 3600 + 15 * 60, departure: 24 * 3600 + 21 * 60}, // 12-29 00:15 (right wing of 12-28!)
  {name: '西宁', arrival: 41 * 3600 + 10 * 60, departure: 41 * 3600 + 30 * 60}, // 12-29 17:10
  {name: '拉萨', arrival: 59 * 3600 + 36 * 60, departure: null}                // 12-30 11:36
];

// On 12-28: band runs from 19:22 into right wing (continuesRight=true) & Taiyuan appears inside RIGHT wing!
const z21Day1 = sc.buildTripKeyframeOverlay(z21Run, z21Stops, day28);
assert.ok(z21Day1.band);
assert.equal(z21Day1.band.continuesLeft, false);
assert.equal(z21Day1.band.continuesRight, true);
approx(z21Day1.band.endU, 1.0);
assert.deepEqual(z21Day1.keyframes.map(k => k.name), ['北京西', '石家庄北', '太原']);
assert.equal(z21Day1.keyframes[2].wing, 'right');
approx(z21Day1.keyframes[2].u, 27.25 / 30);

// On 12-29: band spans 0%..100% (continuesLeft=true, continuesRight=true) & Shijiazhuang North appears in LEFT wing!
const z21Day2 = sc.buildTripKeyframeOverlay(z21Run, z21Stops, day29);
assert.equal(z21Day2.band.continuesLeft, true);
assert.equal(z21Day2.band.continuesRight, true);
approx(z21Day2.band.startU, 0.0);
approx(z21Day2.band.endU, 1.0);
assert.deepEqual(z21Day2.keyframes.map(k => k.name), ['石家庄北', '太原', '西宁']);
assert.equal(z21Day2.keyframes[0].wing, 'left');
assert.equal(z21Day2.keyframes[1].wing, null);

// On 12-30: band ends at 11:36 (continuesLeft=true, continuesRight=false)
const z21Day3 = sc.buildTripKeyframeOverlay(z21Run, z21Stops, day30);
assert.equal(z21Day3.band.continuesLeft, true);
assert.equal(z21Day3.band.continuesRight, false);
assert.deepEqual(z21Day3.keyframes.map(k => k.name), ['拉萨']);

// 4. Frame midnight invariance during cross-midnight drag & wing magnetic snap!
// Dragging primary handle from 12-28 23:30 into right wing past midnight keeps frame at 12-28 00:00
const anchorTime = Date.parse('2026-12-28T23:30:00+08:00');
const frameRightDrag = sc.scrubberFrameMidnightMs(day29, {anchorTimeMs: anchorTime, anchorU: 26.5 / 30});
assert.equal(frameRightDrag, day28);
// Snapping inside right wing onto Taiyuan (12-29 00:15 at u=27.25/30)
const taiyuan = z21Day1.keyframes[2];
const wingSnap = sc.applyMagneticKeyframeSnap(
  Date.parse('2026-12-29T00:08:00+08:00'),
  taiyuan.u - 3 / trackW,
  z21Day1.keyframes,
  trackW
);
assert.equal(wingSnap.snapped, true);
assert.equal(wingSnap.keyframe.name, '太原');
assert.equal(wingSnap.timeMs, Date.parse('2026-12-29T00:15:00+08:00'));
assert.equal(sc.formatStopKeyframeLabel(wingSnap.keyframe, undefined, '2026-12-28'), '12-29 太原 · 00:15 到 / 00:21 开');

// Grabbing LEFT-wing relay handle at 12-28 23:30 (u = 2.5/30) locks frame to 12-29 00:00!
const frameLeftRelay = sc.scrubberFrameMidnightMs(day28, {anchorTimeMs: anchorTime, anchorU: 2.5 / 30});
assert.equal(frameLeftRelay, day29);

// 5. Prev / Next stop stepping across multi-day midnight boundaries!
const s0 = sc.findAdjacentStopKeyframe(Date.parse('2026-12-28T18:00:00+08:00'), z21Run, z21Stops, 1);
assert.equal(s0.name, '北京西');
const s1 = sc.findAdjacentStopKeyframe(s0.snapMs, z21Run, z21Stops, 1);
assert.equal(s1.name, '石家庄北');
// Step across midnight from Shijiazhuang North (12-28 22:05) -> Taiyuan (12-29 00:15)!
const s2 = sc.findAdjacentStopKeyframe(s1.snapMs, z21Run, z21Stops, 1);
assert.equal(s2.name, '太原');
assert.equal(s2.snapMs, Date.parse('2026-12-29T00:15:00+08:00'));
// Step back across midnight (even 2s after arriving at Taiyuan while playing!) -> Shijiazhuang North!
const backAcross = sc.findAdjacentStopKeyframe(s2.snapMs + 2000, z21Run, z21Stops, -1, 3000);
assert.equal(backAcross.name, '石家庄北');
// At origin -> prev is null; at terminus -> next is null
assert.equal(sc.findAdjacentStopKeyframe(s0.snapMs, z21Run, z21Stops, -1), null);
assert.equal(sc.findAdjacentStopKeyframe(z21Run.end, z21Run, z21Stops, 1), null);

process.stdout.write('OK\n');
"""
        proc = subprocess.run(
            ['node', '-e', node_code, str(ROOT / 'web/timeline-scrubber.js')],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc.stdout.strip(), 'OK')

    def test_index_html_wires_cyclic_timeline_scrubber(self):
        html = (ROOT / 'web/index.html').read_text(encoding='utf-8')
        self.assertIn('<script defer src="./timeline-scrubber.js"></script>', html)
        self.assertIn('id="live-scrubber"', html)
        self.assertIn('id="live-trip-bar"', html)
        self.assertIn('id="live-stop-prev"', html)
        self.assertIn('id="live-stop-next"', html)
        self.assertIn('class="live-trip-band"', html)
        self.assertIn('class="live-stop-layer"', html)
        self.assertIn('id="live-range"', html)
        self.assertIn('−3h', html)
        self.assertIn('+3h', html)
        self.assertNotIn('timeline-scrubber.js?v=', html)


if __name__ == '__main__':
    unittest.main()
