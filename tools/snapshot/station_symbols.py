"""Measure station axes, daily hub tiers, and unified precise station GeoJSON."""
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta
import gzip
import hashlib
import sqlite3
import json
import math

from index_rail_map import (
    ROOT,
    _named_features,
    coordinate,
    fields,
    packed,
    tile_coordinate,
    tile_paths,
    to_map_coordinates,
)


def platform_axis(seed, nearby, x, y):
    """Fit a straight axis to the connected track inside the station footprint."""
    # At max zoom, one z8 tile spans 8192 screen pixels. Use ~36 px
    # either side of the platform centre, half the largest station symbol.
    radius = 36 / 8192
    name,ox,oy,dx,dy,length2 = seed
    f = max(0,min(1,((x-ox)*dx+(y-oy)*dy)/length2))
    cx,cy = ox+f*dx,oy+f*dy
    neighbors = defaultdict(set)
    for other,ax,ay,u,v,_ in nearby:
        if other == name:
            a,b = (ax,ay),(ax+u,ay+v)
            neighbors[a].add(b)
            neighbors[b].add(a)
    def end_of_platform(prev, node):
        origin = (cx,cy)
        remaining = radius
        seen = {prev}
        while node not in seen:
            seen.add(node)
            length = math.dist(origin,node)
            if length >= remaining:
                f = remaining/length
                return tuple(p+f*(q-p) for p,q in zip(origin,node))
            remaining -= length
            options = neighbors[node]-seen
            if not options:
                break
            # Continue along the straightest branch of this railway at a turnout.
            def alignment(q, cur_node=node, cur_prev=prev):
                return sum((cur_node[i]-cur_prev[i])*(q[i]-cur_node[i]) for i in (0,1))/math.dist(cur_node,q)
            forward = max(sorted(options),key=alignment)
            if alignment(forward) <= 0:
                break
            origin,prev,node = node,node,forward
        return node

    a,b = (ox,oy),(ox+dx,oy+dy)
    left,right = end_of_platform(b,a),end_of_platform(a,b)
    return round(math.degrees(math.atan2(right[0]-left[0],left[1]-right[1]))) % 180


def build_axes(graph):
    grid = defaultdict(list)
    cell = 32  # About four kilometres in eastern China.

    def index(name, points):
        for (x,y),(u,v) in zip(points, points[1:]):
            dx,dy = u-x,v-y
            length2 = dx*dx+dy*dy
            if not length2:
                continue
            segment = (name,x,y,dx,dy,length2)
            for i in range(math.floor(min(x,u)*cell), math.floor(max(x,u)*cell)+1):
                for j in range(math.floor(min(y,v)*cell), math.floor(max(y,v)*cell)+1):
                    grid[i,j].append(segment)

    for tile in (ROOT/'map/tiles/8').glob('*/*.pbf'):
        for layer,name,paths,_ in _named_features(tile, include_unnamed_rail=True):
            if layer == b'rail':
                for path in paths:
                    index(name,path)
    for feature in json.loads((ROOT/'map/rail-detail.geojson').read_text())['features']:
        geom = feature['geometry']
        if geom['type'] == 'LineString':
            index(feature['properties'].get('rail'), [tile_coordinate(*p) for p in geom['coordinates']])

    axes = {}
    for kid in graph.pois:
        coord = graph.position(kid)
        if not coord:
            continue
        x,y = tile_coordinate(*coord)
        i,j = math.floor(x*cell),math.floor(y*cell)
        lines = {name for eid,_ in graph.positions_for[kid] for name in graph.line_names[eid]}
        references = []
        for eid,pos in graph.positions_for[kid]:
            stops = graph.features[eid]['stations']
            for index in (pos-1,pos+1):
                if 0 <= index < len(stops):
                    adjacent = graph.position(stops[index].get('kid'))
                    if adjacent:
                        u,v = tile_coordinate(*adjacent)
                        if (u,v) != (x,y):
                            references.append(math.degrees(math.atan2(u-x,y-v)) % 180)
        best = None
        relaxed = None
        nearby = {s for a in range(i-1,i+2) for b in range(j-1,j+2)
                  for s in grid.get((a,b), ())}
        for segment in sorted(nearby):
            name,ox,oy,dx,dy,length2 = segment
            f = max(0,min(1,((x-ox)*dx+(y-oy)*dy)/length2))
            d = math.hypot(x-ox-f*dx,y-oy-f*dy)
            if d > .018:
                continue
            angle = math.degrees(math.atan2(dx,-dy)) % 180
            error = min((abs((angle-ref+90)%180-90) for ref in references), default=0)
            score = (d + (0 if name in lines else .0015), -length2)
            # Prefer a documented connection within the tile simplification tolerance.
            if d <= .006 and (name in lines or error <= 35):
                if best is None or score < best[0]:
                    best = score,segment
            elif name in lines or not references or error <= 45:
                if relaxed is None or score < relaxed[0]:
                    relaxed = score,segment
        chosen = best or relaxed
        if chosen:
            axes[kid] = platform_axis(chosen[1],nearby,x,y)
        elif references:
            axes[kid] = round(references[0]) % 180
    return axes


