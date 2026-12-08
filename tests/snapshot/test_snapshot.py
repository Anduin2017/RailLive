"""Cross-check the shipped report, live endpoints and dated train identities."""
from bisect import bisect_right
import csv
from datetime import date
import json
from pathlib import Path
from contextlib import closing
import sqlite3
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[2] / 'build/app'))
from audit_live import DAY, OUT, DAY_FIELDS, FIELDS
from line_live import CORRIDORS, traffic_window
from server import DB, Handler, STATION_SCALES
from snapshot_case import case_day
from train_relations import timetable, ordered_schedule
from region_live import INDEX
from line_live import indexed_profile


def profile_distance(curve, second):
    times = [t for t, _ in curve]
    idx = bisect_right(times, second) - 1
    t0, d0 = curve[idx]
    if second == t0:
        return d0
    t1, d1 = curve[idx + 1]
    return d0 + (d1 - d0) * (second - t0) / (t1 - t0)


class SnapshotRegression(unittest.TestCase):
    def test_wuhan_loop_preserves_the_ticketing_endpoint(self):
        with closing(sqlite3.connect(DB)) as db:
            db.row_factory = sqlite3.Row
            calls = db.execute("""
                SELECT station, COALESCE(g.source_code, station), arrival
                FROM trips t JOIN dates d ON d.service=t.service
                JOIN times v ON v.trip=t.id LEFT JOIN grouped_visits g USING(trip, seq)
                WHERE t.number='Y720' AND d.date='20261125' AND d.kind=1 ORDER BY seq
            """).fetchall()
            self.assertEqual([row[0] for row in calls], ['LFN', 'WCN', 'HKN', 'LFN'])
            self.assertEqual(tuple(calls[-1]), ('LFN', 'NDI', '17:23:00'))

    def test_map_station_with_reused_telegraph(self):
        with closing(sqlite3.connect(DB)) as db:
            db.row_factory = sqlite3.Row
            def station(key):
                return Handler.query(db, '/api/station/'+key, {})
            suzhou = station('07716fd88114427883640c2d226dbc8d')
            self.assertEqual(suzhou, station('OHH'))
            self.assertTrue(suzhou['hasTimetable'] and suzhou['sourceCard'])
            self.assertIn('G1211', {call['number'] for call in suzhou['trains']})
            other = station('c780a88613ad4164a6fa90f876067bb6')
            self.assertEqual(other['name'], '双潮')
            self.assertNotEqual(other['id'], 'OHH')
            self.assertFalse(other['hasTimetable'])

    def test_multi_number_trains_search_station_and_trip(self):
        with closing(sqlite3.connect(DB)) as db:
            db.row_factory = sqlite3.Row
            # 1. Dual-number G2412/G2409: secondary search, station-effective numbers, per-stop switch
            found = Handler.query(db, '/api/search', {'q': ['G2409']})['trains']
            self.assertEqual([t['id'] for t in found], ['39000G241204'])
            self.assertEqual(found[0]['numbers'], ['G2412', 'G2409'])
            slash = Handler.query(db, '/api/search', {'q': ['G2412/G2409']})['trains']
            self.assertEqual([t['id'] for t in slash], ['39000G241204'])

            trip = Handler.query(db, '/api/trip/39000G241204', {})
            self.assertEqual(trip['numbers'], ['G2412', 'G2409'])
            by_name = {s['name']: s['trainNumber'] for s in trip['stops']}
            self.assertEqual(by_name['汉口'], 'G2412')
            self.assertEqual(by_name['南京南'], 'G2409')
            self.assertEqual(by_name['苏州'], 'G2409')

            suzhou = Handler.query(db, '/api/station/SZH', {})
            hankou = Handler.query(db, '/api/station/HKN', {})
            self.assertEqual(next(t['number'] for t in suzhou['trains'] if t['id'] == '39000G241204'), 'G2409')
            self.assertEqual(next(t['number'] for t in hankou['trains'] if t['id'] == '39000G241204'), 'G2412')

            cat = Handler.query(db, '/api/catalog/trains', {'q': ['G2409']})['rows']
            self.assertTrue(any(r['id'] == '39000G241204' and r['name'] == 'G2412/G2409' for r in cat))

            # 2. Triple-number C6084/C6081/C6086
            for code in ('C6084', 'C6081', 'C6086'):
                hits = Handler.query(db, '/api/search', {'q': [code]})['trains']
                self.assertTrue(any(t['id'] == '77000C608400' and t['numbers'] == ['C6084', 'C6081', 'C6086'] for t in hits))
            c6084 = Handler.query(db, '/api/trip/77000C608400', {})
            self.assertEqual((c6084['stops'][0]['name'], c6084['stops'][0]['trainNumber']), ('泸州', 'C6084'))
            self.assertEqual(next(s['trainNumber'] for s in c6084['stops'] if s['name'] == '成都南'), 'C6081')
            self.assertEqual(next(s['trainNumber'] for s in c6084['stops'] if s['name'] == '宜宾东'), 'C6086')
            self.assertEqual((c6084['stops'][-1]['name'], c6084['stops'][-1]['trainNumber']), ('泸州', 'C6086'))

            # 3. Non-monotonic Z55 -> Z58 -> Z55 plus Z58 collision with 7600000Z5801
            z58_hits = Handler.query(db, '/api/search', {'q': ['Z58']})['trains']
            self.assertTrue({'7600000Z5801', '2400000Z550Y'} <= {t['id'] for t in z58_hits})
            z55 = Handler.query(db, '/api/trip/2400000Z550Y', {})
            self.assertEqual(z55['numbers'], ['Z55', 'Z58'])
            z_by_name = {s['name']: s['trainNumber'] for s in z55['stops']}
            self.assertEqual((z_by_name['北京西'], z_by_name['广州白云'], z_by_name['茂名']), ('Z55', 'Z58', 'Z55'))
            baiyun_id = next(s['id'] for s in z55['stops'] if s['name'] == '广州白云')
            maoming_id = next(s['id'] for s in z55['stops'] if s['name'] == '茂名')
            baiyun = Handler.query(db, '/api/station/' + baiyun_id, {})
            maoming = Handler.query(db, '/api/station/' + maoming_id, {})
            self.assertEqual(next(t['number'] for t in baiyun['trains'] if t['id'] == '2400000Z550Y'), 'Z58')
            self.assertEqual(next(t['number'] for t in maoming['trains'] if t['id'] == '2400000Z550Y'), 'Z55')

    def test_long_distance_identity(self):
        day=date.fromisoformat(case_day()).toordinal()
        runs,calendar,names=timetable()
        intervals=[]
        for trip,(number,service,_,stops) in runs.items():
            if number!='Z164': continue
            for start_day in calendar[service]:
                shift=(start_day-day)*DAY
                a,b=shift+stops[0][2],shift+stops[-1][1]
                if a<DAY and b>0:
                    intervals.append((a,b,(trip,start_day),stops,shift))
        self.assertEqual({r[2][1] for r in intervals},{day,day-1,day-2})
        times={0,*[a for a,*_ in intervals if 0<=a<DAY]}
        self.assertEqual(max(sum(a<=t<b for a,b,*_ in intervals) for t in times),2)
        now=19*3600+22*60
        self.assertEqual({names[s] for a,b,_,stops,shift in intervals if a<=now<b
                          for s,arr,dep in stops if arr+shift<=now<dep+shift},{'西宁','苏州'})
        with closing(sqlite3.connect(DB)) as db:
            db.row_factory=sqlite3.Row
            for _,_,(trip,start),_,_ in intervals:
                data=Handler.query(db,'/api/trip/'+trip,{})
                self.assertIn(date.fromordinal(start).strftime('%Y%m%d'),data['dates'])

    def test_g1211_motion_and_stops(self):
        runs,_,names=timetable()
        trip,(_,_,_,calls)=next((i,v) for i,v in runs.items() if v[0]=='G1211')
        curve,_,anchors=indexed_profile(trip)
        for i,((s,arr,dep),(dest,end,_)) in enumerate(zip(calls,calls[1:])):
            knots=[(t,x) for t,x in curve if dep<=t<=end]
            self.assertEqual(knots[0],(dep,anchors[i]))
            self.assertEqual(knots[-1],(end,anchors[i+1]))
            self.assertTrue(all(x==anchors[i] for t,x in curve if arr<=t<=dep))
            speeds=[3.6*(y-x)/(u-t) for (t,x),(u,y) in zip(knots,knots[1:]) if t<u]
            self.assertGreaterEqual(min(speeds),0)
            self.assertLessEqual(max(speeds),352)
            if (names[s],names[dest])==('石家庄','衡水北'):
                self.assertLess(max(speeds),252)
            if (names[s],names[dest])==('济南西','南京南'):
                self.assertGreater(max(speeds),250)

    def test_station_scales_and_staged_approach(self):
        # Mega-hubs > major regional stops > intermediate HSR stops > 2-platform small stops.
        self.assertGreater(STATION_SCALES['AOH'], 0.90)  # 上海虹桥
        self.assertGreater(STATION_SCALES['IZQ'], 0.90)  # 广州南
        self.assertGreater(STATION_SCALES['SZH'], STATION_SCALES['KNH'])  # 苏州 > 昆山南
        self.assertGreater(STATION_SCALES['KNH'], STATION_SCALES['OHH'])  # 昆山南 > 苏州北
        self.assertGreater(STATION_SCALES['OHH'], STATION_SCALES['EXH'])  # 苏州北 > 丹阳北
        self.assertLess(STATION_SCALES['AIH'], 0.25)     # 阳澄湖

        with closing(sqlite3.connect(DB)) as db:
            db.row_factory = sqlite3.Row
            trip_data = Handler.query(db, '/api/trip/26000G121100', {})
            scales_by_name = {s['name']: s['scale'] for s in trip_data['stops']}
            self.assertEqual(scales_by_name['上海虹桥'], STATION_SCALES['AOH'])
            self.assertEqual(scales_by_name['苏州北'], STATION_SCALES['OHH'])

        # On G1211, approaching mega-hub terminal 上海虹桥 spends the last 3 minutes inside
        # ~3.1 km throat crawl, whereas approaching intermediate 苏州北 is still >5.5 km out.
        runs, _, names = timetable()
        trip, (_, _, _, calls) = next((i, v) for i, v in runs.items() if v[0] == 'G1211')
        curve, _, anchors = indexed_profile(trip)
        by_dest = {names[calls[i][0]]: (calls[i][1], anchors[i]) for i in range(1, len(calls))}
        suzhou_arr, suzhou_at = by_dest['苏州北']
        hongqiao_arr, hongqiao_at = by_dest['上海虹桥']
        rem_suzhou_3m = suzhou_at - profile_distance(curve, suzhou_arr - 180)
        rem_hongqiao_3m = hongqiao_at - profile_distance(curve, hongqiao_arr - 180)
        rem_hongqiao_2m = hongqiao_at - profile_distance(curve, hongqiao_arr - 120)
        self.assertGreater(rem_suzhou_3m, 5500)
        self.assertLess(rem_hongqiao_3m, 3300)
        self.assertGreater(rem_hongqiao_3m, 2500)
        self.assertLess(rem_hongqiao_2m, 2100)

    def test_corridor_entry_points(self):
        with closing(sqlite3.connect(DB)) as db:
            db.row_factory=sqlite3.Row
            for key,(name,*_) in CORRIDORS.items():
                info=Handler.query(db,'/api/line/'+name,{})
                self.assertEqual(info['live']['key'],key)
                runs=traffic_window(case_day(),'43200',key)['runs']
                self.assertEqual({s[2] for r in runs for s in r['spans']},{0,1})
                self.assertEqual(len({(r['id'],r['day']) for r in runs}),len(runs))

    def test_quarantined_profiles(self):
        runs=timetable()[0]
        invalid={trip for trip in runs if not ordered_schedule(trip)}
        for trip in invalid:
            self.assertEqual(indexed_profile(trip)[0],[])
        with closing(sqlite3.connect(INDEX)) as db:
            indexed={r[0] for r in db.execute('SELECT DISTINCT trip FROM windows')}
        self.assertFalse(invalid & indexed)

    def test_report(self):
        summary=json.loads((OUT/'summary.json').read_text())
        with (OUT/'trips.csv').open(encoding='utf-8-sig') as file:
            rows=list(csv.DictReader(file))
        self.assertEqual({r['trip_id'] for r in rows},set(timetable()[0]))
        self.assertEqual(len(rows),sum(summary['trips'][k] for k in FIELDS))
        self.assertTrue(all(r['位置覆盖']=='仅到发' for r in rows if r['时刻矛盾']))
        with (OUT/'orders.csv').open(encoding='utf-8-sig') as file:
            pairs={(r['先发车次'],r['后发车次'],r['上游'],r['下游']):r['候选站'] for r in csv.DictReader(file)}
        for fast in ('G7','G1211'):
            self.assertEqual(pairs['G817',fast,'济南西','南京南'],'蚌埠南')
        self.assertEqual(pairs['G6605','G1284','新乡东','郑州东'],'')
        with (OUT/'days.csv').open(encoding='utf-8-sig') as file:
            days=list(csv.DictReader(file))
        for kind in DAY_FIELDS[-2:]:
            self.assertEqual(sum(int(row[kind]) for row in days),summary['orders'][kind+'实例'])


if __name__=='__main__': unittest.main()
