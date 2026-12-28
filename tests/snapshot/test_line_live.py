"""Unit checks for shared motion-window helpers in line_live.py."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'build/app'))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'backend'))
from line_live import WINDOW, carriage_path, departure_anchors, label_stops


class LineLiveHelpersTest(unittest.TestCase):
    def test_label_skips_arrival_after_departure(self):
        calls = [('A', 81300, 81300), ('B', 172740, 87000), ('C', 96480, 96000)]
        names = {'A': '淮南', 'B': '阜阳', 'C': '商丘南'}
        self.assertEqual(label_stops(calls, names, 88298, 88500)['arrivals'], [[96480, '商丘南']])

    def test_departure_anchors_keeps_last_before_and_in_window(self):
        calls = [('A', 100, 100), ('B', 250, 260), ('C', 400, 420), ('D', 700, 720)]
        anchors = [0.0, 12000.0, 25000.0, 40000.0]
        self.assertEqual(
            departure_anchors(calls, anchors, 300, 300 + WINDOW),
            [[260, 12000.0], [420, 25000.0]],
        )

    def test_carriage_path_preserves_window_and_lookback(self):
        distances = [i * 100.0 for i in range(10)]
        coords = [[120.0 + i * 0.001, 31.0] for i in range(10)]
        path = carriage_path(distances, coords, 5, 8, 300.0)
        self.assertEqual(path[-3:], [[500.0, 120.005, 31.0], [600.0, 120.006, 31.0], [700.0, 120.007, 31.0]])
        self.assertLessEqual(path[0][0], 200.0)


if __name__ == '__main__':
    unittest.main()