def build_sizes(graph, db, folder):
    # Group first by service and day offset, then expand the GTFS calendar.
    services = defaultdict(list)
    for service,day in db.execute("SELECT service,date FROM dates WHERE kind=1"):
        services[service].append(datetime.strptime(day,'%Y%m%d').date())
    calls = db.execute("""
        WITH bounds AS (SELECT trip,min(seq) first,max(seq) last FROM times GROUP BY trip),
        events AS (
            SELECT station,service,arrival AS t FROM times v JOIN bounds USING(trip)
            JOIN trips ON trips.id=v.trip WHERE seq<>first
            UNION ALL
            SELECT station,service,departure FROM times v JOIN bounds USING(trip)
            JOIN trips ON trips.id=v.trip WHERE seq<>last
        )
        SELECT station,service,cast(substr(t,1,instr(t,':')-1) AS INTEGER)/24,count(*)
        FROM events WHERE t IS NOT NULL GROUP BY 1,2,3
    """)
    groups = defaultdict(dict)
    for code,service,offset,n in calls:
        groups[service,offset][graph.kid_for.get(code,code)] = n
    totals = defaultdict(Counter)
    for (service,offset),counts in groups.items():
        for day in services[service]:
            totals[day+timedelta(days=offset)].update(counts)
    days = {}
    for day,counts in totals.items():
        tiers = {kid:min(16,round(16*(min(n,860)/860)**1.8)) for kid,n in counts.items()}
        body = json.dumps({k:v for k,v in tiers.items() if v},sort_keys=True,separators=(',',':'))
        key = hashlib.sha256(body.encode()).hexdigest()[:16]
        (folder/(key+'.json')).write_text(body)
        days[day.isoformat()] = key
    return days


def write_atlas(folder, sizes):
    sprites = []
    for row,ink in enumerate(('#24595a','#7139a4')):
        sprites.append(f'<rect x="1" y="{row*80+1}" width="9" height="9" rx="2" fill="{ink}" stroke="white"/><path d="M3 {row*80+5.5}h5" stroke="white"/>')
        for tier,(length,width) in enumerate(sizes):
            x,y = 40*tier+(40-width)/2,80*row+(80-length)/2
            tracks = max(2,round((width-3)/5))
            stripes = ''.join(f'<rect x="{x+(i+.5)*width/tracks-0.8}" y="{y+5}" width="1.6" height="{length-10}" rx=".8" fill="#edf7ef"/>' for i in range(tracks))
            sprites.append(f'<rect x="{x}" y="{y}" width="{width}" height="{length}" rx="3" fill="{ink}" stroke="white" stroke-width="2"/>{stripes}<rect x="{x+1}" y="{y+length/2-1.6}" width="{width-2}" height="3.2" fill="{ink}"/>')
    (folder/'platforms.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" width="1360" height="320" viewBox="0 0 680 160">'+''.join(sprites)+'</svg>')


