"""Unit tests for OSM railways-under-construction extractor, dataset integrity, and JS decoder."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))

import extract_osm_construction as ext


class ConstructionRailUnitTest(unittest.TestCase):
    def test_extractor_filtering_classification_and_stitching(self):
        self.assertTrue(ext.is_construction_rail_way({'railway': 'construction', 'construction': 'rail'}))
        self.assertTrue(ext.is_construction_rail_way({'railway': 'construction'}))
        self.assertTrue(ext.is_construction_rail_way({'railway': 'rail', 'state': 'construction'}))

        # Stale operating rail with leftover construction=rail tag must be rejected!
        self.assertFalse(ext.is_construction_rail_way({'railway': 'rail', 'construction': 'rail'}))
        self.assertFalse(ext.is_construction_rail_way({'railway': 'construction', 'construction': 'subway'}))
        self.assertFalse(ext.is_construction_rail_way({'railway': 'construction', 'construction:railway': 'tram'}))
        self.assertFalse(ext.is_construction_rail_way({'railway': 'construction', 'construction': 'rail', 'service': 'siding'}))
        self.assertFalse(ext.is_construction_rail_way({'railway': 'construction', 'construction': 'rail', 'usage': 'industrial'}))

        self.assertEqual(ext.parse_opening_date({'opening_date': '2029年'}), '2029')
        self.assertEqual(ext.parse_opening_date({'opening_date': '2027-2'}), '2027-02')
        self.assertEqual(ext.parse_opening_date({'opening_date': '2024-06-30'}), '')

        # Explicit 200 km/h mixed-traffic line like 川藏线 must classify as RR (not HSR) even if highspeed=yes
        self.assertEqual(ext.classify_construction_way({'maxspeed': '200', 'highspeed': 'yes'}, [], '川藏线')[0], 'RR')
        self.assertEqual(ext.classify_construction_way({'maxspeed': '350'}, [], '沪渝蓉高速线')[0], 'HSR')
        self.assertEqual(ext.classify_construction_way({'maxspeed': '160', 'highspeed': 'yes'}, [], '大瑞线')[0], 'R')

        # Polyline5 lossless roundtrip within 1e-5 deg
        pts = [(120.12345, 31.54321), (120.23456, 31.65432), (120.34567, 31.76543)]
        decoded = ext.decode_polyline5(ext.encode_polyline5(pts))
        self.assertEqual(len(decoded), len(pts))
        for (a, b), (c, d) in zip(pts, decoded):
            self.assertAlmostEqual(a, c, places=5)
            self.assertAlmostEqual(b, d, places=5)

        # Contiguous segments stitch into a single continuous line; subway noise filtered out
        ways = [
            (1, {'railway': 'construction', 'construction': 'rail', 'maxspeed': '350', 'opening_date': '2027', 'name': '沪渝蓉高速线（上行）'},
             [(120.0, 31.0), (120.1, 31.1)]),
            (2, {'railway': 'construction', 'construction': 'rail', 'maxspeed': '350', 'opening_date': '2027', 'name': '沪渝蓉高速线（下行）'},
             [(120.1, 31.1), (120.2, 31.2)]),
            (3, {'railway': 'construction', 'construction': 'rail', 'name': '广州地铁23号线（预留）'},
             [(113.2, 23.1), (113.3, 23.2)]),
            (4, {'railway': 'construction', 'construction': 'rail'},
             [(116.0, 39.0), (116.0005, 39.0005)]),  # tiny unnamed scrap < 350m
        ]
        ds = ext.build_dataset(ways, {}, '2026-12-29')
        self.assertEqual(ds['stats']['segments'], 1)
        self.assertEqual(ds['stats']['corridors'], 1)
        row = ds['lines'][0]
        self.assertEqual(row[:4], ['HSR', '沪渝蓉高速线', 350, '2027'])
        self.assertEqual(len(ext.decode_polyline5(row[5])), 3)

    def test_committed_construction_dataset_integrity(self):
        path = ROOT / 'web/data/construction-rail.json'
        self.assertTrue(path.is_file(), f'Missing dataset: {path}')
        raw = path.read_bytes()
        self.assertLess(len(raw), 1_000_000, 'Construction rail dataset must stay compact (< 1 MB)')
        data = json.loads(raw.decode('utf-8'))
        st = data['stats']
        self.assertGreaterEqual(st['segments'], 500)
        self.assertGreaterEqual(st['corridors'], 150)
        self.assertGreaterEqual(st['totalKm'], 10_000.0)

        names = set()
        for cls, name, speed, open_date, seg_km, poly in data['lines']:
            self.assertIn(cls, ('HSR', 'RR', 'R'))
            self.assertNotIn('地铁', name)
            self.assertIsInstance(open_date, str)
            self.assertGreaterEqual(speed, 0)
            self.assertGreaterEqual(seg_km, 0)
            coords = ext.decode_polyline5(poly)
            self.assertGreaterEqual(len(coords), 2)
            for lon, lat in (coords[0], coords[-1]):
                self.assertTrue(70.0 <= lon <= 138.0 and 17.0 <= lat <= 55.0, (name, lon, lat))
            if name:
                names.add(name)

        for expected in ('沪渝蓉高速线', '川藏线', '西渝高速线', '渝昆高速线'):
            self.assertIn(expected, names)

    def test_js_decoder_geojson_popup_and_shortcut_u(self):
        sample_poly = ext.encode_polyline5([(120.12345, 31.54321), (120.54321, 31.87654)])
        node_code = r"""
