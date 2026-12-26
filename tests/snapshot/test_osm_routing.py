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

    def test_three_tier_classification_and_stop_injection(self):
        high_speed = {'G1', 'T712_post', 'K7933_post', 'D301'}
        ordinary = {'T18_pre', 'K5131_pre', 'Z16', 'N4', 'V101'}
        self.assertEqual(ort.classify_train_tier('G1', 'G1', high_speed, ordinary, '20261102'), 'hsr_strict')
        self.assertEqual(ort.classify_train_tier('T712_post', 'T712', high_speed, ordinary, '20261228'), 'hsr_strict')
        self.assertEqual(ort.classify_train_tier('K7933_post', 'K7933', high_speed, ordinary, '20261228'), 'hsr_strict')
        # Legacy pre-12/28 T and K must stay strictly in conv
        self.assertEqual(ort.classify_train_tier('T18_pre', 'T18', high_speed, ordinary, '20261102'), 'conv')
        self.assertEqual(ort.classify_train_tier('K5131_pre', 'K5131', high_speed, ordinary, '20261102'), 'conv')
        # 160 km/h CR200J D/C (not in high_speed) and suburban S go to mixed_emu
        self.assertEqual(ort.classify_train_tier('D1_cr200j', 'D1', high_speed, ordinary, '20261102'), 'mixed_emu')
        self.assertEqual(ort.classify_train_tier('S201', 'S201', high_speed, ordinary, '20261102'), 'mixed_emu')

        # Stop injection on sparse 20 km straight segment preserves exact length and cuts at midpoint stop
        lon0, lat0 = 115.0, 38.0
        m_lon = 111320.0 * math.cos(math.radians(lat0))
        sparse = [(lon0, lat0), (lon0 + 20000.0 / m_lon, lat0)]
        ds = ort.polyline_cum_m(sparse)
        mid_stop = (lon0 + 10000.0 / m_lon, lat0 + 50.0 / 111320.0)
        new_c, new_ds, cuts = ort.inject_stops_into_polyline(sparse, ds, [mid_stop])
        self.assertEqual(len(cuts), 3)
        self.assertAlmostEqual(new_ds[-1], ds[-1], places=2)
        self.assertAlmostEqual(new_ds[cuts[1]], ds[-1] / 2.0, delta=10.0)

    def test_pass2_hsr_fixes_parallel_conv_without_overcorrecting_old_stations(self):
        with TemporaryDirectory() as tmp:
            arc = Path(tmp) / 'parallel.ndjson.xz'
            lat = 36.75
            m_lon = 111320.0 * math.cos(math.radians(lat))
            # Corridor 1 (15 km): HSR bows 2.0 km north of old R line across 3 ways (like Jiaozji HSR vs Jiaozji R)
            hsr_pts = [
                (118.0 + (i * 1000.0) / m_lon, lat + (2000.0 * math.sin(math.pi * i / 15.0)) / 111320.0)
                for i in range(16)
            ]
            conv_pts = [(118.0 + (i * 1000.0) / m_lon, lat) for i in range(16)]
            # Corridor 2 (15 km, separate lat): old station only connected by R; parallel HSR 1.8 km north doesn't touch goal
            lat2 = 23.15
            m_lon2 = 111320.0 * math.cos(math.radians(lat2))
            old_r = [(113.3 + (i * 1000.0) / m_lon2, lat2) for i in range(16)]
            bypass_hsr = [(113.3 + (i * 1000.0) / m_lon2, lat2 + 1800.0 / 111320.0) for i in range(16)]
            # Corridor 3 (15 km): mixed Qinshen line (京哈线 HSR) with old R 6 km away
            lat3 = 40.50
            m_lon3 = 111320.0 * math.cos(math.radians(lat3))
            qinshen = [(120.0 + (i * 1000.0) / m_lon3, lat3) for i in range(16)]
            old_far_r = [
                (120.0 + (i * 1000.0) / m_lon3, lat3 + (6000.0 * math.sin(math.pi * i / 15.0)) / 111320.0)
                for i in range(16)
            ]

            _write_synthetic_archive(arc, [
                ('rail', {'type': 'HSR', 'service': 'main', 'name': '胶济客专线', 'speed': 250}, hsr_pts[:6]),
                ('rail', {'type': 'HSR', 'service': 'main', 'name': '胶济客专线', 'speed': 250}, hsr_pts[5:11]),
                ('rail', {'type': 'HSR', 'service': 'main', 'name': '胶济客专线', 'speed': 250}, hsr_pts[10:]),
                ('rail', {'type': 'R', 'service': 'main', 'name': '胶济线', 'speed': 120}, conv_pts[:6]),
                ('rail', {'type': 'R', 'service': 'main', 'name': '胶济线', 'speed': 120}, conv_pts[5:11]),
                ('rail', {'type': 'R', 'service': 'main', 'name': '胶济线', 'speed': 120}, conv_pts[10:]),
                ('rail', {'type': 'R', 'service': 'main', 'name': '广深线', 'speed': 160}, old_r),
                ('rail', {'type': 'HSR', 'service': 'main', 'name': '京港高速线', 'speed': 350}, bypass_hsr),
                ('rail', {'type': 'HSR', 'service': 'main', 'name': '京哈线', 'speed': 200}, qinshen[:6]),
                ('rail', {'type': 'HSR', 'service': 'main', 'name': '京哈线', 'speed': 200}, qinshen[5:11]),
                ('rail', {'type': 'HSR', 'service': 'main', 'name': '京哈线', 'speed': 200}, qinshen[10:]),
                ('rail', {'type': 'R', 'service': 'main', 'name': '沈山线', 'speed': 120}, old_far_r[:6]),
                ('rail', {'type': 'R', 'service': 'main', 'name': '沈山线', 'speed': 120}, old_far_r[5:11]),
                ('rail', {'type': 'R', 'service': 'main', 'name': '沈山线', 'speed': 120}, old_far_r[10:]),
            ])
            graph = ort.OsmRailGraph(arc)

            # Dirty GTFS sitting on old 胶济线 must be recovered onto 胶济客专线 via Pass 2A!
            res_fix = graph.match_corridor(conv_pts, train_class='hsr_strict', source_kind='gtfs')
            self.assertTrue(res_fix['ok'], res_fix)
            self.assertEqual(res_fix['passUsed'], 2)
            self.assertGreater(res_fix['hsrM'], 14000.0)
            self.assertEqual(res_fix['convM'], 0.0)

            # Legitimate old-station G train on 广深线 (parallel bypass HSR doesn't serve station) must KEEP 广深线!
            res_old = graph.match_corridor(old_r, train_class='hsr_strict', source_kind='gtfs')
            self.assertTrue(res_old['ok'], res_old)
            self.assertEqual(res_old['passUsed'], 1)
            self.assertGreater(res_old['convM'], 14000.0)

            # Conventional train legitimately on 京哈线 (Qinshen mixed corridor) must NOT be yanked onto far 沈山线!
            res_qs = graph.match_corridor(qinshen, train_class='conv', source_kind='gtfs')
            self.assertTrue(res_qs['ok'], res_qs)
            self.assertEqual(res_qs['passUsed'], 1)
            self.assertGreater(res_qs['hsrM'], 14000.0)

    def test_strip_endpoint_hooks_outermost_only_and_recovers_conv_on_hsr(self):
        lat = 31.30
        m_lon = 111320.0 * math.cos(math.radians(lat))
        # Synthetic station-pin hooks (60 m backwards head hook + 200 m perpendicular tail hook)
        base = [(120.60 + (i * 1000.0) / m_lon, lat) for i in range(16)]
        hooked = [
            (base[0][0] + 60.0 / m_lon, lat + 8.0 / 111320.0),  # goes west from pin to base[0]
            *base,
            (base[-1][0] - 20.0 / m_lon, lat - 200.0 / 111320.0),  # perpendicular tail pin
        ]
        stripped, hs, ts = ort.strip_endpoint_hooks(hooked)
        self.assertTrue(hs and ts)
        self.assertEqual(len(stripped), len(base))
        self.assertAlmostEqual(ort.chord_bearing_from_start(stripped, 300.0), 90.0, delta=2.0)
        self.assertAlmostEqual(ort.chord_bearing_to_end(stripped, 300.0), 90.0, delta=2.0)

        # Genuine gentle station exit curve (600 m radius, ~14 deg per 150 m chord) must NOT be stripped
        curve = []
        r = 600.0
        for i in range(10):
            theta = i * (150.0 / r)
            curve.append((120.60 + (r * math.sin(theta)) / m_lon, lat + (r * (1.0 - math.cos(theta))) / 111320.0))
        kept, hs2, ts2 = ort.strip_endpoint_hooks(curve)
        self.assertFalse(hs2 or ts2)
        self.assertEqual(len(kept), len(curve))

        # 2-point leg must never be reduced below 2 points
        two = [base[0], base[-1]]
        kept2, hs3, ts3 = ort.strip_endpoint_hooks(two)
        self.assertFalse(hs3 or ts3)
        self.assertEqual(len(kept2), 2)

        # End-to-end: conventional display leg sitting on HSR with backwards pin hooks must recover onto parallel R
        with TemporaryDirectory() as tmp:
            arc = Path(tmp) / 'hook_conv.ndjson.xz'
            hsr_pts = list(base)
            conv_pts = [
                (120.60 + (i * 1000.0) / m_lon, lat - (1400.0 * math.sin(math.pi * i / 15.0)) / 111320.0)
                for i in range(16)
            ]
            _write_synthetic_archive(arc, [
                ('rail', {'type': 'HSR', 'service': 'main', 'name': '沪昆高速线', 'speed': 350}, hsr_pts[:6]),
                ('rail', {'type': 'HSR', 'service': 'main', 'name': '沪昆高速线', 'speed': 350}, hsr_pts[5:11]),
                ('rail', {'type': 'HSR', 'service': 'main', 'name': '沪昆高速线', 'speed': 350}, hsr_pts[10:]),
                ('rail', {'type': 'R', 'service': 'main', 'name': '沪昆线', 'speed': 160}, conv_pts[:6]),
                ('rail', {'type': 'R', 'service': 'main', 'name': '沪昆线', 'speed': 160}, conv_pts[5:11]),
                ('rail', {'type': 'R', 'service': 'main', 'name': '沪昆线', 'speed': 160}, conv_pts[10:]),
            ])
            graph = ort.OsmRailGraph(arc)
            res = graph.match_corridor(hooked, train_class='conv', source_kind='display', duration_s=600.0)
            self.assertTrue(res['ok'], res)
            self.assertEqual(res['hsrM'], 0.0)
            self.assertGreater(res['convM'], 14000.0)

    def test_midleg_hairpin_is_pruned_and_routed_directly_through_osm_junction(self):
        # Synthetic junction like Shijiazhuang North / Nanxiang: direct East-West line
        # plus a 4 km dead-end spur branching south. A dirty upstream polyline that shoots
        # 4 km down the spur and reverses 180 deg back out must be pruned & matched onto
        # the direct East-West OSM mainline (never routed down the dead-end spur!).
        with TemporaryDirectory() as tmp:
            arc = Path(tmp) / 'junction.ndjson.xz'
            lat = 31.30
            m_lon = 111320.0 * math.cos(math.radians(lat))
            m_lat = 111320.0
            west_main = [(121.10 + (i * 500.0) / m_lon, lat) for i in range(11)]  # 0..5 km
            east_main = [(121.10 + (5000.0 + i * 500.0) / m_lon, lat) for i in range(11)]  # 5..10 km
            spur = [(121.10 + 5000.0 / m_lon, lat - (i * 500.0) / m_lat) for i in range(9)]  # 4 km south
            _write_synthetic_archive(arc, [
                ('rail', {'type': 'HSR', 'service': 'main', 'name': '京沪高速线', 'speed': 350}, west_main),
                ('rail', {'type': 'HSR', 'service': 'main', 'name': '京沪高速线', 'speed': 350}, east_main),
                ('rail', {'type': 'HSR', 'service': 'main', 'name': '南翔联络线', 'speed': 160}, spur),
            ])
            graph = ort.OsmRailGraph(arc)
            dirty_ref = west_main + spur[1:] + list(reversed(spur[:-1])) + east_main[1:]
            res = graph.match_corridor(dirty_ref, train_class='hsr_strict', source_kind='display', duration_s=300.0)
            self.assertTrue(res['ok'], res)
            self.assertAlmostEqual(res['matchedLen'], 10000.0, delta=300.0)
            # Every routed point must stay on the direct East-West mainline (never enter the south spur)
            min_lat = min(y for _, y in res['coords'])
            self.assertGreater(min_lat, lat - 100.0 / m_lat)

    def test_station_endpoints_do_not_shortcut_at_approach_switch_or_stripped_hook(self):
        # Synthetic HSR double-track 0..10 km with intermediate station at x=5 km and
        # OSM turnout splits 300 m before (4.7 km) and 300 m after (5.3 km) the station.
        # Even with a 250 m corridor offset (making edge cost/m > 1.1) and a stripped
        # station-pin hook, A* must route all the way into the station center so incoming
        # and outgoing chunks weld seamlessly (<= 20 m) instead of leaving a 600 m hole.
        with TemporaryDirectory() as tmp:
            arc = Path(tmp) / 'station_seam.ndjson.xz'
            lat = 22.54
            m_lon = 111320.0 * math.cos(math.radians(lat))
            m_lat = 111320.0
            lon_at = lambda x_m: 114.00 + x_m / m_lon

            def seg(x0, x1, y_m):
                return [(lon_at(x0), lat + y_m / m_lat), (lon_at(x1), lat + y_m / m_lat)]

            # North (left-hand Eastbound) & South (Westbound) main tracks split at 4.7 km and 5.3 km,
            # plus a north siding loop branching at 4.7 km..5.3 km.
            lines = []
            for y_m in (2.5, -2.5):
                lines.append(('rail', {'type': 'HSR', 'service': 'main', 'speed': 300}, seg(0, 4700, y_m)))
                lines.append(('rail', {'type': 'HSR', 'service': 'main', 'speed': 300}, seg(4700, 5300, y_m)))
                lines.append(('rail', {'type': 'HSR', 'service': 'main', 'speed': 300}, seg(5300, 10000, y_m)))
            lines.append(('rail', {'type': 'YARD', 'service': 'siding'}, [
                (lon_at(4700), lat + 2.5 / m_lat),
                (lon_at(4820), lat + 16.0 / m_lat),
                (lon_at(5180), lat + 16.0 / m_lat),
                (lon_at(5300), lat + 2.5 / m_lat),
            ]))
            _write_synthetic_archive(arc, lines)
            graph = ort.OsmRailGraph(arc)

            station_pin = (lon_at(5000), lat)
            # Incoming reference offset 220 m south (raises dev_w > 1.15) with a 240 m station-pin hook
            in_ref = [
                (lon_at(0), lat - 220.0 / m_lat),
                (lon_at(2500), lat - 220.0 / m_lat),
                (lon_at(4760), lat - 220.0 / m_lat),
                station_pin,
            ]
            out_ref = [
                station_pin,
                (lon_at(5240), lat - 220.0 / m_lat),
                (lon_at(7500), lat - 220.0 / m_lat),
                (lon_at(10000), lat - 220.0 / m_lat),
            ]
            res_in = graph.match_corridor(in_ref, train_class='hsr_strict', stop_coords=[station_pin])
            res_out = graph.match_corridor(out_ref, train_class='hsr_strict', stop_coords=[station_pin])
            self.assertTrue(res_in['ok'], res_in)
            self.assertTrue(res_out['ok'], res_out)
            end_in = res_in['coords'][-1]
            start_out = res_out['coords'][0]
            self.assertLessEqual(ort.dist_m(end_in[0], end_in[1], station_pin[0], station_pin[1]), 20.0, end_in)
            self.assertLessEqual(ort.dist_m(start_out[0], start_out[1], station_pin[0], station_pin[1]), 20.0, start_out)
            self.assertLessEqual(ort.dist_m(end_in[0], end_in[1], start_out[0], start_out[1]), 20.0)

    def test_snapshot_osm_routing_coverage_and_invariants(self):
        db_path = ROOT / 'build/app/data/osm-routes.sqlite'
        if not db_path.is_file():
            self.skipTest('Compiled snapshot osm-routes.sqlite not present')
        with closing(sqlite3.connect(db_path)) as db:
            enabled = db.execute('SELECT enabled FROM meta').fetchone()[0]
            self.assertEqual(enabled, 1)
            summary = json.loads(db.execute('SELECT json FROM summary').fetchone()[0])
            self.assertEqual(summary.get('algoVersion'), ort.ALGO_VERSION)
            self.assertGreaterEqual(summary['osmRoutedKmPct'], 85.0, summary)
            self.assertGreaterEqual(summary['directedKmPct'], 65.0, summary)
            self.assertGreater(summary['singleTrackOsmKm'], 0.0, summary)
            # True-denominator check: osm + fallback must equal totalKm
            self.assertAlmostEqual(
                summary['osmRoutedKm'] + summary['fallbackKm'],
                summary['totalKm'],
                delta=5.0,
                msg=summary,
            )
            # Cross-class mis-routing gates must stay tightly bounded nationwide
            self.assertLess(summary['hsrStrictOnConvNearHsrKm'] / max(1.0, summary['totalKm']), 0.005, summary)
            self.assertLess(summary['convOnHsrNearConvKm'] / max(1.0, summary['totalKm']), 0.015, summary)
            single_shapes = db.execute(
                'SELECT count(*) FROM shape_routes WHERE osm_routed=1 AND directed=0'
            ).fetchone()[0]
            self.assertGreater(single_shapes, 0)
            # Regression: Z178 (Suzhou->Shanghai Songjiang->Jiaxing) must route on OSM conventional
            # double-track and stay > 1,000 m clear of Shanghai Hongqiao (121.3189, 31.1942).
            for seq in (24, 25):
                row = db.execute(
                    'SELECT track, directed, osm_routed FROM display_routes WHERE trip=? AND seq=?',
                    ('0h0000Z1780J', seq),
                ).fetchone()
                self.assertIsNotNone(row, f'Missing Z178 display_routes seq={seq}')
                track_blob, directed, osm_routed = row
                self.assertEqual(osm_routed, 1, f'Z178 seq={seq} fell back')
                self.assertEqual(directed, 1, f'Z178 seq={seq} not directed double-track')
                _, coords = ort.unpack_track_arrays(track_blob)
                min_hq = min(ort.dist_m(x, y, 121.3189, 31.1942) for x, y in coords)
                self.assertGreater(min_hq, 1000.0, f'Z178 seq={seq} passed {min_hq:.0f}m from Shanghai Hongqiao')
            # Regression: G1246 (shape-456, incl. 387.5 km Shenyang->Shanhaiguan leg) must be 100% OSM-routed
            g1246_row = db.execute(
                'SELECT spans, osm_routed FROM shape_routes WHERE shape=?',
                ('shape-456',),
            ).fetchone()
            self.assertIsNotNone(g1246_row)
            g1246_spans = ort.unpack_json_raw(g1246_row[0])
            self.assertEqual(g1246_row[1], 1)
            self.assertFalse(any(sp[4] == 0 for sp in g1246_spans), f'G1246 still has fallback spans: {g1246_spans}')
            # Regression: flagship fake mid-leg hairpin U-turns must be eliminated & OSM-routed
            backend_dir = ROOT / 'backend'
            if str(backend_dir) not in sys.path:
                sys.path.insert(0, str(backend_dir))
            from shape_excursions import find_hairpin_excursion
            hairpin_sentinels = [
                ('270000V86600', 15, 45.0, 56.0),   # V866 石家庄北->晋州 (was 64.2 km w/ 6.5 km Shijiazhuang U-turn)
                ('6l000D227905', 30, 72.0, 82.0),   # D2279 上海虹桥->苏州 (was 93.0 km w/ 8.0 km Nanxiang U-turn)
                ('55000C307130', 5, 110.0, 130.0),  # C3071 杭州西->义乌 (was 177.9 km w/ 9.0 km Deqing U-turn)
                ('65000D748702', 3, 16.0, 23.0),    # D7487 常平->东莞南 (was 31.4 km w/ 3.0 km Dongguandong backtrack)
                ('58000G303901', 6, 100.0, 114.0),  # G3039 云霄->汕头 (was 119.5 km w/ 5.5 km Chaoshan U-turn)
                ('5n0000Z1260K', 4, 335.0, 375.0),  # Z126 南昌->武昌 (was 488.7 km w/ 3.0 km Macheng detour)
                ('410000D34200', 4, 125.0, 136.0),  # D342 石家庄北->保定 (was 144.1 km w/ 7.0 km Shijiazhuang U-turn)
                ('620000N18200', 9, 45.0, 51.0),    # N182 商丘南->曹县 (was 52.9 km w/ 1.5 km Caoxian overshoot)
                ('53000C315200', 0, 52.0, 62.0),    # C3152 阜阳西->利辛 (was 65.7 km w/ 2.5 km Fuyangxi backtrack)
            ]
            for tid, seq, lo_km, hi_km in hairpin_sentinels:
                with self.subTest(trip=tid, seq=seq):
                    row = db.execute(
                        'SELECT track, directed, osm_routed FROM display_routes WHERE trip=? AND seq=?',
                        (tid, seq),
                    ).fetchone()
                    self.assertIsNotNone(row, f'Missing display_routes ({tid}, {seq})')
                    track_blob, directed, osm_routed = row
                    self.assertEqual(osm_routed, 1, f'({tid}, {seq}) not OSM-routed')
                    self.assertEqual(directed, 1, f'({tid}, {seq}) not directed double-track')
                    _, coords = ort.unpack_track_arrays(track_blob)
                    km = ort.polyline_length_m(coords) / 1000.0
                    self.assertTrue(lo_km <= km <= hi_km, f'({tid}, {seq}) km={km:.1f} outside [{lo_km},{hi_km}]')
                    self.assertIsNone(find_hairpin_excursion(coords), f'({tid}, {seq}) still has hairpin!')
            # Regression: station-seam continuity must eliminate the old 426 m median A* shortcut hole
            # nationwide and collapse flagship seams (e.g. G6525 at Futian was 215 m).
            both_osm_gaps = []
            for _, track_blob, spans_blob in db.execute('SELECT shape, track, spans FROM shape_routes'):
                _, coords = ort.unpack_track_arrays(track_blob)
                spans = ort.unpack_json_raw(spans_blob)
                for a, b in zip(spans, spans[1:]):
                    if abs(b[2] - a[3]) < 1.0 and b[0] == a[1] + 1 and a[4] in (2, 3) and b[4] in (2, 3):
                        p0, p1 = coords[a[1]], coords[b[0]]
                        both_osm_gaps.append(ort.dist_m(p0[0], p0[1], p1[0], p1[1]))
            if both_osm_gaps:
                both_osm_gaps.sort()
                med_gap = both_osm_gaps[len(both_osm_gaps) // 2]
                p90_gap = both_osm_gaps[int(len(both_osm_gaps) * 0.90)]
                self.assertLessEqual(med_gap, 80.0, f'Median both-OSM station seam regressed: {med_gap:.1f}m')
                self.assertLessEqual(p90_gap, 350.0, f'P90 both-OSM station seam regressed: {p90_gap:.1f}m')
            g6525_row = db.execute('SELECT track, spans FROM shape_routes WHERE shape=?', ('shape-2902',)).fetchone()
            self.assertIsNotNone(g6525_row)
            _, g6525_coords = ort.unpack_track_arrays(g6525_row[0])
            g6525_spans = ort.unpack_json_raw(g6525_row[1])
            g6525_max_gap = max(
                (
                    ort.dist_m(
                        g6525_coords[a[1]][0], g6525_coords[a[1]][1],
                        g6525_coords[b[0]][0], g6525_coords[b[0]][1],
                    )
                    for a, b in zip(g6525_spans, g6525_spans[1:])
                    if abs(b[2] - a[3]) < 1.0 and b[0] == a[1] + 1
                ),
                default=0.0,
            )
            self.assertLessEqual(g6525_max_gap, 60.0, f'G6525 Futian seam regressed: {g6525_max_gap:.1f}m')


if __name__ == '__main__':
    unittest.main()