def _decode_mvt_value(blob):
    for key, value in fields(blob):
        if key == 1:
            return value.decode("utf-8", "replace")
        if key in (4, 5):
            return value
        if key == 6:
            return (value >> 1) ^ -(value & 1)
        if key == 7:
            return bool(value)
    return None


def extract_tile_station_pois(tiles_z8_dir):
    """Extract all railpoi0/railpoi1 station metadata and fallback coordinates from z=8 tiles."""
    by_kid = {}
    if not tiles_z8_dir.is_dir():
        return by_kid
    for path in sorted(tiles_z8_dir.glob("*/*.pbf")):
        tile_x, tile_y = int(path.parent.name), int(path.stem)
        raw = path.read_bytes()
        if raw.startswith(b"\x1f\x8b"):
            raw = gzip.decompress(raw)
        for tag, layer_blob in fields(raw):
            if tag != 3:
                continue
            parts = defaultdict(list)
            for key, value in fields(layer_blob):
                parts[key].append(value)
            lname = parts[1][0].decode("utf-8") if parts[1] else ""
            if lname not in ("railpoi0", "railpoi1"):
                continue
            group = 0 if lname == "railpoi0" else 1
            keys = [k.decode("utf-8") for k in parts[3]]
            values = [_decode_mvt_value(blob) for blob in parts[4]]
            extent = parts[5][0] if parts[5] else 4096
            for feature_blob in parts[2]:
                attrs = dict(fields(feature_blob))
                tags = iter(packed(attrs.get(2, b"")))
                props = {keys[k]: values[v] for k, v in zip(tags, tags)}
                name = props.get("name:zh")
                kid = props.get("kid")
                if not name or not kid or 4 not in attrs:
                    continue
                pts = list(tile_paths(attrs[4], tile_x, tile_y, extent))
                if not pts or not pts[0]:
                    continue
                lon, lat = coordinate(*pts[0][0])
                level = props.get("level")
                if not isinstance(level, int):
                    level = 100 if group == 0 else 408
                candidate = {
                    "kid": str(kid),
                    "name": str(name),
                    "type": str(props.get("type") or ("S1" if group == 0 else "S4")),
                    "level": level,
                    "anchor": str(props.get("anchor") or "R"),
                    "group": group,
                    "coord": (lon, lat),
                }
                prev = by_kid.get(candidate["kid"])
                if prev is None or (candidate["group"], candidate["level"]) < (prev["group"], prev["level"]):
                    by_kid[candidate["kid"]] = candidate
    return by_kid


def _choose_anchor(lon, lat, occupied):
    """Place a rescued station label away from its nearest neighbouring station within ~3 km."""
    best_d2 = 0.03 * 0.03
    nearest = None
    for ox, oy in occupied:
        dx, dy = lon - ox, lat - oy
        d2 = dx * dx + dy * dy
        if 1e-12 < d2 < best_d2:
            best_d2 = d2
            nearest = (dx, dy)
    if nearest is None:
        return "R"
    dx, dy = nearest
    if abs(dx) >= abs(dy):
        return "R" if dx >= 0 else "L"
    return "T" if dy >= 0 else "B"


