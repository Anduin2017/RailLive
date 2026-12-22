"""Offline display paths for timetable legs that lack a usable motion profile."""
from bisect import bisect_left, bisect_right
from collections import defaultdict
from contextlib import closing
from functools import lru_cache
from itertools import chain
import gzip
import heapq
import json
import math
import re

from index_rail_map import ROOT, coordinate, from_map_coordinates, _named_features
import sqlite3
import zlib

from shape_excursions import (
    cumulative,
    early_station_pass,
    find_hairpin_excursion,
    project_segment,
    prune_hairpin_excursions,
    simplify_leg,
)
from train_relations import TIMETABLE, TRACKS, metres, point, seconds, shape_path, unpack

STATION_ACCESS_METRES = 1800

# Confirmed parallel passenger corridors. The same station codes serve both
# routes, so calling at both stations cannot identify a donor's alignment.
CONVENTIONAL_LINES = {
    frozenset(('JBH', 'YWH')): '沪昆线',
    frozenset(('QEH', 'JUH')): '沪昆线',
    frozenset(('WHH', 'ECH')): '皖赣线',
}

# Verified GTFS line-name to basemap tile-name mappings where GTFS and vector
# tiles label the same physical high-speed corridor differently.
TILE_LINE_ALIASES = {
    '沪宁高速线': ('沪宁城际线',),
    '京张高速线': ('京包客专线',),
    '宁安城际线': ('宁安客专线',),
    '连镇客专线': ('连镇线',),
    '武石城际线': ('武九客专线',),
    '包西高速线': ('包西高速线', '西延高速线'),
    '成渝高速渝贵联络线': ('成渝高速渝贵下行联络线',),
}


def matches_tile_line(tile_name, gtfs_line):
    if not tile_name or not gtfs_line:
        return False
    base = tile_name.split(' ', 1)[0]
    if base == gtfs_line:
        return True
    if base.endswith('线') and gtfs_line.startswith(base):
        return True
    return base in TILE_LINE_ALIASES.get(gtfs_line, ())


DEC28_TRANSITION = '20261228'


def conventional_prefixes(first_service_day):
    # Trip geometry is shared by its dated departures. The publication date
    # of the feed does not identify which numbering scheme a trip uses.
    if first_service_day < '20261125':
        return frozenset('KTZ0123456789')
    return frozenset('ZNV')


def emu_prefixes(first_service_day=''):
    # From 2026-12-28 (Q1 2027 timetable), China Railway repurposes T (高T, 300 km/h)
    # and K (高K, 200-250 km/h) for high-speed EMU services alongside G/D/C.
    if first_service_day >= DEC28_TRANSITION:
        return frozenset('GTKDC')
    return frozenset('GDC')


def fast_prefixes(first_service_day=''):
    return emu_prefixes(first_service_day) | frozenset('S')


