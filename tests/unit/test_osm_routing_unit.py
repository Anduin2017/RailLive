"""Pure unit tests for the modular `osm_routing` package (no snapshot required)."""
from contextlib import closing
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

    def test_virtual_platform_dispatcher_colors_overlapping_trains_and_skips_disjoint_days(self):
        import sqlite3

        with TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            arc = tdir / 'hub.ndjson.xz'
            lat = 31.33
            m_lon = 111320.0 * math.cos(math.radians(lat))
            m_lat = 111320.0

            def p(xm, ym):
                return (120.60 + xm / m_lon, lat + ym / m_lat)

            # Multi-platform eastbound corridor centered at x=2500m with TWO north platform tracks
            # (y=+8.5m and y=+20.5m, flanking an island platform at y=+11..+18m).
            main_n = [p(0, 2.5), p(1500, 2.5), p(1700, 2.5), p(3300, 2.5), p(3500, 2.5), p(5000, 2.5)]
            main_s = [p(0, -2.5), p(5000, -2.5)]
            plat_1 = [p(1700, 2.5), p(1950, 8.5), p(3050, 8.5), p(3300, 2.5)]
            plat_2 = [p(1500, 2.5), p(1850, 20.5), p(3150, 20.5), p(3500, 2.5)]
            island = [p(2200, 11.0), p(2800, 11.0), p(2800, 18.0), p(2200, 18.0), p(2200, 11.0)]

            _write_archive(arc, [
                ('rail', 0, {'type': 'HSR', 'service': 'main', 'speed': 350}, main_n),
                ('rail', 0, {'type': 'HSR', 'service': 'main', 'speed': 350}, main_s),
                ('rail', 0, {'type': 'YARD', 'service': 'siding', 'speed': 80}, plat_1),
                ('rail', 0, {'type': 'YARD', 'service': 'siding', 'speed': 80}, plat_2),
                ('platform', 1, {}, island),
            ])
            g = graph.OsmRailGraph(arc)

            # Build minimal trains.sqlite & relations.sqlite with 3 trips sharing shape S1:
            # - T1 & T2 overlap at HUB on 20261227 (12:10..12:14 vs 12:11..12:15) -> T2 MUST move to plat_2!
            # - T3 overlaps in clock time (12:11..12:15) ONLY on 20261228 (disjoint day) -> T3 keeps base plat_1!
            tr_db = tdir / 'trains.sqlite'
            rel_db = tdir / 'relations.sqlite'
            with closing(sqlite3.connect(tr_db)) as db, db:
                db.executescript("""
                    CREATE TABLE stops(id TEXT, name TEXT, lat REAL, lon REAL);
                    CREATE TABLE dates(service TEXT, date TEXT, kind INTEGER);
                    CREATE TABLE trips(id TEXT, number TEXT, service TEXT, shape TEXT);
                    CREATE TABLE times(trip TEXT, station TEXT, seq INTEGER, arrival TEXT, departure TEXT);
                """)
                db.executemany('INSERT INTO stops VALUES(?,?,?,?)', [
                    ('A', '始发', p(0, 0)[1], p(0, 0)[0]),
                    ('HUB', '大站', p(2500, 0)[1], p(2500, 0)[0]),
                    ('B', '终到', p(5000, 0)[1], p(5000, 0)[0]),
                ])
                db.executemany('INSERT INTO dates VALUES(?,?,1)', [('S_D1', '20261227'), ('S_D2', '20261228')])
                db.executemany('INSERT INTO trips VALUES(?,?,?,?)', [
                    ('T1', 'G1', 'S_D1', 'S1'),
                    ('T2', 'G2', 'S_D1', 'S1'),
                    ('T3', 'G3', 'S_D2', 'S1'),
                ])
                db.executemany('INSERT INTO times VALUES(?,?,?,?,?)', [
                    ('T1', 'A', 1, '12:00:00', '12:00:00'), ('T1', 'HUB', 2, '12:10:00', '12:14:00'), ('T1', 'B', 3, '12:24:00', '12:24:00'),
                    ('T2', 'A', 1, '12:01:00', '12:01:00'), ('T2', 'HUB', 2, '12:11:00', '12:15:00'), ('T2', 'B', 3, '12:25:00', '12:25:00'),
                    ('T3', 'A', 1, '12:01:00', '12:01:00'), ('T3', 'HUB', 2, '12:11:00', '12:15:00'), ('T3', 'B', 3, '12:25:00', '12:25:00'),
                ])
            base_coords = [
                p(0, 2.5), p(500, 2.5), p(1000, 2.5), p(1500, 2.5), p(1700, 2.5),
                p(1950, 8.5), p(2500, 8.5), p(3050, 8.5),
                p(3300, 2.5), p(3500, 2.5), p(4000, 2.5), p(4500, 2.5), p(5000, 2.5),
            ]
            base_ds = geometry.polyline_cum_m(base_coords)
            stop_d = base_ds[6]
            with closing(sqlite3.connect(rel_db)) as rdb, rdb:
                rdb.execute('CREATE TABLE profiles(trip TEXT, anchors BLOB)')
                ablob = geometry.pack_blob([0.0, round(stop_d, 2), round(base_ds[-1], 2)])
                rdb.executemany('INSERT INTO profiles VALUES(?,?)', [('T1', ablob), ('T2', ablob), ('T3', ablob)])

            base_spans = [[0, 6, 0.0, round(stop_d, 2), 3], [6, len(base_coords) - 1, round(stop_d, 2), round(base_ds[-1], 2), 3]]
            overrides, metrics = ort.dispatch_hub_platforms(
                g, tr_db, rel_db, {'T1': 'hsr_strict', 'T2': 'hsr_strict', 'T3': 'hsr_strict'},
                {'S1': (base_ds, base_coords, base_spans, None, 1, 1)},
            )
            self.assertEqual(metrics['dispatchConflictsResolved'], 1, metrics)
            self.assertEqual(list(overrides.keys()), ['trip:T2'], 'Only same-day overlapping T2 should be dispatched')
            ods, ocoords, ospans, _, _, _ = overrides['trip:T2']
            # T2 stop at stop_d must now sit on plat_2 (y = +20.5 m) with EXACT preserved stop mileage!
            v_stop = min(range(len(ods)), key=lambda i: abs(ods[i] - stop_d))
            self.assertAlmostEqual(ods[v_stop], stop_d, delta=0.1)
            stop_y_m = (ocoords[v_stop][1] - lat) * m_lat
            self.assertAlmostEqual(stop_y_m, 20.5, delta=0.8, msg=f'T2 expected on plat_2 y=20.5m, got {stop_y_m:.2f}m')
            self.assertEqual(ospans[0][1], v_stop)
            self.assertEqual(ospans[1][0], v_stop)

    def test_unified_seam_stitcher_bridges_cross_yard_display_to_shape(self):
        """Bidirectional throat stitcher must unify cross-yard display->shape seams to 0.0 m."""
        import sqlite3
        lat = 31.97
        m_lat = 111320.0
        m_lon = 111320.0 * math.cos(math.radians(lat))

        def p(xm, ym):
            return (round(118.79 + xm / m_lon, 6), round(lat + ym / m_lat, 6))

        # Yard A (y=+80m, north HSR yard): enters from West main, exits East via 3.2 km flying junction to South line!
        # Yard B (y=0m, south line): isolated from West main, goes straight East to South line.
        west_in = [p(0, 80), p(1000, 80), p(2000, 80), p(3000, 80)]
        yard_a_plat = [p(3000, 80), p(3500, 80), p(4000, 80)]
        east_chord = [p(4000, 80), p(5000, 80), p(6000, 40), p(7200, 0)]
        yard_b_south = [p(3000, 0), p(3500, 0), p(4000, 0), p(5500, 0), p(7200, 0)]
        south_east_out = [p(7200, 0), p(8500, 0), p(11000, 0), p(15000, 0)]
        plat_a = [p(3300, 77), p(3700, 77), p(3700, 73), p(3300, 73), p(3300, 77)]

        with TemporaryDirectory() as td:
            tdir = Path(td)
            arc = tdir / 'hub.ndjson.xz'
            _write_archive(arc, [
                ('rail', 0, {'type': 'HSR', 'service': 'main', 'speed': 350}, west_in),
                ('rail', 0, {'type': 'HSR', 'service': 'siding', 'speed': 120}, yard_a_plat),
                ('rail', 0, {'type': 'HSR', 'service': 'main', 'speed': 250}, east_chord),
                ('rail', 0, {'type': 'HSR', 'service': 'main', 'speed': 250}, yard_b_south),
                ('rail', 0, {'type': 'HSR', 'service': 'main', 'speed': 300}, south_east_out),
                ('platform', 1, {}, plat_a),
            ])
            g = graph.OsmRailGraph(arc)
            rev_adj = ort.platform_dispatch._build_rev_turn_adj(g) if hasattr(ort, 'platform_dispatch') else None
            if rev_adj is None:
                from osm_routing.platform_dispatch import _build_rev_turn_adj
                rev_adj = _build_rev_turn_adj(g)

            tr_db = tdir / 'trains.sqlite'
            rel_db = tdir / 'relations.sqlite'
            with closing(sqlite3.connect(tr_db)) as db, db:
                db.executescript("""
                    CREATE TABLE stops(id TEXT, name TEXT, lat REAL, lon REAL);
                    CREATE TABLE trips(id TEXT, number TEXT, service TEXT, shape TEXT);
                    CREATE TABLE times(trip TEXT, station TEXT, seq INTEGER, arrival TEXT, departure TEXT);
                """)
                db.executemany('INSERT INTO stops VALUES(?,?,?,?)', [
                    ('W', '西站', p(0, 80)[1], p(0, 80)[0]),
                    ('NKH', '南京南', p(3500, 40)[1], p(3500, 40)[0]),
                    ('E', '东站', p(15000, 0)[1], p(15000, 0)[0]),
                ])
                db.execute("INSERT INTO trips VALUES('G950T','G950','S1','')")
                db.executemany('INSERT INTO times VALUES(?,?,?,?,?)', [
                    ('G950T', 'W', 1, '11:00:00', '11:00:00'),
                    ('G950T', 'NKH', 2, '12:03:00', '12:09:00'),
                    ('G950T', 'E', 3, '12:36:00', '12:36:00'),
                ])

            # Arriving display leg ends at Yard A (y=80m), departing shape leg starts at Yard B (y=0m) -> 80m jump!
            disp_coords = [p(0, 80), p(1000, 80), p(2000, 80), p(3000, 80), p(3500, 80)]
            disp_ds = geometry.polyline_cum_m(disp_coords)
            shape_coords = [p(3500, 0), p(4000, 0), p(5500, 0), p(7200, 0), p(8500, 0), p(11000, 0), p(15000, 0)]
            shape_ds = [round(10000.0 + d, 2) for d in geometry.polyline_cum_m(shape_coords)]
            with closing(sqlite3.connect(rel_db)) as rdb, rdb:
                rdb.execute('CREATE TABLE profiles(trip TEXT, anchors BLOB)')
                rdb.execute('INSERT INTO profiles VALUES(?,?)', ('G950T', geometry.pack_blob([None, 10000.0, shape_ds[-1]])))

            shape_full = {'inferred:G950T': (shape_ds, shape_coords, [[0, len(shape_coords) - 1, 10000.0, shape_ds[-1], 3]], [None, [0, len(shape_coords) - 1]], 1, 1)}
            trip_ov = {}
            disp_full = {('G950T', 0): (disp_ds, disp_coords, [[0, len(disp_coords) - 1, 0.0, disp_ds[-1], 3]], 1, 1)}
            metrics = ort.stitch_display_seams(
                g, rev_adj, tr_db, rel_db, {'G950T': 'hsr_strict'}, shape_full, trip_ov, disp_full,
            )
            self.assertEqual(metrics['displaySeamsBidirectionalBridged'], 1, metrics)
            self.assertIn('trip:G950T', trip_ov)
            new_d_end = disp_full[('G950T', 0)][1][-1]
            new_s_start = trip_ov['trip:G950T'][1][0]
            self.assertLess(geometry.dist_m(new_d_end[0], new_d_end[1], new_s_start[0], new_s_start[1]), 0.5)
            self.assertAlmostEqual(trip_ov['trip:G950T'][0][0], 10000.0, delta=0.05)

    def test_mountain_spiral_is_not_over_pruned_and_length_compression_is_guarded(self):
        # Synthetic Chengkun-like 7.6 km mountain spiral between two stations 2.0 km apart:
        # _clean_reference_corridor must NOT prune >28% of the chunk, and match_corridor must
        # never emit an OSM shortcut whose matchedLen / orig_len drops below 0.60.
        lat = 28.75
        m_lon = 111320.0 * math.cos(math.radians(lat))
        m_lat = 111320.0

        def p(xm, ym):
            return (102.60 + xm / m_lon, lat + ym / m_lat)

        spiral_ref = (
            [p(0, i * 200) for i in range(6)]                 # 1.0 km north
            + [p(i * 250, 1000) for i in range(1, 11)]        # 2.5 km east
            + [p(2500, 1000 + i * 250) for i in range(1, 3)]  # 0.5 km north
            + [p(2500 - i * 250, 1500) for i in range(1, 11)] # 2.5 km west (500 m north of lower arm)
            + [p(0, 1500 + i * 200) for i in range(1, 6)]     # 1.0 km north
        )
        _, _, _, _, clean_ref, gtfs_len, orig_len, hairpin_pruned = matcher._clean_reference_corridor(spiral_ref)
        self.assertFalse(hairpin_pruned)
        self.assertGreaterEqual(gtfs_len, 0.95 * orig_len)
        self.assertGreaterEqual(len(clean_ref), len(spiral_ref) - 2)

        with TemporaryDirectory() as tmp:
            arc = Path(tmp) / 'spiral.ndjson.xz'
            # Only provide a 2.5 km direct shortcut rail (no 7.5 km spiral in OSM):
            # orig_len_ratio_guard must reject the shortcut rather than squishing carriage spacing to 0.33x.
            shortcut = [p(0, i * 250) for i in range(11)]
            _write_archive(arc, [('rail', {'type': 'R', 'service': 'main', 'speed': 80}, shortcut)])
            g = graph.OsmRailGraph(arc)
            res = g.match_corridor(spiral_ref, train_class='conv')
            self.assertFalse(res['ok'], res)


if __name__ == '__main__':
    unittest.main()