def build_stations_geojson(graph, db, tiles_z8_dir):
    """Build the unified meter-level station GeoJSON covering all z=8 POIs + rescued active stops."""
    tile_pois = extract_tile_station_pois(tiles_z8_dir)
    features = []
    emitted_kids = set()
    emitted_by_name = defaultdict(list)
    occupied_coords = []
    upgraded_coords = 0

    for kid, meta in tile_pois.items():
        pos = graph.position(kid) if kid in graph.pois else None
        if pos:
            lon, lat = pos
            upgraded_coords += 1
        else:
            lon, lat = meta["coord"]
        lon_r, lat_r = round(lon, 6), round(lat, 6)
        emitted_kids.add(kid)
        emitted_by_name[meta["name"]].append((lon_r, lat_r))
        occupied_coords.append((lon_r, lat_r))
        features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [lon_r, lat_r]},
            "properties": {
                "kid": kid,
                "name:zh": meta["name"],
                "type": meta["type"],
                "level": meta["level"],
                "anchor": meta["anchor"],
                "group": meta["group"],
            },
        })

    active_rows = db.execute("""
        SELECT s.id, s.name, s.lon, s.lat, COUNT(t.trip) AS calls
        FROM stops s
        JOIN times t ON t.station = s.id
        GROUP BY s.id
        ORDER BY calls DESC, s.id
    """).fetchall()

    rescued_count = 0
    for code, name, gtfs_lon, gtfs_lat, calls in active_rows:
        kid = graph.kid_for.get(code)
        station_key = kid or code
        if station_key in emitted_kids:
            continue
        pos = graph.position(kid) if kid and kid in graph.pois else None
        if pos:
            lon, lat = pos
        elif gtfs_lon is not None and gtfs_lat is not None:
            lon, lat = to_map_coordinates(gtfs_lon, gtfs_lat)
        else:
            continue
        lon_r, lat_r = round(lon, 6), round(lat, 6)
        # Skip if an identical station name already exists right at this location.
        if any(math.hypot(lon_r - ox, lat_r - oy) < 0.005 for ox, oy in emitted_by_name.get(name, ())):
            continue
        anchor = _choose_anchor(lon_r, lat_r, occupied_coords)
        stype = "S2" if calls >= 120 else "S4"
        level = 350 if calls >= 150 else (400 if calls >= 50 else 450)
        emitted_kids.add(station_key)
        emitted_by_name[name].append((lon_r, lat_r))
        occupied_coords.append((lon_r, lat_r))
        rescued_count += 1
        features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [lon_r, lat_r]},
            "properties": {
                "kid": station_key,
                "name:zh": name,
                "type": stype,
                "level": level,
                "anchor": anchor,
                "group": 2,
            },
        })

    features.sort(key=lambda f: (f["properties"]["group"], f["properties"]["level"], f["properties"]["kid"]))
    stats = {
        "total": len(features),
        "hubs": sum(1 for f in features if f["properties"]["group"] == 0),
        "regional": sum(1 for f in features if f["properties"]["group"] == 1),
        "rescued": rescued_count,
        "upgradedCoords": upgraded_coords,
    }
    return {"type": "FeatureCollection", "features": features}, stats


if __name__ == '__main__':
    from server import GRAPH, DB
    folder = ROOT/'map/station-symbols'
    folder.mkdir(exist_ok=True)
    with closing(sqlite3.connect(DB)) as db:
        days = build_sizes(GRAPH,db,folder)
        stations_fc, station_stats = build_stations_geojson(GRAPH, db, ROOT/'map/tiles/8')
    manifest = dict(axes=build_axes(GRAPH),days=days,
                    sizes=[[round(62+12*t/16),round(10+24*t/16)] for t in range(17)])
    write_atlas(folder, manifest['sizes'])
    (folder/'index.json').write_text(json.dumps(manifest,separators=(',',':')))
    (folder/'stations.geojson').write_text(
        json.dumps(stations_fc, ensure_ascii=False, separators=(',', ':')),
        encoding='utf-8',
    )
    print(
        f"Stations GeoJSON: {station_stats['total']:,} total "
        f"({station_stats['hubs']} hubs, {station_stats['regional']:,} regional, "
        f"{station_stats['rescued']} rescued active stops; "
        f"{station_stats['upgradedCoords']:,} upgraded to precise coordinates)"
    )
