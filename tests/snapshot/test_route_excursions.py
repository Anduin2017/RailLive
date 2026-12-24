"""Check real station visits and false excursions in the effective offline routes."""
import gzip
import json
from pathlib import Path
from contextlib import closing
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'build/app'))
from line_live import indexed_profile
from corridor_paths import CorridorNetwork
from region_live import trip_display
from train_relations import timetable
from shape_excursions import (
    cumulative,
    find_hairpin_excursion,
    prune_hairpin_excursions,
    repair_shapes,
    simplify_leg,
    station_hits,
)


class RouteExcursionTest(unittest.TestCase):
    def test_shijiazhuang_terminal(self):
        trip = '24000G672104'
        stops = timetable()[0][trip][3]
        self.assertEqual([s for s, _, _ in stops][-2:], ['DOP', 'SJP'])
        anchors = indexed_profile(trip)[2]
        self.assertGreater(anchors[-1]-anchors[-2], 77500)
        self.assertLess(anchors[-1]-anchors[-2], 82500)
        self.assertFalse(any(leg['seq']==len(stops)-2 for leg in trip_display(trip)))

    def test_known_excess_mileage(self):
        for number,seq,lo,hi in [('S5127',0,2.8,4),('C2601',0,20,24),('C1158',4,27,34),('D962',3,390,440)]:
            trip = next(i for i,r in timetable()[0].items() if r[0]==number)
            override = next((leg for leg in trip_display(trip) if leg['seq']==seq),None)
            anchors = indexed_profile(trip)[2]
            km = (override['path'][-1][0] if override else anchors[seq+1]-anchors[seq])/1000
            self.assertTrue(lo<km<hi,(number,km))

    def test_conventional_overnight_corridors(self):
        from region_live import station_locations
        from departure_paths import geographic
        locations=station_locations()
        cases=[
            ('490000V39800',18,58,66,['HJF'],'底图接轨推测'),
            ('410000V44800',0,430,470,['OLY','XIF'],'底图接轨推测'),
            ('570000Z53600',10,430,470,['XIF','OLY'],'底图接轨推测'),
            ('430000V76800',8,450,500,['SZN','ALN'],'径路不确定'),
            ('670000V76700',13,450,500,['ALN','SZN'],'径路不确定'),
        ]
        for trip,seq,lo,hi,checkpoints,kind in cases:
            with self.subTest(trip=trip):
                leg=next(row for row in trip_display(trip) if row['seq']==seq)
                self.assertEqual(leg['kind'],kind)
                distances=[row[0] for row in leg['path']]
                path=[row[1:] for row in leg['path']]
                self.assertTrue(lo*1000<distances[-1]<hi*1000)
                previous=0
                for code in checkpoints:
                    mapped,gtfs=locations[code]
                    position=geographic(mapped) if mapped else gtfs
                    visits=[at for _,at,_,_ in station_hits(position,path,distances,750) if at>previous]
                    self.assertTrue(visits,code)
                    previous=min(visits)

    def test_conflicting_peer_corridors(self):
        from departure_paths import TimetableCorridors
        from types import SimpleNamespace
        path=[(110+i*.1,30.) for i in range(11)]
        locations={'a':(None,path[2]),'b':(None,path[8]),'c':(None,(110.5,30.4))}
        routes=TimetableCorridors({},set(),{},SimpleNamespace(locations=locations),None)
        self.assertEqual(routes.station_evidence([('a','b')],path),(True,False))
        self.assertEqual(routes.station_evidence([('a','b'),('c',)],path),(True,True))
        self.assertEqual(routes.station_evidence([('b','a')],path),(False,True))

    def test_nanjing_to_hefei_fallback_uses_direct_corridor(self):
        trip = '55000G726860'
        self.assertEqual([s for s, _, _ in timetable()[0][trip][3][5:7]], ['NKH', 'HFH'])
        leg = next(leg for leg in trip_display(trip) if leg['seq']==5)
        self.assertEqual(leg['kind'], '底图接轨推测')
        path = [p[1:] for p in leg['path']]
        distances = [p[0] for p in leg['path']]
        self.assertTrue(150000<distances[-1]<158000)
        quanjiao = next(station_hits((118.277426,32.0623412),path,distances,1500))
        feidong = next(station_hits((117.4799073,31.8640865),path,distances,1500))
        self.assertLess(quanjiao[1],feidong[1])
        self.assertFalse(any(station_hits((118.3860019,31.349784),path,distances,2000)))

    def test_yangzhou_to_hefei_uses_connected_cross_line_corridor(self):
        leg = next(leg for leg in trip_display('5l000D556202') if leg['seq']==7)
        self.assertEqual(leg['kind'], '底图接轨推测')
        path = [p[1:] for p in leg['path']]
        distances = [p[0] for p in leg['path']]
        self.assertTrue(215000<distances[-1]<225000)
        self.assertTrue(any(station_hits((118.277426,32.0623412),path,distances,1500)))
        self.assertFalse(any(station_hits((118.3860019,31.349784),path,distances,2000)))

    def test_shanghai_nanjing_conventional_service_stays_on_its_own_line(self):
        from osm_route_tracks import load_shape_route
        legs = {leg['seq']:leg for leg in trip_display('76000K115820')}
        routed = load_shape_route('inferred:76000K115820')
        rail = CorridorNetwork()
        for seq, expected in [(18,64000), (20,39000), (22,84000)]:
            with self.subTest(seq=seq):
                if seq in legs:
                    leg = legs[seq]
                    self.assertIn(leg['kind'], {'底图推测', '底图接轨推测'})
                    self.assertLess(abs(leg['path'][-1][0]-expected),1500)
                    pts = [point[1:] for point in leg['path']]
                else:
                    self.assertIsNotNone(routed)
                    ds, coords, _, inferred_legs, _, _ = routed
                    a, b = inferred_legs[seq]
                    self.assertLess(abs((ds[b] - ds[a]) - expected), 1500)
                    pts = coords[a:b + 1]
                self.assertFalse(rail.follows_parallel_high_speed(pts, '京沪线'))
        self.assertEqual(trip_display('5i000G707501'), [])

    def test_cross_line_route_requires_mapped_connections(self):
        a,b,c,d = (115,35),(115.01,35),(115.02,35),(115.03,35)
        net = CorridorNetwork.__new__(CorridorNetwork)
        start,middle,end = ('A线','R'),('B线','R'),('C线','R')
        net.tags = {(a,b):{start},(b,c):{middle},(c,d):{end}}
        self.assertFalse(net.station_line_support([a,b,c,d],['A线'],['C线']))
        self.assertTrue(net.connected_station_route([a,b,c,d],['A线'],['C线']))
        del net.tags[b,c]
        self.assertFalse(net.connected_station_route([a,b,c,d],['A线'],['C线']))
        e = (115.01,35.02)
        net.tags[b,e] = {end}
        self.assertFalse(net.connected_station_route([a,b,e],['A线'],['C线']))

    def test_documented_detour_is_kept(self):
        # A scheduled in-and-out branch with matching mileage stays intact.
        path = [(115,39),(115.04,39),(115.04,39.1),(115.04,39),(115.10,39)]
        self.assertIsNone(simplify_leg(path,1800,220,[cumulative(path)[-1]]))

    def test_shared_shape_preserves_scheduled_turnback(self):
        a, fork, turnback, b = [(115,35),(115.04,35),(115.04,35.1),(115.12,35)]
        coords = [a,fork,turnback,fork,b]
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript("""
                CREATE TABLE shapes(id TEXT PRIMARY KEY,path BLOB);
                CREATE TABLE trips(id TEXT PRIMARY KEY,number TEXT,shape TEXT);
                CREATE TABLE times(trip TEXT,seq INTEGER,station TEXT,arrival TEXT,departure TEXT);
                CREATE TABLE stops(id TEXT PRIMARY KEY,lon REAL,lat REAL);
                CREATE TABLE line_stations(line TEXT,code TEXT,mileage TEXT);
                INSERT INTO trips VALUES ('direct','G1','shared'),('stopping','G2','shared');
                INSERT INTO line_stations VALUES ('main','A','0 km'),('main','B','11 km');
            """)
            db.execute('INSERT INTO shapes VALUES (?,?)',('shared',gzip.compress(json.dumps(coords).encode())))
            db.executemany('INSERT INTO stops VALUES (?,?,?)',[('A',*a),('X',*turnback),('B',*b)])
            for trip,visits in [('direct',[('A','08:00:00'),('B','08:08:00')]),
                                ('stopping',[('A','08:00:00'),('X','08:20:00'),('B','08:40:00')])]:
                db.executemany('INSERT INTO times VALUES (?,?,?,?,?)',
                               [(trip,i,code,t,t) for i,(code,t) in enumerate(visits)])
            self.assertEqual(repair_shapes(db),1)
            paths = {trip:json.loads(gzip.decompress(blob)) for trip,blob in db.execute(
                'SELECT trips.id,path FROM trips JOIN shapes ON shape=shapes.id')}
            self.assertEqual(paths['stopping'],list(map(list,coords)))
            self.assertEqual(paths['direct'],list(map(list,[a,fork,b])))

    def test_hairpin_detector_catches_all_three_patterns_and_preserves_smooth_curves(self):
        import math
        lat = 38.05
        m_lon = 111320.0 * math.cos(math.radians(lat))
        m_lat = 111320.0

        # 1) Asymmetric parallel mid-leg hairpin spike (like V866: 6.8 km south into
        #    Shijiazhuang station, 6.2 km north back out on 200 m parallel track).
        mid_spike = (
            [(114.46 + (i * 500.0) / m_lon, lat) for i in range(7)]  # 3 km east
            + [(114.46 + 3000.0 / m_lon, lat - (i * 500.0) / m_lat) for i in range(1, 14)]  # 6.5 km south
            + [(114.46 + 3200.0 / m_lon, lat - 6500.0 / m_lat + (i * 500.0) / m_lat) for i in range(14)]  # 6.5 km north (200 m east)
            + [(114.46 + (3200.0 + i * 500.0) / m_lon, lat) for i in range(1, 15)]  # 7 km east
        )
        hp = find_hairpin_excursion(mid_spike)
        self.assertIsNotNone(hp)
        self.assertEqual(hp['kind'], 'mid_spike')
        self.assertGreaterEqual(hp['arm_m'], 5500.0)
        cleaned, removed = prune_hairpin_excursions(mid_spike)
        self.assertGreaterEqual(removed, 11000.0)
        self.assertIsNone(find_hairpin_excursion(cleaned))
        self.assertLess(cumulative(cleaned)[-1], 11500.0)

        # 2) Start-station backtrack (like D7487 常平 -> 东莞东 3 km -> 常平 -> 东莞南).
        start_bt = (
            [(114.00 + (i * 500.0) / m_lon, lat) for i in range(7)]  # 3 km east
            + [(114.00 + (3000.0 - i * 500.0) / m_lon, lat + 40.0 / m_lat) for i in range(1, 7)]  # back to start
            + [(114.00, lat - (i * 500.0) / m_lat) for i in range(1, 15)]  # 7 km south to dest
        )
        hp_bt = find_hairpin_excursion(start_bt)
        self.assertIsNotNone(hp_bt)
        self.assertEqual(hp_bt['kind'], 'start_backtrack')
        cleaned_bt, removed_bt = prune_hairpin_excursions(start_bt)
        self.assertGreaterEqual(removed_bt, 5000.0)
        self.assertIsNone(find_hairpin_excursion(cleaned_bt))
        self.assertLess(cumulative(cleaned_bt)[-1], 8000.0)

        # 3) End-station overshoot (like N182 商丘南 -> 曹县 + 2 km -> U-turn -> 曹县).
        end_os = (
            [(115.50 + (i * 500.0) / m_lon, lat) for i in range(15)]  # 7 km east, dest at 5 km
            + [(115.50 + (7000.0 - i * 500.0) / m_lon, lat + 10.0 / m_lat) for i in range(1, 5)]  # 2 km west back to dest
        )
        hp_os = find_hairpin_excursion(end_os)
        self.assertIsNotNone(hp_os)
        self.assertEqual(hp_os['kind'], 'end_overshoot')
        cleaned_os, removed_os = prune_hairpin_excursions(end_os)
        self.assertGreaterEqual(removed_os, 3500.0)
        self.assertIsNone(find_hairpin_excursion(cleaned_os))
        self.assertLess(cumulative(cleaned_os)[-1], 5600.0)

        # 4) Smooth mountain horseshoe curve (展线, R = 300 m, smooth 50 m chords): MUST NOT trigger!
        r = 300.0
        spiral = [(103.00 + (i * 100.0) / m_lon, lat) for i in range(21)]  # 2 km east
        cx = 103.00 + 2000.0 / m_lon
        cy = lat + r / m_lat
        for step in range(1, 20):
            theta = -math.pi / 2.0 + math.pi * (step / 20.0)
            spiral.append((cx + (r * math.cos(theta)) / m_lon, cy + (r * math.sin(theta)) / m_lat))
        spiral += [(103.00 + (2000.0 - i * 100.0) / m_lon, lat + (2.0 * r) / m_lat) for i in range(21)]
        self.assertIsNone(find_hairpin_excursion(spiral))
