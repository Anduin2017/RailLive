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
        for item in lines:
            if len(item) == 3:
                layer, props, pts = item
                is_poly = 0
            else:
                layer, is_poly, props, pts = item
            f.write(json.dumps([layer, is_poly, 1, props, _encode_microdeg(pts)]) + '\n')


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

    def test_platform_clearance_distinguishes_siding_from_center_mainline_and_splices_departure(self):
        with TemporaryDirectory() as tmp:
            arc = Path(tmp) / 'station_platform.ndjson.xz'
            lat = 31.33
            m_lon = 111320.0 * math.cos(math.radians(lat))
            m_lat = 111320.0
            def p(xm, ym):
                return (120.60 + xm / m_lon, lat + ym / m_lat)

            # Standard 2-platform 4-track Chinese HSR station centered at x=2000m:
            # Westbound/north main at y=+2.5m, Eastbound/south main at y=-2.5m (8.5m from platforms!)
            # Platform 1 siding at y=+8.5m (2.5m from North platform polygon at y=+11..+19m)
            # Platform 2 siding at y=-8.5m (2.5m from South platform polygon at y=-11..-19m)
            main_n = [p(0, 2.5), p(1500, 2.5), p(2500, 2.5), p(4000, 2.5)]
            main_s = [p(0, -2.5), p(1500, -2.5), p(2500, -2.5), p(4000, -2.5)]
            # Turnouts at x=1500m and x=2500m (gentle ~1.2 deg frog onto +/-8.5m platform sidings).
            # Deliberately omit any interior vertex along x=1750..2250m to mirror straight real HSR
            # OSM tracks whose vertices sit only at throat switches outside the 440m platform polygon.
            plat_n = [p(1500, 2.5), p(1750, 8.5), p(2250, 8.5), p(2500, 2.5)]
            plat_s = [p(1500, -2.5), p(1750, -8.5), p(2250, -8.5), p(2500, -2.5)]
            plat_poly_n = [p(1780, 11.0), p(2220, 11.0), p(2220, 19.0), p(1780, 19.0), p(1780, 11.0)]
            plat_poly_s = [p(1780, -11.0), p(2220, -11.0), p(2220, -19.0), p(1780, -19.0), p(1780, -11.0)]

            _write_archive(arc, [
                ('rail', 0, {'type': 'HSR', 'service': 'main', 'speed': 350}, main_n),
                ('rail', 0, {'type': 'HSR', 'service': 'main', 'speed': 350}, main_s),
                ('rail', 0, {'type': 'YARD', 'service': 'siding', 'speed': 80}, plat_n),
                ('rail', 0, {'type': 'YARD', 'service': 'siding', 'speed': 80}, plat_s),
                ('platform', 1, {}, plat_poly_n),
                ('platform', 1, {}, plat_poly_s),
            ])
            g = graph.OsmRailGraph(arc)

            # Verify polygon clearance tags ONLY the platform sidings (d=2.5m), NOT center mainlines (d=8.5m)!
            main_center_edges = [
                e for e in g.edges
                if e.rail_type == 'HSR' and 1800 <= ((e.coords[0][0] + e.coords[-1][0]) * 0.5 - 120.60) * m_lon <= 2200
            ]
            siding_edges = [e for e in g.edges if e.rail_type == 'YARD']
            self.assertTrue(main_center_edges and all(not e.is_platform for e in main_center_edges))
            self.assertTrue(siding_edges and all(e.is_platform for e in siding_edges))

            # Stopping train eastbound: leg 1 (0 -> 2000m) and leg 2 (2000m -> 4000m).
            # Even when the GTFS reference runs dead-center along y=0, stopping endpoints MUST choose
            # the passenger platform track (is_platform=True), NOT the platformless center mainline!
            leg1_ref = [p(0, 0), p(1000, 0), p(2000, 0)]
            leg2_ref = [p(2000, 0), p(3000, 0), p(4000, 0)]
            res1 = g.match_corridor(leg1_ref, train_class='hsr_strict', stop_coords=[p(2000, 0)])
            res2 = g.match_corridor(leg2_ref, train_class='hsr_strict', stop_coords=[p(2000, 0)])
            self.assertTrue(res1['ok'] and res2['ok'], (res1, res2))
            self.assertTrue(res1['endIsPlatform'], 'Arrival must stop at a passenger platform siding')
            self.assertTrue(res2['startIsPlatform'], 'Departure must start from a passenger platform siding')

            # Also verify non-stop pass-through (0 -> 4000m) stays on the 0.94x center HSR mainline!
            nonstop_ref = [p(0, 0), p(2000, 0), p(4000, 0)]
            res_ns = g.match_corridor(nonstop_ref, train_class='hsr_strict')
            self.assertTrue(res_ns['ok'], res_ns)
            all_y = [abs((pt[1] - lat) * m_lat) for pt in res_ns['coords']]
            self.assertTrue(all_y and max(all_y) < 4.0, f'Non-stop train should stay on center mainline, got y={all_y}')

            # Verify local throat splice: force arrival onto south platform siding while forcing
            # outgoing res_main onto north/center mainline -> splice must seamlessly exit south siding!
            south_east_eid = next(
                e.eid for e in g.edges
                if e.rail_type == 'YARD' and e.mid_lat < lat and 60 <= e.out_bearing <= 120
            )
            fake_main_next = dict(res_ns)
            # Slice res_ns from x=2000m onward as an independent mainline departure
            main_east_mid = next(
                e.eid for e in g.edges
                if e.rail_type == 'HSR' and e.mid_lat < lat
                and 1800 <= ((e.coords[0][0] + e.coords[-1][0]) * 0.5 - 120.60) * m_lon <= 2200
                and 60 <= e.out_bearing <= 120
            )
            main_east_tail = next(
                e.eid for e in g.edges
                if e.rail_type == 'HSR' and e.mid_lat < lat
                and ((e.coords[0][0] + e.coords[-1][0]) * 0.5 - 120.60) * m_lon > 2600
                and 60 <= e.out_bearing <= 120
            )
            fake_main_next = {
                'ok': True,
                'coords': [p(2000, -2.5), p(2500, -2.5), p(4000, -2.5)],
                'headSeq': [main_east_mid, main_east_tail],
                'endEid': main_east_tail,
            }
            spliced = ort.splice_station_departure(
                g, south_east_eid, p(2000, -8.5), 90.0, fake_main_next, 'hsr_strict', [p(2000, 0)],
            )
            self.assertIsNotNone(spliced, 'Local station-throat splice must bridge south platform onto eastbound mainline')
            self.assertLess(geometry.dist_m(spliced[0][0], spliced[0][1], *p(2000, -8.5)), 0.5)
            self.assertLess(geometry.dist_m(spliced[-1][0], spliced[-1][1], *p(4000, -2.5)), 0.5)


if __name__ == '__main__':
    unittest.main()
