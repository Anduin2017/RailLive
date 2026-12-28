"""Pure unit tests for the 30-hour cyclic dual-thumb overnight timeline scrubber."""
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

    def test_index_html_wires_cyclic_timeline_scrubber(self):
        html = (ROOT / 'web/index.html').read_text(encoding='utf-8')
        self.assertIn('<script defer src="./timeline-scrubber.js"></script>', html)
        self.assertIn('id="live-scrubber"', html)
        self.assertIn('id="live-range"', html)
        self.assertIn('−3h', html)
        self.assertIn('+3h', html)
        self.assertNotIn('timeline-scrubber.js?v=', html)


if __name__ == '__main__':
    unittest.main()
