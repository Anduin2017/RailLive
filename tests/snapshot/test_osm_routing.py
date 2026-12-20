"""Unit and snapshot regression tests for Phase 2 nationwide OSM corridor routing."""
from contextlib import closing
import json
import lzma
import math
import sqlite3
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools/snapshot'))
import osm_route_tracks as ort


def _encode_microdeg(pts):
    out = []
    px = py = 0
    for lon, lat in pts:
        ix = int(round(lon * 1e6))
        iy = int(round(lat * 1e6))
        out.extend((ix - px, iy - py))
        px, py = ix, iy
    return out


def _write_synthetic_archive(path: Path, lines):
    with lzma.open(path, 'wt', encoding='utf-8') as f:
        for layer, props, pts in lines:
            f.write(json.dumps([layer, 0, 1, props, _encode_microdeg(pts)]) + '\n')


class OsmRoutingUnitTest(unittest.TestCase):
    def test_detect_reversals_distinguishes_true_reversal_from_dogleg(self):
        # True station reversal: 1 km East, then 1 km back West at same station.
        lon0, lat0 = 120.30, 36.06
        m_lon = 111320.0 * math.cos(math.radians(lat0))
        rev_pts = [(lon0 + (i * 100.0) / m_lon, lat0) for i in range(11)]
        rev_pts += [(lon0 + ((10 - i) * 100.0) / m_lon, lat0 + 5.0 / 111320.0) for i in range(1, 11)]
        revs = ort.detect_reversals(rev_pts)
        self.assertEqual(len(revs), 1, revs)
        self.assertIn(revs[0], (9, 10, 11))

        # Short 90 m GTFS hub dog-leg (like T7576): must NOT be treated as a station reversal.
        dogleg = [
            (lon0, lat0),
            (lon0 + 500.0 / m_lon, lat0),
            (lon0 + 500.0 / m_lon, lat0 + 90.0 / 111320.0),
            (lon0 + 1200.0 / m_lon, lat0 + 90.0 / 111320.0),
        ]
        self.assertEqual(ort.detect_reversals(dogleg), [])

    def test_adaptive_simplify_preserves_station_detail_and_thins_mainline(self):
        lon0, lat0 = 118.80, 32.00
        m_lon = 111320.0 * math.cos(math.radians(lat0))
        # Subtle 1.6 m lateral wiggle every 100 m along a 6 km line; stop at origin only.
        pts = [
            (lon0 + (i * 100.0) / m_lon, lat0 + (1.6 if i % 2 else 0.0) / 111320.0)
            for i in range(61)
        ]
        out = ort.adaptive_simplify_dp_m(pts, [(lon0, lat0)], hub_tol_m=1.0, main_tol_m=2.5, hub_radius_m=1500.0)
        near_count = sum(1 for x, y in out if ort.dist_m(x, y, lon0, lat0) <= 1500.0)
        far_count = len(out) - near_count
        self.assertGreaterEqual(near_count, 10)
        self.assertLessEqual(far_count, 8)

    def test_stop_anchored_reparameterization_preserves_exact_stop_distances(self):
        lon0, lat0 = 118.80, 32.00
        m_lon = 111320.0 * math.cos(math.radians(lat0))
        orig_coords = [(lon0 + (i * 1000.0) / m_lon, lat0) for i in range(11)]
        orig_ds = ort.polyline_cum_m(orig_coords)
        # Slightly curved OSM path (50 m lateral offset + gentle bow)
        osm_coords = [
            (lon0 + (i * 500.0) / m_lon, lat0 + (50.0 + 30.0 * math.sin(math.pi * i / 20.0)) / 111320.0)
            for i in range(21)
        ]
        mid_stop = orig_coords[5]
        ds, coords, spans = ort.reparameterize_chunk_with_stops(
            osm_coords, orig_ds, orig_coords, [mid_stop], ort.FLAG_DIRECTED | ort.FLAG_OSM_ROUTED
        )
        self.assertAlmostEqual(ds[0], orig_ds[0], places=2)
        self.assertAlmostEqual(ds[-1], orig_ds[-1], places=2)
        self.assertTrue(all(a <= b for a, b in zip(ds, ds[1:])))
        self.assertGreaterEqual(len(spans), 2)
        # The interior stop must be pinned to orig_ds[5] within 1 metre.
        closest = min(range(len(coords)), key=lambda i: ort.dist_m(coords[i][0], coords[i][1], mid_stop[0], mid_stop[1]))
        self.assertAlmostEqual(ds[closest], orig_ds[5], delta=1.0)

    def test_double_track_left_hand_single_track_and_length_circuit_breaker(self):
        with TemporaryDirectory() as tmp:
            arc = Path(tmp) / 'mini.ndjson.xz'
            lat = 32.00
            m_lon = 111320.0 * math.cos(math.radians(lat))
            # 1) Parallel 5 m HSR double-track East-West (12 km)
            north_rail = [(118.0 + (i * 500.0) / m_lon, lat + 2.5 / 111320.0) for i in range(25)]
            south_rail = [(118.0 + (i * 500.0) / m_lon, lat - 2.5 / 111320.0) for i in range(25)]
            # 2) Single-track western conventional line (12 km)
            lat_s = 36.50
            m_lon_s = 111320.0 * math.cos(math.radians(lat_s))
            single_rail = [(95.0 + (i * 500.0) / m_lon_s, lat_s) for i in range(25)]
            # 3) Detour track (+12% extra length -> must trip <=5% circuit breaker for >=10 km!)
            lat_d = 34.00
            m_lon_d = 111320.0 * math.cos(math.radians(lat_d))
            detour_rail = [
                (108.0 + (i * 500.0) / m_lon_d, lat_d + (380.0 if i % 2 else -380.0) / 111320.0)
                for i in range(25)
            ]
            detour_rail[0] = (108.0, lat_d)
            detour_rail[-1] = (108.0 + 12000.0 / m_lon_d, lat_d)

            _write_synthetic_archive(arc, [
                ('rail', {'type': 'HSR', 'service': 'main', 'speed': 350}, north_rail),
                ('rail', {'type': 'HSR', 'service': 'main', 'speed': 350}, south_rail),
                ('rail', {'type': 'R', 'service': 'main', 'speed': 120}, single_rail),
                ('rail', {'type': 'R', 'service': 'main', 'speed': 120}, detour_rail),
            ])
            graph = ort.OsmRailGraph(arc)

            # Eastbound on double-track must pick China left-hand (North) rail with flags=3.
            gtfs_eb = [(118.0 + (i * 1000.0) / m_lon, lat) for i in range(13)]
            res_eb = graph.match_corridor(gtfs_eb, train_class='hsr')
            self.assertTrue(res_eb['ok'], res_eb)
            self.assertTrue(res_eb['directed'])
            self.assertEqual(res_eb['flags'], ort.FLAG_DIRECTED | ort.FLAG_OSM_ROUTED)
            mid_lat_eb = res_eb['coords'][len(res_eb['coords']) // 2][1]
            self.assertGreater(mid_lat_eb, lat)

            # Westbound on double-track must pick South rail (China left-hand) with flags=3.
            res_wb = graph.match_corridor(list(reversed(gtfs_eb)), train_class='hsr')
            self.assertTrue(res_wb['ok'], res_wb)
            self.assertTrue(res_wb['directed'])
            mid_lat_wb = res_wb['coords'][len(res_wb['coords']) // 2][1]
            self.assertLess(mid_lat_wb, lat)

            # Single-track western conventional line must set osmRouted=True, directed=False (flags=2).
            gtfs_single = [(95.0 + (i * 1000.0) / m_lon_s, lat_s + 20.0 / 111320.0) for i in range(13)]
            res_s = graph.match_corridor(gtfs_single, train_class='conv')
            self.assertTrue(res_s['ok'], res_s)
            self.assertFalse(res_s['directed'])
            self.assertEqual(res_s['flags'], ort.FLAG_OSM_ROUTED)

            # Detour >5% on >=10 km chunk must trip circuit breaker cleanly.
            gtfs_detour = [(108.0 + (i * 1000.0) / m_lon_d, lat_d) for i in range(13)]
            res_d = graph.match_corridor(gtfs_detour, train_class='conv')
            self.assertFalse(res_d['ok'], res_d)
            self.assertIn(res_d['reason'], ('len_circuit_breaker', 'corridor_deviation', 'disconnected'))

    def test_snapshot_osm_routing_coverage_and_invariants(self):
        db_path = ROOT / 'build/app/data/osm-routes.sqlite'
        if not db_path.is_file():
            self.skipTest('Compiled snapshot osm-routes.sqlite not present')
        with closing(sqlite3.connect(db_path)) as db:
            enabled = db.execute('SELECT enabled FROM meta').fetchone()[0]
            self.assertEqual(enabled, 1)
            summary = json.loads(db.execute('SELECT json FROM summary').fetchone()[0])
            self.assertGreaterEqual(summary['osmRoutedKmPct'], 80.0, summary)
            self.assertGreaterEqual(summary['directedKmPct'], 60.0, summary)
            self.assertGreater(summary['singleTrackOsmKm'], 0.0, summary)
            single_shapes = db.execute(
                'SELECT count(*) FROM shape_routes WHERE osm_routed=1 AND directed=0'
            ).fetchone()[0]
            self.assertGreater(single_shapes, 0)


if __name__ == '__main__':
    unittest.main()
