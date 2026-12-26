"""Pure unit tests for the modular `osm_routing` package (no snapshot required)."""
import json
import lzma
import math
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools/snapshot'))

import osm_route_tracks as ort
from osm_routing import geometry, graph, matcher, pipeline


def _encode_microdeg(pts):
    out = []
    px = py = 0
    for lon, lat in pts:
        ix = int(round(lon * 1e6))
        iy = int(round(lat * 1e6))
        out.extend((ix - px, iy - py))
        px, py = ix, iy
    return out


def _write_archive(path: Path, lines):
    with lzma.open(path, 'wt', encoding='utf-8') as f:
        for layer, props, pts in lines:
            f.write(json.dumps([layer, 0, 1, props, _encode_microdeg(pts)]) + '\n')


class OsmRoutingModularUnitTest(unittest.TestCase):
    def test_facade_reexports_all_package_layers(self):
        self.assertIs(ort.OsmRailGraph, graph.OsmRailGraph)
        self.assertIs(ort.match_corridor, matcher.match_corridor)
        self.assertIs(ort.build, pipeline.build)
        self.assertIs(ort.flags_for_range, pipeline.flags_for_range)
        self.assertIs(ort.pack_track_arrays, geometry.pack_track_arrays)

    def test_pack_unpack_track_arrays_roundtrip(self):
        ds = [0.0, 123.45, 9876.54, 42000.0]
        coords = [(118.797812, 31.969345), (118.801234, 31.970111), (118.900001, 32.012345), (119.123456, 32.100000)]
        blob = geometry.pack_track_arrays(ds, coords)
        out_ds, out_coords = geometry.unpack_track_arrays(blob)
        self.assertEqual(len(out_ds), len(ds))
        for a, b in zip(ds, out_ds):
            self.assertAlmostEqual(a, b, places=2)
        for (x1, y1), (x2, y2) in zip(coords, out_coords):
            self.assertAlmostEqual(x1, x2, places=6)
            self.assertAlmostEqual(y1, y2, places=6)

    def test_flags_for_range_weighted_dominance(self):
        spans = [
            [0, 5, 0.0, 1000.0, ort.FLAG_OSM_ROUTED | ort.FLAG_DIRECTED],
            [5, 10, 1000.0, 4000.0, ort.FLAG_OSM_ROUTED],
            [10, 15, 4000.0, 5000.0, 0],
        ]
        self.assertEqual(ort.flags_for_range(spans, 100.0, 900.0), ort.FLAG_OSM_ROUTED | ort.FLAG_DIRECTED)
        self.assertEqual(ort.flags_for_range(spans, 500.0, 3500.0), ort.FLAG_OSM_ROUTED)
        self.assertEqual(ort.flags_for_range(spans, 4100.0, 4900.0), 0)
        self.assertEqual(ort.flags_for_range(spans, 500.0, 500.0), ort.FLAG_OSM_ROUTED | ort.FLAG_DIRECTED)

    def test_turnout_angle_constraint_forbids_acute_reversal(self):
        with TemporaryDirectory() as tmp:
            arc = Path(tmp) / 'acute.ndjson.xz'
            lat = 32.0
            m_lon = 111320.0 * math.cos(math.radians(lat))
            # Two edges meeting at a 160-degree acute V-turn (cannot traverse continuously without reversing)
            leg_a = [(118.0 + (i * 200.0) / m_lon, lat) for i in range(6)]
            leg_b = [leg_a[-1], (118.0 + 400.0 / m_lon, lat + 150.0 / 111320.0)]
            _write_archive(arc, [
                ('rail', {'type': 'HSR', 'service': 'main', 'speed': 350}, leg_a),
                ('rail', {'type': 'HSR', 'service': 'main', 'speed': 350}, leg_b),
            ])
            g = graph.OsmRailGraph(arc)
            # No legal edge-to-edge transition should cross the > 42 deg acute vertex
            for adj in g.turn_adj:
                self.assertEqual(adj, [])

    def test_parallel_hsr_and_conv_isolation(self):
        with TemporaryDirectory() as tmp:
            arc = Path(tmp) / 'iso.ndjson.xz'
            lat = 38.0
            m_lon = 111320.0 * math.cos(math.radians(lat))
            # HSR and conventional double-tracks separated by only 30 m (like Shiji HSR vs Shide R)
            hsr_n = [(115.0 + (i * 500.0) / m_lon, lat + 32.5 / 111320.0) for i in range(21)]
            hsr_s = [(115.0 + (i * 500.0) / m_lon, lat + 27.5 / 111320.0) for i in range(21)]
            conv_n = [(115.0 + (i * 500.0) / m_lon, lat + 2.5 / 111320.0) for i in range(21)]
            conv_s = [(115.0 + (i * 500.0) / m_lon, lat - 2.5 / 111320.0) for i in range(21)]
            _write_archive(arc, [
                ('rail', {'type': 'HSR', 'service': 'main', 'speed': 300}, hsr_n),
                ('rail', {'type': 'HSR', 'service': 'main', 'speed': 300}, hsr_s),
                ('rail', {'type': 'R', 'service': 'main', 'speed': 120}, conv_n),
                ('rail', {'type': 'R', 'service': 'main', 'speed': 120}, conv_s),
            ])
            g = graph.OsmRailGraph(arc)
            # Even when dirty GTFS sits directly on top of the conventional line (30 m offset),
            # hsr_strict MUST snap onto the parallel HSR track (and conv onto the R track).
            dirty_ref = [(115.0 + (i * 1000.0) / m_lon, lat) for i in range(11)]
            res_hsr = g.match_corridor(dirty_ref, train_class='hsr_strict')
            res_conv = g.match_corridor(dirty_ref, train_class='conv')
            self.assertTrue(res_hsr['ok'], res_hsr)
            self.assertEqual(res_hsr['convM'], 0.0)
            self.assertGreater(res_hsr['hsrM'], 9500.0)
            self.assertTrue(res_conv['ok'], res_conv)
            self.assertEqual(res_conv['hsrM'], 0.0)
            self.assertGreater(res_conv['convM'], 9500.0)

    def test_sanitize_way_zfolds_removes_osm_mapper_backtrack_only(self):
        # Exact Shanhaiguan 143.7 m out-of-order node Z-fold from OSM
        zfold = [
            (119.727729, 39.982112),
            (119.721336, 39.979041),
            (119.722778, 39.979708),
            (119.718961, 39.977818),
        ]
        cleaned = geometry.sanitize_way_zfolds(zfold)
        self.assertEqual(cleaned, [zfold[0], zfold[-1]])

        # Genuine smooth 300 m radius curve must remain completely untouched
        lat = 31.33
        m_lon = 111320.0 * math.cos(math.radians(lat))
        curve = [
            (120.61 + 300.0 * math.sin(s / 300.0) / m_lon, lat + 300.0 * (1.0 - math.cos(s / 300.0)) / 111320.0)
            for s in range(0, 301, 25)
        ]
        self.assertEqual(geometry.sanitize_way_zfolds(curve), curve)


if __name__ == '__main__':
    unittest.main()