def trip_first_days(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='dates'").fetchone():
        return {}
    return dict(db.execute("""
        SELECT trips.id, first_day FROM trips JOIN (
            SELECT service, min(date) AS first_day FROM dates WHERE kind=1 GROUP BY service
        ) AS calendars ON trips.service=calendars.service
    """))


def conventional_trips(db):
    rows = db.execute("""
        SELECT trips.id, trips.number, first_day FROM trips JOIN (
            SELECT service, min(date) AS first_day FROM dates WHERE kind=1 GROUP BY service
        ) AS calendars ON trips.service=calendars.service
    """)
    return {trip for trip, number, first_day in rows if number[:1] in conventional_prefixes(first_day)}


def high_speed_trips(db):
    """Identify 200+ km/h EMU trips while excluding 160 km/h CR200J conventional D/C."""
    stops = {
        code: (lon, lat)
        for code, lon, lat in db.execute(
            'SELECT id, lon, lat FROM stops WHERE lon IS NOT NULL AND lat IS NOT NULL'
        )
    }
    first_days = trip_first_days(db)
    calls = defaultdict(list)
    for trip, station, arrival, departure in db.execute(
        'SELECT trip, station, arrival, departure FROM times ORDER BY trip, seq'
    ):
        calls[trip].append((station, seconds(arrival), seconds(departure)))
    result = set()
    for trip, number in db.execute('SELECT id, number FROM trips'):
        prefix = number[:1]
        if prefix == 'G' or (first_days.get(trip, '') >= DEC28_TRANSITION and prefix in ('T', 'K')):
            result.add(trip)
            continue
        if prefix not in ('D', 'C'):
            continue
        # D1-D299 and 160 km/h CR200J C-series stay below ~140 km/h straight-line
        # across every scheduled leg; 200+ km/h D300+ and HSR C-series exceed it.
        max_straight = 0.0
        trip_calls = calls[trip]
        for (a, _, dep), (b, arr, _) in zip(trip_calls, trip_calls[1:]):
            if a in stops and b in stops and arr > dep:
                speed = metres(stops[a], stops[b]) * 3.6 / (arr - dep)
                if speed > max_straight:
                    max_straight = speed
        if max_straight >= 145:
            result.add(trip)
        elif prefix == 'D':
            match = re.fullmatch(r'D(\d+)', number)
            if match and int(match.group(1)) >= 300:
                result.add(trip)
    return result


def inherited_shapes(db):
    # Snapshots built before the timetable transition have only original shapes.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='inherited_shapes'").fetchone():
        return set()
    return {trip for (trip,) in db.execute("SELECT trip FROM inherited_shapes")}


def geographic(position):
    return list(from_map_coordinates(*position))


def same_corridor(first, second):
    a, b = cumulative(first), cumulative(second)
    length = min(a[-1], b[-1])
    if abs(a[-1]-b[-1]) > max(1500, .05*length):
        return False
    steps = max(2, math.ceil(length/2000))
    return all(metres(point((a, first), a[-1]*i/steps),
                      point((b, second), b[-1]*i/steps)) <= 1500
               for i in range(steps+1))


class TrackNetwork:
    def __init__(self, paths):
        self.edges=defaultdict(dict)
        self.grid=defaultdict(list)
        for path in paths:
            for a,b in zip(path,path[1:]):
                if a!=b and b not in self.edges[a]:
                    self.edges[a][b]=self.edges[b][a]=metres(a,b)
        for p in self.edges:
            self.grid[self.cell(p)].append(p)

    @staticmethod
    def cell(p):
        return math.floor(p[0]*40), math.floor(p[1]*40)

    @lru_cache(maxsize=None)
    def nearest(self,p):
        x,y=self.cell(p)
        options=(q for i in range(x-1,x+2) for j in range(y-1,y+2) for q in self.grid[i,j])
        q=min(options,key=lambda q:metres(p,q),default=None)
        return q if q and metres(p,q)<STATION_ACCESS_METRES else None

    @lru_cache(maxsize=12000)
    def route(self,start,end):
        a,b=self.nearest(start),self.nearest(end)
        if a and b and a!=b:
            queue=[(metres(a,b),0,a)]
            cost={a:0}
            parent={}
            limit=metres(start,end)*2.4+8000
            while queue:
                score,d,u=heapq.heappop(queue)
                if score>limit: break
                if d!=cost[u]: continue
                if u==b:
                    path=[b]
                    while path[-1]!=a: path.append(parent[path[-1]])
                    return '路网推测',[start,*reversed(path),end]
                for v,w in self.edges[u].items():
                    nd=d+w
                    if nd<cost.get(v,math.inf):
                        cost[v]=nd
                        parent[v]=u
                        heapq.heappush(queue,(nd+metres(v,b),nd,v))
        return '站间示意',[start,end]


class SegmentNetwork(TrackNetwork):
    """Index the interiors of simplified map edges as station access points."""
    def __init__(self,paths):
        super().__init__(paths)
        self.segments=defaultdict(list)
        for a,neighbors in self.edges.items():
            for b in neighbors:
                if a>=b: continue
                x,y=self.cell(a)
                u,v=self.cell(b)
                steps=max(abs(x-u),abs(y-v),1)
                cells={self.cell((a[0]+(b[0]-a[0])*i/steps,a[1]+(b[1]-a[1])*i/steps))
                       for i in range(steps+1)}
                for cell in cells:
                    self.segments[cell].append((a,b))

    @lru_cache(maxsize=8192)
    def access(self,p):
        x,y=self.cell(p)
        best=None
        for a,b in {edge for i in range(x-1,x+2) for j in range(y-1,y+2)
                    for edge in self.segments.get((i,j),())}:
            _,q=project_segment(p,a,b)
            candidate=(metres(p,q),a,b,q)
            if candidate[0]<=750 and (best is None or candidate<best):
                best=candidate
        return best

    @lru_cache(maxsize=8192)
    def projected_route(self,start,end):
        first,last=self.access(start),self.access(end)
        if not first or not last: return None
        _,a,b,p=first
        _,c,d,q=last
        if (a,b)==(c,d): return [start,p,q,end]
        # Virtual endpoints connect only to the two ends of their own edge.
        # Keep the underlying track topology intact at crossings.
        best=None
        for u in (a,b):
            for v in (c,d):
                if u==v: middle=[u]
                else:
                    kind,middle=self.route(u,v)
                    if kind=='站间示意': continue
                path=[start,p,*middle,q,end]
                length=sum(metres(x,y) for x,y in zip(path,path[1:]))
                if length<=metres(start,end)*2.4+8000 and (best is None or length<best[0]):
                    best=length,path
        return best[1] if best else None


def original_shapes(include=None, exclude=None):
    with closing(sqlite3.connect(TIMETABLE)) as db:
        if include is None and exclude is None:
            for blob, in db.execute('SELECT path FROM shapes'):
                yield [tuple(p) for p in json.loads(gzip.decompress(blob))]
            return
        allowed = set()
        blocked = set()
        for trip, shape in db.execute("SELECT id, shape FROM trips WHERE shape != ''"):
            if exclude and trip in exclude:
                blocked.add(shape)
            if include is None or trip in include:
                allowed.add(shape)
        for shape in sorted(allowed - blocked):
            row = db.execute('SELECT path FROM shapes WHERE id=?', (shape,)).fetchone()
            if row:
                yield [tuple(p) for p in json.loads(gzip.decompress(row[0]))]


class TileRoutes:
    def __init__(self, locations):
        self.locations=locations
        self.lines=defaultdict(list)
        self.visits=defaultdict(dict)
        self.paths=defaultdict(list)
        self.line_tier={}
        conventional=defaultdict(list)
        hsr_sections=[]
        fast_sections=[]
        unnamed=[]
        unnamed_conventional=[]
        @lru_cache(maxsize=65536)
        def vertex(p):
            return tuple(geographic(coordinate(*p)))
        for tile in sorted((ROOT/'map/tiles/8').glob('*/*.pbf')):
            for layer,name,paths,kind in _named_features(tile,with_type=True,include_unnamed_rail=True):
                if layer!=b'rail' or '地铁' in name or '轨道交通' in name or kind not in {'R','R2','RR','RR2','HSR','HSR2'}:
                    continue
                tier = 0 if kind.startswith('HSR') else (1 if kind.startswith('RR') else 2)
                for points in paths:
                    section=[vertex(p) for p in points]
                    if kind.startswith('HSR'):
                        hsr_sections.append(section)
                    if kind.startswith(('HSR', 'RR')):
                        fast_sections.append(section)
                    if not name:
                        unnamed.append(section)
                        if not kind.startswith('HSR'):
                            unnamed_conventional.append(section)
                        continue
                    # Index named tunnels/bridges (e.g. '包西高速线 富县隧道') under
                    # their base line name too so single-line routing stays continuous.
                    base = name.split(' ', 1)[0]
                    keys = (name,) if base == name else (name, base)
                    for key in keys:
                        self.paths[key].append(section)
                        self.line_tier[key] = min(self.line_tier.get(key, 2), tier)
                        if not kind.startswith('HSR'):
                            conventional[key].append(section)
        with closing(sqlite3.connect(TIMETABLE)) as db:
            for name,code,mileage in db.execute('SELECT line,code,mileage FROM line_stations ORDER BY line,position'):
                match=re.fullmatch(r'([0-9,.]+)\s*km',(mileage or '').strip())
                km=float(match[1].replace(',','')) if match else None
                self.visits[code][name]=len(self.lines[name])
                self.lines[name].append((code,km))
        self.aliases=defaultdict(list)
        for gtfs_name,targets in TILE_LINE_ALIASES.items():
            for target in targets:
                if target in self.paths and target not in self.aliases[gtfs_name]:
                    self.aliases[gtfs_name].append(target)
        facts_path = ROOT/'data/line-facts.json'
        if facts_path.exists():
            facts = json.loads(facts_path.read_text(encoding='utf-8'))
            for canonical, info in facts.items():
                if canonical in self.paths:
                    for alias in info.get('aliases', ()):
                        if canonical not in self.aliases[alias]:
                            self.aliases[alias].append(canonical)
        self._line_prefixes=sorted((k for k in self.paths if k.endswith('线') and ' ' not in k),
                                   key=len, reverse=True)
        self.conventional=conventional
        self.slow_network=TrackNetwork(path for paths in conventional.values() for path in paths)
        self.combined=TrackNetwork(path for paths in self.paths.values() for path in paths)
        self.hsr_network=SegmentNetwork(hsr_sections)
        self.fast_tile_network=SegmentNetwork(fast_sections)
        self.tile_networks={
            True: SegmentNetwork(chain(unnamed_conventional, *conventional.values())),
            False: SegmentNetwork(chain(unnamed, *self.paths.values())),
        }

    @lru_cache(maxsize=512)
    def resolve_tile_names(self, gtfs_name):
        names = []
        for target in self.aliases.get(gtfs_name, ()):
            if target in self.paths and target not in names:
                names.append(target)
        if gtfs_name in self.paths and gtfs_name not in names:
            names.append(gtfs_name)
        if not names:
            for prefix in self._line_prefixes:
                if gtfs_name.startswith(prefix):
                    names.append(prefix)
                    break
        return tuple(names)

    @lru_cache(maxsize=128)
    def network(self,names,slow):
        if isinstance(names, str):
            names = (names,)
        source = self.conventional if slow else self.paths
        return SegmentNetwork(path for name in names for path in source[name])

    @lru_cache(maxsize=8192)
    def route(self,s,n,start,end,slow,*,prefer_hsr=False):
        # Prefer an identified line. Check its mileage and the order in which
        # intermediate stations lie along the candidate before accepting it.
        known=self.visits[s].keys() & self.visits[n].keys()
        accepted=[]
        resolved={name: self.resolve_tile_names(name) for name in sorted(known)}
        has_hsr_known = prefer_hsr and any(
            min((self.line_tier.get(tn, 2) for tn in tile_names), default=2) == 0
            for tile_names in resolved.values() if tile_names
        )
        for name, tile_names in resolved.items():
            if not tile_names: continue
            net=self.network(tile_names,slow)
            path=net.projected_route(start,end)
            kind='路网推测' if path else '站间示意'
            if not path:
                kind,path=net.route(start,end)
            if kind!='站间示意' and self.fits_line(name,s,n,path):
                tier = min(self.line_tier.get(tn, 2) for tn in tile_names) if prefer_hsr else 0
                accepted.append((tier, sum(metres(a,b) for a,b in zip(path,path[1:])), name, path))
        if accepted:
            best_tier, _, _, best_path = min(accepted)
            if not (has_hsr_known and best_tier == 2):
                return '底图推测', best_path
        if prefer_hsr:
            all_len = None
            if not known:
                ak, ap = self.combined.route(start, end)
                if ak != '站间示意':
                    all_len = sum(metres(a, b) for a, b in zip(ap, ap[1:]))
            for fast_net in (self.hsr_network, self.fast_tile_network):
                kind,path=fast_net.route(start,end)
                if kind!='站间示意' and (not known or any(self.fits_line(name,s,n,path) for name in known)):
                    flen = sum(metres(a, b) for a, b in zip(path, path[1:]))
                    if all_len is None or flen <= all_len * 1.15 + 3000:
                        return '底图推测',path
                path=fast_net.projected_route(start,end)
                if path and (not known or any(self.fits_line(name,s,n,path) for name in known)):
                    flen = sum(metres(a, b) for a, b in zip(path, path[1:]))
                    if all_len is None or flen <= all_len * 1.15 + 3000:
                        return '底图推测',path
            if has_hsr_known:
                # An HSR line connects these stations, but its raw tile segments had a
                # gap. Hand off to CorridorNetwork (which bridges tile gaps with HSR weight)
                # instead of letting unweighted all-track routing pick a conventional line.
                return '站间示意',[start,end]
        if not any(resolved.values()):
            kind,path=(self.slow_network if slow else self.combined).route(start,end)
            if kind!='站间示意':
                return '底图推测',path
        # The map also paints track features without a line name. Their railway
        # type is usable for routing, but a shared published axis still constrains it.
        kind,path=self.tile_networks[slow].route(start,end)
        if kind!='站间示意' and (not known or any(self.fits_line(name,s,n,path) for name in known)):
            return '底图推测',path
        path=self.tile_networks[slow].projected_route(start,end)
        if path and (not known or any(self.fits_line(name,s,n,path) for name in known)):
            return '底图推测',path
        # If tiles are incomplete, use independently located intermediate
        # stations only on an unambiguous line with a consistent mileage axis.
        if len(known)==1:
            name=next(iter(known))
            i,j=self.visits[s][name],self.visits[n][name]
            calls=self.lines[name]
            first,last=calls[i][1],calls[j][1]
            if first is not None and last is not None and first!=last:
                stops=[(start,first)]
                for idx in range(i+(1 if j>i else -1),j,1 if j>i else -1):
                    code,km=calls[idx]
                    mapped,gtfs=self.locations.get(code,(None,None))
                    if km is not None and (mapped or gtfs):
                        stops.append((tuple(geographic(mapped)) if mapped else tuple(gtfs),km))
                stops.append((end,last))
                if len(stops)>2 and all((kb-ka)*(last-first)>0 and
                        metres(a,b)<=1000*abs(kb-ka)*1.12+1200
                        for (a,ka),(b,kb) in zip(stops,stops[1:])):
                    return '站序示意',[p for p,_ in stops]
        return '站间示意',[start,end]

    @lru_cache(maxsize=8)
    def named_segments(self,line):
        return SegmentNetwork(self.conventional[line])

    @lru_cache(maxsize=256)
    def conventional_station_path(self,corridors,s,n,start,end,line):
        if line not in self.visits[s] or line not in self.visits[n]:
            return None
        _,reference=corridors.station_route(s,n,start,end,False,(line,))
        if not reference:
            return None
        kind,path=self.route(s,n,start,end,True)
        if not (kind=='底图推测' and self.fits_line(line,s,n,path) and same_corridor(path,reference)):
            # Between adjacent calls the published mileage can differ from the
            # mapped length. A nearest tile vertex may even lie beyond a station.
            # Project onto the named conventional rail itself and require the
            # independent search on all tracks to agree throughout the leg.
            if abs(self.visits[s][line]-self.visits[n][line])!=1:
                return None
            path=self.named_segments(line).projected_route(start,end)
            if not path or max(metres(start,path[1]),metres(end,path[-2]))>250:
                return None
            ds,rs=cumulative(path),cumulative(reference)
            if abs(ds[-1]-rs[-1])>100 or any(
                    metres(point((ds,path),at),point((rs,reference),at))>100
                    for at in range(0,int(min(ds[-1],rs[-1])),250)):
                return None
        origin,destination,_=corridors.station_line_evidence(path,(line,),(line,))
        if origin and destination and not corridors.follows_parallel_high_speed(path,line):
            return path
        return None

    def conventional_parallel_route(self,corridors,s,n,path,duration):
        # In the Shanghai–Nanjing corridor both published routes list many
        # of the same stations. A matching mileage cannot distinguish them.
        conventional='京沪线'
        common=self.visits[s].keys() & self.visits[n].keys()
        if (not {conventional,'沪宁高速线'} <= common
                or not corridors.follows_parallel_high_speed(path,conventional)):
            return None
        lines=(conventional,)
        source,candidate=corridors.station_route(s,n,path[0],path[-1],False,lines)
        if not candidate or not self.fits_line(conventional,s,n,candidate):
            return '径路不确定',path
        distances=cumulative(candidate)
        if (distances[-1]*3.6>200*(duration-min(60,duration/4))
                or early_station_pass(candidate,distances,path[-1]) is not None
                or not corridors.station_line_support(candidate,lines,lines)
                or corridors.follows_parallel_high_speed(candidate,conventional)):
            return '径路不确定',path
        return source,candidate

    def compare_fallback(self,corridors,donors,s,n,start,end,path,duration,group,*,prefer_hsr=False,first_day=''):
        # The shape graph can miss a direct connection even when its detour
        # fits the timetable. Compare that case with the independent track map.
        cruise_seconds=duration-min(60,duration/4)
        length=cumulative(path)[-1]
        ceiling=350 if group in emu_prefixes(first_day) else 200
        too_fast=length*3.6>ceiling*cruise_seconds
        origin_lines=self.visits[s].keys()
        destination_lines=self.visits[n].keys()
        common=tuple(sorted(origin_lines & destination_lines))
        fast=group in fast_prefixes(first_day)
        saving=max(3000,.12*length) if too_fast else max(8000,.25*length)
        reference=None
        if not too_fast:
            if length-metres(start,end)<saving:
                return None
            if any(abs(length-m)<=max(5000,.18*m) for m in self.station_distances(s,n)):
                return None
            kind,reference=self.route(s,n,start,end,not fast,prefer_hsr=prefer_hsr)
            if kind!='底图推测' or length-cumulative(reference)[-1]<saving:
                return None
            donor=donors.route(s,n,group if group.isalpha() else '#',start,end)
            if donor and same_corridor(path,donor):
                return None

        # A conventional passenger service can run along a shared passenger
        # line. Test the named alignment without the general HSR penalty.
        modes=(True,False) if common and not fast else (('hsr',) if prefer_hsr else (fast,))
        for mode in modes:
            source,alternative=corridors.station_route(s,n,start,end,mode,common)
            if not alternative: continue
            ds=cumulative(alternative)
            if (length-ds[-1]<saving or ds[-1]*3.6>ceiling*cruise_seconds
                    or early_station_pass(alternative,ds,end) is not None):
                continue
            if reference and not same_corridor(reference,alternative):
                continue
            if common:
                direct=any(corridors.station_line_support(alternative,(line,),(line,))
                           and self.fits_line(line,s,n,alternative,check_mileage=False)
                           for line in common)
                if not direct and not any(self.fits_line(line,s,n,alternative) for line in common):
                    continue
            elif not corridors.station_line_support(alternative,origin_lines,destination_lines):
                if not reference:
                    continue
                origin,destination,_=corridors.station_line_evidence(alternative,origin_lines,destination_lines)
                rs=cumulative(reference)
                if (not (origin and destination)
                        or rs[-1]*3.6>ceiling*cruise_seconds
                        or early_station_pass(reference,rs,end) is not None
                        or not corridors.connected_station_route(reference,origin_lines,destination_lines)):
                    continue
                # The two routes agree. Publish the one with explicit mapped
                # connections, without using the inferred joins of the other.
                return source,reference
            return source,alternative
        if reference:
            return '径路不确定',path
        return None

    def station_distances(self,s,n):
        distances=[]
        for line in self.visits[s].keys() & self.visits[n].keys():
            a,b=(self.lines[line][self.visits[code][line]][1] for code in (s,n))
            if None not in (a,b) and a!=b: distances.append(abs(b-a)*1000)
        return distances

    def fits_line(self,name,s,n,path,*,check_mileage=True):
        i,j=self.visits[s][name],self.visits[n][name]
        calls=self.lines[name]
        length=sum(metres(a,b) for a,b in zip(path,path[1:]))
        a,b=calls[i][1],calls[j][1]
        if check_mileage and a is not None and b is not None and abs(length-1000*abs(a-b))>max(3500,.12*length):
            return False
        cursor=checked=missed=0
        for idx in range(i+(1 if j>i else -1),j,1 if j>i else -1):
            mapped,gtfs=self.locations.get(calls[idx][0],(None,None))
            pos=geographic(mapped) if mapped else gtfs
            if not pos: continue
            checked+=1
            distance,nearest=min((metres(pos,q),k+frac)
                                 for k,(a,b) in enumerate(zip(path,path[1:]))
                                 for frac,q in (project_segment(pos,a,b),))
            if distance>2500:
                missed+=1
                continue
            if nearest<cursor: break
            cursor=nearest
        else:
            # A named line may include an older station on a local branch.
            # Allow one missed checkpoint only with three corroborating stops.
            if not check_mileage and checked==0: return False
            return missed==0 or (missed==1 and checked-missed>=3)
        return False


class TimetableCorridors:
    """Check major fallback detours against independent station or service sequences."""
    def __init__(self, runs, ordinary, calendar, tiles, corridors):
        self.tiles=tiles
        self.corridors=corridors
        self.calendar=calendar
        self.calls={}
        self.at=defaultdict(set)
        for trip in ordinary:
            _,service,_,calls=runs[trip]
            stations=tuple(c[0] for c in calls)
            self.calls[trip]=(service,stations)
            for station in stations:
                self.at[station].add(trip)

    @lru_cache(maxsize=8192)
    def witnesses(self,s,n,service):
        sequences=set()
        for trip in self.at[s] & self.at[n]:
            peer,stops=self.calls[trip]
            if self.calendar[peer].isdisjoint(self.calendar[service]): continue
            if stops.count(s)!=1 or stops.count(n)!=1: continue
            a,b=stops.index(s),stops.index(n)
            middle=stops[min(a,b)+1:max(a,b)]
            if middle: sequences.add(middle if a<b else middle[::-1])
        return sequences

    def station_evidence(self,sequences,path):
        axis=cumulative(path)
        @lru_cache(maxsize=None)
        def passage(code):
            mapped,gtfs=self.tiles.locations.get(code,(None,None))
            if not (mapped or gtfs): return None
            pos=geographic(mapped) if mapped else gtfs
            near=[]
            for i,(a,b) in enumerate(zip(path,path[1:])):
                if pos[1]<min(a[1],b[1])-.05 or pos[1]>max(a[1],b[1])+.05: continue
                fraction,q=project_segment(pos,a,b)
                gap=metres(pos,q)
                if gap<=5000:
                    near.append((gap,axis[i]+fraction*(axis[i+1]-axis[i])))
            return min(near,default=None)
        supported=False
        conflict=False
        for stops in sequences:
            hits=[passage(code) for code in stops]
            # Allow a nearby hub station on a different approach, but do not
            # discard an inconvenient stop on a genuinely different corridor.
            if any(hit is None for hit in hits) or any(
                    left[1]>=right[1] for left,right in zip(hits,hits[1:])):
                conflict=True
                continue
            close=[at for gap,at in hits if gap<=750]
            if (len(close)>=2 and len(stops)-len(close)<=1
                    and close[-1]-close[0]>=axis[-1]*.20):
                supported=True
        return supported,conflict

    @lru_cache(maxsize=4096)
    def candidate(self,s,n,start,end):
        common=tuple(sorted(self.tiles.visits[s].keys() & self.tiles.visits[n].keys()))
        _,path=self.corridors.station_route(s,n,start,end,False,common)
        if not path or self.corridors.conventional_coverage(path)<.85: return None
        ds=cumulative(path)
        if early_station_pass(path,ds,end) is not None: return None
        line_match=False
        for line in common:
            calls=self.tiles.lines[line]
            a,b=(calls[self.tiles.visits[code][line]][1] for code in (s,n))
            if (a is not None and b is not None and a!=b
                    and abs(ds[-1]-1000*abs(a-b))<=max(3500,.12*ds[-1])
                    and self.tiles.fits_line(line,s,n,path,check_mileage=False)):
                line_match=True
                break
        from corridor_paths import turn_exceeds
        axis=ds,path
        uncertain=any(turn_exceeds(point(axis,m-350),point(axis,m),point(axis,m+350),-.5)
                      for m in range(350,int(ds[-1])-350,100))
        return path,ds[-1],line_match,uncertain

    def review(self,s,n,path,duration,service,donors,group):
        length=cumulative(path)[-1]
        if length<40000 or length<1.65*metres(path[0],path[-1]): return None
        evidence=self.candidate(s,n,path[0],path[-1])
        if not evidence: return None
        candidate,alternative_length,line_match,uncertain=evidence
        if length-alternative_length<max(20000,.30*length) or alternative_length*3.6>160*(duration-min(60,duration/4)): return None
        sequences=self.witnesses(s,n,service)
        supports_candidate,conflict=self.station_evidence(sequences,candidate)
        if conflict or not (line_match or supports_candidate): return None
        supports_original,_=self.station_evidence(sequences,path)
        if supports_original: return None
        donor=donors.route(s,n,group,path[0],path[-1])
        if donor and not same_corridor(candidate,donor): return None
        return ('径路不确定' if uncertain else '底图接轨推测'),candidate


class DonorRoutes:
    """Use original timetable shapes serving both stations, including return services."""
    def __init__(self,runs,inherited):
        self.visits=defaultdict(set)
        with closing(sqlite3.connect(TRACKS)) as db:
            for trip,blob in db.execute('SELECT trip,anchors FROM profiles'):
                number,_,shape,calls=runs[trip]
                if not shape or shape.startswith('inferred:') or trip in inherited: continue
                visits=list(zip(calls,unpack(blob)))
                for i,((a,_,_),first) in enumerate(visits):
                    if first is None: continue
                    for (b,_,_),last in visits[i+1:]:
                        if a==b or last is None or last<=first: continue
                        group=number[0] if number[0].isalpha() else '#'
                        self.visits[a,b,group].add((shape,first,last))
                        self.visits[b,a,group].add((shape,last,first))

    @lru_cache(maxsize=4096)
    def route(self,s,n,number_group,start,end):
        routes=sorted(self.visits.get((s,n,number_group),()))
        if not routes: return None
        shape,a,b=routes[0]
        axis=shape_path(shape)
        length=abs(b-a)
        if metres(point(axis,a),start)>750 or metres(point(axis,b),end)>750:
            return None
        steps=max(2,math.ceil(length/1500))
        for alternative,c,d in routes[1:]:
            if abs(abs(d-c)-length)>max(300,.015*length): return None
            other=shape_path(alternative)
            if any(metres(point(axis,a+(b-a)*i/steps),point(other,c+(d-c)*i/steps))>650
                   for i in range(steps+1)): return None
        lo,hi=sorted((a,b))
        interior=axis[1][bisect_right(axis[0],lo):bisect_left(axis[0],hi)]
        if len(interior)<2: return None
        return [start,point(axis,a),*(interior if a<b else reversed(interior)),point(axis,b),end]


def save_fallbacks(out,runs,locations,calendar):
    from line_live import WINDOW,indexed_profile
    from train_relations import DAY,shape_path,inferred_route
    from corridor_paths import CorridorNetwork
    corridors=CorridorNetwork()
    tiles=TileRoutes(locations)
    out.executescript("""
      CREATE TABLE display_legs(trip TEXT, seq INTEGER, start INTEGER, end INTEGER, kind TEXT, path BLOB,
        PRIMARY KEY(trip,seq));
      CREATE TABLE display_windows(bucket INTEGER, offset INTEGER,trip TEXT,seq INTEGER,
        west REAL,south REAL,east REAL,north REAL);
    """)
    with closing(sqlite3.connect(TIMETABLE)) as db:
        ordinary=conventional_trips(db)
        high_speed=high_speed_trips(db)
        first_days=trip_first_days(db)
        donors=DonorRoutes(runs,inherited_shapes(db))
    fast_network=TrackNetwork(original_shapes(include=high_speed, exclude=ordinary))
    slow_network=TrackNetwork(original_shapes(exclude=high_speed))
    network=TrackNetwork(original_shapes())
    witnesses=TimetableCorridors(runs,ordinary,calendar,tiles,corridors)
    for trip,(number,service,shape,calls) in runs.items():
        curve,times,anchors=indexed_profile(trip) if shape else ([],[],[])
        legs=inferred_route(trip)[1] if shape.startswith('inferred:') else None
        is_hsr=trip in high_speed
        is_ordinary=trip in ordinary
        first_day=first_days.get(trip,'')
        emu=emu_prefixes(first_day)
        fast_set=fast_prefixes(first_day)
        for seq,((s,_,dep),(n,arr,next_dep)) in enumerate(zip(calls,calls[1:])):
            if seq+2<len(calls): arr=min(arr,next_dep)
            i,j=bisect_right(times,dep),bisect_left(times,arr)
            if (anchors and anchors[seq] is not None and anchors[seq+1] is not None
                    and anchors[seq+1]>anchors[seq] and i<j and all(x is not None for _,x in curve[i:j])):
                continue
            if arr<=dep:
                raise ValueError(f'{trip}: nonpositive running time {s} to {n}')
            def endpoint(code):
                mapped,gtfs=locations[code]
                if not (mapped or gtfs):
                    raise ValueError(f'{trip}: missing station position {code}')
                return tuple(geographic(mapped) if mapped else gtfs)
            start,end=endpoint(s),endpoint(n)
            if (legs is None or legs[seq]) and anchors and None not in anchors[seq:seq+2] and anchors[seq+1]>anchors[seq]:
                axis=shape_path(shape)
                a,b=anchors[seq:seq+2]
                path=[point(axis,a),*axis[1][bisect_right(axis[0],a):bisect_left(axis[0],b)],point(axis,b)]
                path[0],path[-1]=start,end
                kind='时刻推算'
            else:
                if is_hsr:
                    kind,path=fast_network.route(start,end)
                elif is_ordinary:
                    kind,path=slow_network.route(start,end)
                    if kind=='路网推测':
                        slow_len=cumulative(path)[-1]
                        if slow_len*3.6>(arr-dep)*220:
                            alt_kind,alt_path=network.route(start,end)
                            if alt_kind=='路网推测' and cumulative(alt_path)[-1]*3.6<=(arr-dep)*220:
                                kind,path=alt_kind,alt_path
                    elif kind=='站间示意':
                        # Prefer pure-conventional basemap tracks/corridors before borrowing
                        # unfiltered shapes (which include HSR corridors passing pure-HSR hubs
                        # like Shanghai Hongqiao, Guangzhou South, or Nanjing South).
                        full_kind,full_path=network.route(start,end)
                        if full_kind=='路网推测':
                            lines=tuple(sorted(tiles.visits[s].keys() & tiles.visits[n].keys()))
                            tile_kind,tile_path=tiles.route(s,n,start,end,True,prefer_hsr=False)
                            alt_kind,alt_path=corridors.station_route(s,n,start,end,False,lines)
                            cruise=max(1,(arr-dep)-min(60,(arr-dep)/4))
                            full_len=cumulative(full_path)[-1]
                            alt_ds=cumulative(alt_path) if alt_path else None
                            tile_ds=cumulative(tile_path) if tile_kind=='底图推测' else None
                            if (tile_ds
                                    and corridors.conventional_coverage(tile_path)>=0.70
                                    and tile_ds[-1]*3.6<=200*cruise
                                    and early_station_pass(tile_path,tile_ds,end) is None
                                    and (alt_ds is None or tile_ds[-1]<=alt_ds[-1]*1.12+3000)
                                    and tile_ds[-1]<=full_len*1.35+15000):
                                kind,path=tile_kind,tile_path
                            elif (alt_ds
                                    and corridors.conventional_coverage(alt_path)>=0.70
                                    and alt_ds[-1]*3.6<=200*cruise
                                    and early_station_pass(alt_path,alt_ds,end) is None
                                    and alt_ds[-1]<=full_len*1.35+15000):
                                kind,path=alt_kind,alt_path
                            else:
                                kind,path=full_kind,full_path
                else:
                    kind,path=network.route(start,end)
                if kind=='路网推测':
                    # A disconnected platform vertex can force the graph search
                    # past the destination to a distant crossover and back.
                    lines=tiles.visits[s].keys() & tiles.visits[n].keys()
                    mileages=tiles.station_distances(s,n)
                    distances=cumulative(path)
                    length=distances[-1]
                    first_visit=early_station_pass(path,distances,end)
                    group=runs[trip][0][:1]
                    limit=380 if group in emu else 220
                    if (first_visit is not None or length*3.6>(arr-dep)*limit
                            or (mileages and all(length-m>max(5000,.18*m) for m in mileages))):
                        tile_kind,tile_path=tiles.route(s,n,start,end,group not in fast_set,prefer_hsr=is_hsr)
                        options=[]
                        if tile_kind=='底图推测':
                            options.append((tile_kind,tile_path))
                        donor=donors.route(s,n,group if group.isalpha() else '#',start,end)
                        if donor:
                            options.append(('同类车径路推测',donor))
                        for alt_kind,alt in options:
                            ds=cumulative(alt)
                            if ds[-1]*3.6>(arr-dep)*limit or early_station_pass(alt,ds,end) is not None:
                                continue
                            if lines and not any(tiles.fits_line(line,s,n,alt) for line in lines):
                                continue
                            if not lines and alt_kind=='底图推测':
                                # Anonymous tracks alone do not identify a service's route.
                                # Require independent agreement with the first approach.
                                if first_visit is None or abs(ds[-1]-first_visit)>max(1200,.02*first_visit):
                                    continue
                            saving=length-ds[-1]
                            if saving>max(3000,.12*length) or (first_visit is not None and saving>8000):
                                kind,path=alt_kind,alt
                                break
                if kind=='站间示意':
                    kind,path=tiles.route(s,n,start,end,runs[trip][0][:1] not in fast_set,prefer_hsr=is_hsr)
                    if kind in {'底图推测','站序示意'}:
                        length=sum(metres(a,b) for a,b in zip(path,path[1:]))
                        speed=length*3.6/(arr-dep)
                        if speed>(380 if runs[trip][0][:1] in emu else 220):
                            kind,path='站间示意',[start,end]
                if kind in {'站间示意','站序示意'}:
                    prefix=runs[trip][0][0]
                    donor=donors.route(s,n,prefix if prefix.isalpha() else '#',start,end)
                    if donor:
                        length=sum(metres(a,b) for a,b in zip(donor,donor[1:]))
                        known=tiles.visits[s].keys() & tiles.visits[n].keys()
                        if (length*3.6/(arr-dep)<=(380 if prefix in emu else 220)
                                and (not known or any(tiles.fits_line(name,s,n,donor) for name in known))):
                            kind,path='同类车径路推测',donor
                if kind in {'站间示意','站序示意'}:
                    fast='hsr' if is_hsr else (prefix in fast_set)
                    lines=tuple(sorted(tiles.visits[s].keys() & tiles.visits[n].keys()))
                    kind,path=corridors.station_route(s,n,start,end,fast,lines)
                    if not path:
                        raise ValueError(f'{trip} {s} → {n}: unresolved railway corridor')
                    speed=sum(metres(a,b) for a,b in zip(path,path[1:]))*3.6/(arr-dep)
                    if speed>(380 if fast else 220):
                        raise ValueError(f'{trip} {s} → {n}: implausible corridor speed {speed:.1f}')
            line=CONVENTIONAL_LINES.get(frozenset((s,n))) if trip in ordinary else None
            on_high_speed = line and corridors.follows_parallel_high_speed(path,line)
            if line and (on_high_speed or kind=='路网推测'):
                replacement=tiles.conventional_station_path(corridors,s,n,start,end,line)
                distances=cumulative(replacement) if replacement else None
                if (distances and distances[-1]*3.6<=200*(arr-dep-min(60,(arr-dep)/4))
                        and early_station_pass(replacement,distances,end) is None):
                    kind,path='底图推测',replacement
                elif on_high_speed:
                    kind='径路不确定'
            if kind in {'时刻推算','路网推测'}:
                mileages=tiles.station_distances(s,n)
                cleaned=simplify_leg([tuple(p) for p in path], arr-dep,
                                     380 if runs[trip][0][:1] in emu else 220, mileages)
                if cleaned:
                    kind,path='轨迹去绕行推测',cleaned
            if kind=='路网推测':
                group=runs[trip][0][:1]
                candidate=(tiles.conventional_parallel_route(corridors,s,n,path,arr-dep)
                           if trip in ordinary else None)
                if not candidate:
                    candidate=tiles.compare_fallback(corridors,donors,s,n,start,end,path,arr-dep,group,prefer_hsr=is_hsr,first_day=first_day)
                if candidate:
                    kind,path=candidate
            if is_hsr and kind in {'路网推测','径路不确定'}:
                # Symmetric to conventional_parallel_route: if an inferred shape-graph
                # leg for a 200+ km/h service still rides classic R/R2 track (or detours
                # onto one), replace it when CorridorNetwork('hsr') finds a clean HSR/RR alignment.
                ratio,maxc=corridors.classic_conventional_exposure(path)
                if ratio>=.15 and maxc>=3000:
                    common=tuple(sorted(tiles.visits[s].keys() & tiles.visits[n].keys()))
                    alt_kind,alt=corridors.station_route(s,n,start,end,'hsr',common)
                    if alt:
                        cur_len=cumulative(path)[-1]
                        ds=cumulative(alt)
                        alt_len=ds[-1]
                        if (alt_len*3.6<=(arr-dep)*380
                                and alt_len<=max(cur_len*1.15,cur_len+5000)
                                and early_station_pass(alt,ds,end) is None):
                            alt_ratio,alt_maxc=corridors.classic_conventional_exposure(alt)
                            cleaner=(alt_maxc<2000 or (alt_ratio<ratio*.5 and alt_maxc<maxc*.7))
                            line_ok=(not common
                                     or any(tiles.fits_line(line,s,n,alt) for line in common)
                                     or corridors.station_line_support(alt,common,common))
                            if cleaner and line_ok:
                                kind,path=alt_kind,alt
            if trip in ordinary and kind in {'路网推测','径路不确定'}:
                group=number[0] if number[0].isalpha() else '#'
                reviewed=witnesses.review(s,n,path,arr-dep,service,donors,group)
                if reviewed: kind,path=reviewed
            if kind != '含铁路轮渡推测':
                hp = find_hairpin_excursion(path)
                if hp is not None:
                    cur_len = cumulative(path)[-1]
                    mileages = tiles.station_distances(s, n)
                    pruned_est = cur_len - hp['removed_m']
                    documented = bool(mileages) and any(
                        abs(cur_len - m) <= 1500.0 and (m - pruned_est) > max(3000.0, 0.08 * m)
                        for m in mileages
                    )
                    if not documented:
                        group = number[:1]
                        limit = 380 if group in emu else 220
                        cruise = max(1.0, (arr - dep) - min(60.0, (arr - dep) / 4.0))
                        common = tuple(sorted(tiles.visits[s].keys() & tiles.visits[n].keys()))
                        fast = 'hsr' if is_hsr else (group in fast_set)
                        cur_ratio, cur_maxc = corridors.classic_conventional_exposure(path) if is_hsr else (0.0, 0.0)
                        candidates = []
                        alt_kind, alt_path = corridors.station_route(s, n, start, end, fast, common)
                        if alt_path:
                            candidates.append((alt_kind, alt_path))
                        donor = donors.route(s, n, group if group.isalpha() else '#', start, end)
                        if donor:
                            candidates.append(('同类车径路推测', donor))
                        if kind == '路网推测':
                            tk, tp = tiles.route(s, n, start, end, group not in fast_set, prefer_hsr=is_hsr)
                            if tk == '底图推测' and tp:
                                candidates.append((tk, tp))
                        best_rep = None
                        for cand_kind, raw_cand in candidates:
                            cand_path = [tuple(p) for p in raw_cand]
                            cand_ds = cumulative(cand_path)
                            cand_len = cand_ds[-1]
                            if cand_len >= cur_len - 1000.0:
                                continue
                            if cand_len * 3.6 > (arr - dep) * limit:
                                continue
                            if early_station_pass(cand_path, cand_ds, end) is not None:
                                continue
                            if mileages and not any(
                                abs(cand_len - m) <= max(5000.0, 0.15 * m) for m in mileages
                            ):
                                if any(abs(cur_len - m) <= max(5000.0, 0.15 * m) for m in mileages):
                                    continue
                            if is_ordinary:
                                if line and corridors.follows_parallel_high_speed(cand_path, line):
                                    continue
                                if cand_len * 3.6 > 200 * cruise:
                                    continue
                                if cand_kind in {'底图接轨推测', '底图推测'} and corridors.conventional_coverage(cand_path) < 0.70:
                                    continue
                            elif is_hsr:
                                c_ratio, c_maxc = corridors.classic_conventional_exposure(cand_path)
                                if c_maxc > max(2000.0, cur_maxc) or c_ratio > max(0.10, cur_ratio + 0.02):
                                    continue
                            cand_hp = find_hairpin_excursion(cand_path)
                            if cand_hp is not None and cand_hp['arm_m'] >= hp['arm_m'] - 1000.0:
                                continue
                            rank = (0 if cand_hp is None else 1, cand_len)
                            if best_rep is None or rank < best_rep[0]:
                                best_rep = (rank, cand_kind, cand_path)
                        if best_rep is not None:
                            _, kind, path = best_rep
                        # Geometrically prune any remaining mid-leg hairpin spike/backtrack/overshoot.
                        if find_hairpin_excursion(path) is not None:
                            pruned, removed_m = prune_hairpin_excursions(path)
                            if removed_m >= 1500.0 and len(pruned) >= 2:
                                new_len = cumulative(pruned)[-1]
                                if new_len >= max(300.0, metres(start, end) * 0.90) and new_len * 3.6 <= (arr - dep) * limit:
                                    path = pruned
                # Also prune short (250-1000 m) sharp tile-join / GTFS U-turn kinks so
                # downstream OSM routing never hits an unroutable 180 deg mid-leg spike.
                pruned_s, removed_s = prune_hairpin_excursions(path, min_arm_m=250.0, max_sep_m=450.0)
                if removed_s >= 400.0 and len(pruned_s) >= 2:
                    group = number[:1]
                    limit = 380 if group in emu else 220
                    new_len = cumulative(pruned_s)[-1]
                    if new_len >= max(300.0, metres(start, end) * 0.90) and new_len * 3.6 <= (arr - dep) * limit:
                        path = pruned_s
            indexed=[]
            distance=0.
            for p in path:
                if indexed:
                    delta=metres(indexed[-1][1:],p)
                    if delta<0.01: continue
                    distance+=delta
                indexed.append([distance,*p])
            if len(indexed)<2: raise ValueError(f'{trip}: coincident stations {s} and {n}')
            blob=zlib.compress(json.dumps(indexed,separators=(',',':')).encode(),1)
            out.execute('INSERT INTO display_legs VALUES(?,?,?,?,?,?)',(trip,seq,dep,arr,kind,blob))
            ds=[v[0] for v in indexed]
            for t in range(dep//WINDOW*WINDOW,arr,WINDOW):
                # A one-minute ramp at each end. Bound the nonlinear progress by
                # its maximum displacement from constant speed (one ramp duration).
                ramp=min(60,(arr-dep)/4)
                lo=max(0,(t-dep-ramp)/(arr-dep))*distance
                hi=min(1,(t+WINDOW-dep+ramp)/(arr-dep))*distance
                part=indexed[max(0,bisect_right(ds,lo)-1):bisect_left(ds,hi)+1]
                xs=[p[1] for p in part]; ys=[p[2] for p in part]
                out.execute('INSERT INTO display_windows VALUES(?,?,?,?,?,?,?,?)',
                    (t%DAY,t//DAY,trip,seq,min(xs),min(ys),max(xs),max(ys)))
    out.execute('CREATE INDEX display_bucket ON display_windows(bucket,west)')
