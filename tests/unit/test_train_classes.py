"""Pure unit tests for China Railway post-2026-12-28 train-class prefixes."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'backend'))

import train_classes as tc


class TrainClassesUnitTest(unittest.TestCase):
    def test_canonical_prefix_sets(self):
        self.assertEqual(tc.conventional_prefixes(), frozenset('ZNV'))
        self.assertEqual(tc.emu_prefixes(), frozenset('GTKDC'))
        self.assertEqual(tc.fast_prefixes(), frozenset('GTKDCS'))
        for fast_num in ('G1', 'T712', 't10', 'K7933', 'D101', 'C2001'):
            self.assertTrue(tc.is_emu_train_number(fast_num))
            self.assertTrue(tc.is_fast_train_number(fast_num))
        for conv_num in ('Z16', 'N4', 'V866', 'Y720', 'S201'):
            self.assertFalse(tc.is_emu_train_number(conv_num))
            self.assertFalse(tc.is_fast_train_number(conv_num))

    def test_normalize_and_classify_train_tier(self):
        self.assertEqual(tc.normalize_train_tier('hsr'), 'hsr_strict')
        self.assertEqual(tc.normalize_train_tier('hsr_strict'), 'hsr_strict')
        self.assertEqual(tc.normalize_train_tier('mixed_emu'), 'mixed_emu')
        self.assertEqual(tc.normalize_train_tier('conv'), 'conv')
        self.assertEqual(tc.normalize_train_tier('unknown'), 'conv')

        high_speed = {'G1', 'T712', 'K7933', 'C2001'}
        ordinary = {'Z16', 'N4', 'V101'}
        self.assertEqual(tc.classify_train_tier('G1', 'G1', high_speed, ordinary), 'hsr_strict')
        self.assertEqual(tc.classify_train_tier('T712', 'T712', high_speed, ordinary), 'hsr_strict')
        self.assertEqual(tc.classify_train_tier('K7933', 'K7933', high_speed, ordinary), 'hsr_strict')
        self.assertEqual(tc.classify_train_tier('Z16', 'Z16', high_speed, ordinary), 'conv')
        # All 160 km/h CR200J D/C (including D300+ numbers) not in high_speed belong to mixed_emu.
        self.assertEqual(tc.classify_train_tier('D1_cr200j', 'D1', high_speed, ordinary), 'mixed_emu')
        self.assertEqual(tc.classify_train_tier('D3041_cr200j', 'D3041', high_speed, ordinary), 'mixed_emu')
        self.assertEqual(tc.classify_train_tier('S201', 'S201', high_speed, ordinary), 'mixed_emu')
        self.assertEqual(tc.classify_train_tier('unlisted_T', 'T88', set(), set()), 'hsr_strict')
        self.assertEqual(tc.classify_train_tier('unlisted_V', 'V88', set(), set()), 'conv')

    def test_plausible_leg_average_kmh_tiers(self):
        self.assertEqual(tc.plausible_leg_average_kmh('G1'), 350.0)
        self.assertEqual(tc.plausible_leg_average_kmh('T1'), 350.0)
        self.assertEqual(tc.plausible_leg_average_kmh('K5'), 350.0)
        self.assertEqual(tc.plausible_leg_average_kmh('D101'), 350.0)
        self.assertEqual(tc.plausible_leg_average_kmh('Z104', is_ordinary=True), 150.0)
        self.assertEqual(tc.plausible_leg_average_kmh('N242', is_ordinary=True), 150.0)
        self.assertEqual(tc.plausible_leg_average_kmh('Y720', is_ordinary=True), 150.0)
        self.assertEqual(tc.plausible_leg_average_kmh('V644', is_ordinary=True), 132.0)
        self.assertEqual(tc.plausible_leg_average_kmh('S201'), 200.0)


if __name__ == '__main__':
    unittest.main()