const assert = require('node:assert/strict');
const cr = require(process.argv[1]);
const qa = require(process.argv[2]);
const poly = process.argv[3];

const pts = cr.decodePolyline5(poly);
assert.equal(pts.length, 2);
assert.ok(Math.abs(pts[0][0] - 120.12345) < 1e-5);
assert.ok(Math.abs(pts[0][1] - 31.54321) < 1e-5);
assert.ok(Math.abs(pts[1][0] - 120.54321) < 1e-5);
assert.ok(Math.abs(pts[1][1] - 31.87654) < 1e-5);

const geo = cr.buildConstructionGeoJSON({
  updated: '2026-12-29',
  lines: [
    ['HSR', '通苏嘉甬高速铁路', 350, '2027', 120.4, poly],
    ['R', '', 0, '', 5.2, poly],
  ],
}, ([lon, lat]) => [lon + 0.01, lat - 0.01]);
assert.equal(geo.features.length, 2);
assert.equal(geo.features[0].properties.label, '通苏嘉甬高速铁路 (在建)');
assert.equal(geo.features[1].properties.label, '');
assert.ok(Math.abs(geo.features[0].geometry.coordinates[0][0] - 120.13345) < 1e-5);

const info = cr.formatConstructionInfo(geo.features[0].properties, '2026-12-29');
assert.equal(info.title, '通苏嘉甬高速铁路');
assert.equal(info.meta, '高速铁路 · 设计 350 km/h');
assert.equal(info.schedule, '预计 2027 开通');
assert.equal(info.lengthText, '本段约 120.4 km');

const unnamed = cr.formatConstructionInfo(geo.features[1].properties, '2026-12-29');
assert.equal(unnamed.title, '未命名在建铁路');
assert.equal(unnamed.meta, '普速铁路');
assert.equal(unnamed.schedule, '');

assert.equal(cr.constructionPaintPalette(false).dash, '#ffffff');
assert.equal(cr.constructionPaintPalette(true).dash, '#0d131a');

assert.deepEqual(
  qa.resolveShortcutAction({key: 'u', shiftKey: false, ctrlKey: false, metaKey: false, altKey: false}, {}),
  {action: 'toggle-construction'},
);
process.stdout.write('OK\n');
"""
        proc = subprocess.run(
            ['node', '-e', node_code, str(ROOT / 'web/construction-rail.js'), str(ROOT / 'web/quick-access.js'), sample_poly],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc.stdout.strip(), 'OK')

    def test_frontend_wiring(self):
        index_html = (ROOT / 'web/index.html').read_text(encoding='utf-8')
        self.assertIn('./construction-rail.js', index_html)
        self.assertIn('id="map-show-construction"', index_html)
        self.assertIn('<kbd>U</kbd>', index_html)

        app_js = (ROOT / 'web/app.js').read_text(encoding='utf-8')
        self.assertIn('constructionRail.bindControls()', app_js)
        self.assertIn('constructionRail.install()', app_js)
        self.assertIn('constructionRail.handleMapClick', app_js)

        basemap_js = (ROOT / 'web/basemap-control.js').read_text(encoding='utf-8')
        self.assertIn('constructionRail.setSuppressed(true)', basemap_js)
        self.assertIn('constructionRail.setSuppressed(false)', basemap_js)


if __name__ == '__main__':
    unittest.main()
