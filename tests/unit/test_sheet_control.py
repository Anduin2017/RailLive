"""Unit tests for Android Chrome bottom-sheet drag, resize, pointercancel, and tap behavior."""
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[2]


class SheetControlUnitTest(unittest.TestCase):
    def test_sheet_target_resolution_pointercancel_flick_and_resize_guard(self):
        node_code = r"""
const assert = require('node:assert/strict');
const sc = require(process.argv[1]);

// 1. Standard downward pull from full screen collapses to half.
assert.equal(
  sc.resolveSheetTarget({
    delta: 80, velocity: 200, threshold: 60, startY: 0, restY: 420,
    height: 844, fingerY: 16, pastMiddle: 0, expanded: true, cancelled: false,
  }),
  'half',
);

// 2. Android Chrome pointercancel mid-pull preserves lastDelta and collapses to half instead of snapping back!
assert.equal(
  sc.resolveSheetTarget({
    delta: 42, velocity: 120, threshold: 60, startY: 0, restY: 420,
    height: 844, fingerY: 16, pastMiddle: 0, expanded: true, cancelled: true,
  }),
  'half',
);

// 3. Quick downward flick (short distance, high velocity) collapses cleanly from full -> half.
assert.equal(
  sc.resolveSheetTarget({
    delta: 26, velocity: 650, threshold: 64, startY: 0, restY: 420,
    height: 844, fingerY: 20, pastMiddle: 0, expanded: true, cancelled: false,
  }),
  'half',
);

// 4. Quick upward flick from half expands cleanly to full.
assert.equal(
  sc.resolveSheetTarget({
    delta: -24, velocity: -600, threshold: 64, startY: 420, restY: 420,
    height: 844, fingerY: 430, pastMiddle: 0, expanded: false, cancelled: false,
  }),
  'full',
);

// 5. Android Chrome dynamic address-bar resize mid-drag must NOT abort drag and reset sheet!
assert.equal(sc.shouldResetSheetOnResize({hasMotion: true, hasActiveDrag: true}), false);
assert.equal(sc.shouldResetSheetOnResize({hasMotion: true, hasActiveDrag: false}), true);
assert.equal(sc.shouldResetSheetOnResize({hasMotion: false, hasActiveDrag: false}), false);

// 6. If resize fires during the post-release spring animation, land on the intended target
//    instead of snapping back to the pre-drag expanded state.
assert.equal(sc.resolveResizeTarget({target: 'half', expanded: true}), 'half');
assert.equal(sc.resolveResizeTarget({target: 'closed', expanded: true}), 'closed');
assert.equal(sc.resolveResizeTarget({target: 'full', expanded: false}), 'full');
assert.equal(sc.resolveResizeTarget({target: null, expanded: true}), 'full');

process.stdout.write('OK\n');
"""
        proc = subprocess.run(
            ['node', '-e', node_code, str(ROOT / 'web/sheet-control.js')],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc.stdout.strip(), 'OK')

    def test_overscroll_and_touch_action_css_guards(self):
        app_css = (ROOT / 'web/app.css').read_text(encoding='utf-8')
        self.assertIn('html,body{overscroll-behavior:none}', app_css)
        self.assertIn('.sheet-tools{display:flex;position:relative;flex:none;height:36px;touch-action:none}', app_css)
        self.assertIn('.station-pinyin{touch-action:none;user-select:none}', app_css)


if __name__ == '__main__':
    unittest.main()
