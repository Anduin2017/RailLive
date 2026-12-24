"""Cross-language Python <-> JavaScript parity tests (coordinate transforms & train classes)."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'backend'))

import index_rail_map as irm
import train_classes as tc


class PythonJsParityTest(unittest.TestCase):
    def test_coordinate_transform_parity_across_china_and_outside(self):
        samples = [
            ('Beijing South', 116.3789, 39.8651),
            ('Shanghai Hongqiao', 121.3189, 31.1942),
            ('Nanjing South', 118.7978, 31.9693),
            ('Guangzhou South', 113.2690, 22.9890),
            ('Chongqing North', 106.5495, 29.6094),
            ('Shijiazhuang', 114.4820, 38.0124),
            ('Urumqi', 87.5290, 43.8414),
            ('Lhasa', 91.0715, 29.6274),
            ('Harbin', 126.6317, 45.7623),
            ('Hong Kong West Kowloon', 114.1650, 22.3036),
            ('Taipei', 121.5171, 25.0478),
            ('Sanya', 109.4938, 18.2932),
            ('Outside China (Tokyo)', 139.7671, 35.6812),
            ('Outside China (London)', -0.1276, 51.5072),
        ]
        node_code = (
            "const geo = require(process.argv[1]);\n"
            "const pts = JSON.parse(process.argv[2]);\n"
            "const out = pts.map(([lon, lat]) => ({\n"
            "  toMap: geo.toMapCoordinates([lon, lat]),\n"
            "  fromMap: geo.fromMapCoordinates(lon, lat),\n"
            "  roundtrip: geo.fromMapCoordinates(...geo.toMapCoordinates([lon, lat])),\n"
            "}));\n"
            "process.stdout.write(JSON.stringify(out));\n"
        )
        proc = subprocess.run(
            ['node', '-e', node_code, str(ROOT / 'web/geo.js'), json.dumps([[lon, lat] for _, lon, lat in samples])],
            capture_output=True,
            text=True,
            check=True,
        )
        js_results = json.loads(proc.stdout)
        for (name, lon, lat), js in zip(samples, js_results):
            py_map = irm.to_map_coordinates(lon, lat)
            py_from = irm.from_map_coordinates(lon, lat)
            self.assertAlmostEqual(py_map[0], js['toMap'][0], places=9, msg=f'{name} toMap lon mismatch')
            self.assertAlmostEqual(py_map[1], js['toMap'][1], places=9, msg=f'{name} toMap lat mismatch')
            self.assertAlmostEqual(py_from[0], js['fromMap'][0], places=9, msg=f'{name} fromMap lon mismatch')
            self.assertAlmostEqual(py_from[1], js['fromMap'][1], places=9, msg=f'{name} fromMap lat mismatch')
            self.assertAlmostEqual(js['roundtrip'][0], lon, delta=1e-6, msg=f'{name} roundtrip lon drift')
            self.assertAlmostEqual(js['roundtrip'][1], lat, delta=1e-6, msg=f'{name} roundtrip lat drift')

    def test_fast_train_classification_parity(self):
        cases = [
            (num, day)
            for num in ('G1', 'G1211', 'D301', 'C2001', 'T18', 'T712', 'K5131', 'K7933', 'Z16', 'N4', 'V866', 'S201', 'Y1', '6095')
            for day in ('', '20261102', '20261227', '2026-12-27', '20261228', '2026-12-28', '20270101')
        ]
        node_code = (
            "const motion = require(process.argv[1]);\n"
            "const cases = JSON.parse(process.argv[2]);\n"
            "process.stdout.write(JSON.stringify(cases.map(([n, d]) => motion.isFastTrainNumber(n, d))));\n"
        )
        proc = subprocess.run(
            ['node', '-e', node_code, str(ROOT / 'web/train-motion.js'), json.dumps(cases)],
            capture_output=True,
            text=True,
            check=True,
        )
        js_flags = json.loads(proc.stdout)
        for (num, day), js_flag in zip(cases, js_flags):
            py_flag = tc.is_fast_train_number(num, day)
            self.assertEqual(py_flag, js_flag, f'Python vs JS mismatch for ({num!r}, {day!r})')


if __name__ == '__main__':
    unittest.main()
