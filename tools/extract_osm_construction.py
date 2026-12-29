#!/usr/bin/env python3
"""Extract China + Taiwan railways under construction from OpenStreetMap into a
compact, pure WGS-84 polyline5 JSON dataset for optional on-demand map display.

Supports reading a cached Overpass JSON dump (`--overpass-json`), fetching live
from Overpass API (`--fetch-overpass`), or extracting from local OSM `.pbf`
files (`--pbfs`, requires `osmium`). Output coordinates remain pure WGS-84;
RailLive's calibrated map projection is applied at runtime in the browser.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import gzip
import json
import math
from pathlib import Path
import re
import urllib.parse
import urllib.request

try:
    import osmium
except ImportError:
    osmium = None

_BaseHandler = osmium.SimpleHandler if osmium is not None else object

OVERPASS_URL = 'https://overpass-api.de/api/interpreter'
OVERPASS_QUERY = """
[out:json][timeout:120][maxsize:134217728];
area["ISO3166-1"~"^(CN|TW|HK|MO)$"]->.cn;
(
  way["railway"="construction"]["construction"~"^(rail|highspeed|narrow_gauge|yes|railway)$"](area.cn);
  way["railway"="construction"][!"construction"](area.cn);
  way["railway"="rail"]["state"="construction"](area.cn);
  way["construction:railway"~"^(rail|highspeed|narrow_gauge)$"](area.cn);
)->.cways;
(
  .cways;
  rel(bw.cways)["type"="route"]["route"~"^(railway|tracks)$"];
);
out body geom;
""".strip()

ALLOWED_CONSTRUCTION_VALUES = frozenset({'', 'rail', 'highspeed', 'narrow_gauge', 'yes', 'railway'})
EXCLUDED_SERVICES = frozenset({'yard', 'siding', 'crossover', 'spur'})
EXCLUDED_USAGES = frozenset({'industrial', 'military', 'tourism'})

SPEED_RE = re.compile(r'(\d{2,3})')
DATE_RE = re.compile(r'(20\d{2})(?:[-./年](\d{1,2})(?:[-./月](\d{1,2}))?)?')
DIR_SUFFIX_RE = re.compile(
    r'\s*[（(]?(上行|下行|左线|右线|正线|上行线|下行线|南下|北上|南向|北向|東行|西行|东行|西行)[）)]?$'
)
SUBWAY_OR_NOISE_RE = re.compile(
    r'(地铁|地鐵|轻轨|輕軌|有轨电车|单轨|雲巴|云巴|磁浮|MRT|Metro|Line\s*\d|'
    r'号线|號線|APM|捷运|捷運|站台|预留|預留)',
    re.I,
)
HSR_NAME_HINTS = ('高速', '高铁', '客专', '高鐵', '客專')
RR_NAME_HINTS = ('城际', '城際', '市域', '快轨', '快軌')
MIN_UNNAMED_KM = 0.35
MIN_VALID_OPEN_YEAR = 2026


def clean_line_name(name):
    s = (name or '').strip()
    while s:
        nxt = DIR_SUFFIX_RE.sub('', s).strip()
        if nxt == s:
            break
        s = nxt
    return s


def parse_speed(tags):
    for key in ('maxspeed', 'construction:maxspeed', 'maxspeed:forward', 'maxspeed:backward'):
        val = tags.get(key)
        if val:
            m = SPEED_RE.search(str(val))
            if m:
                spd = int(m.group(1))
                if 40 <= spd <= 450:
                    return spd
    return 0


def parse_opening_date(tags, min_year=MIN_VALID_OPEN_YEAR):
    for key in ('opening_date', 'construction:opening_date', 'start_date'):
        raw = str(tags.get(key) or '').strip()
        if not raw:
            continue
        m = DATE_RE.search(raw)
        if not m:
            continue
        year = int(m.group(1))
        if year < min_year or year > 2045:
            continue
        month = int(m.group(2)) if m.group(2) else 0
        day = int(m.group(3)) if m.group(3) else 0
        if 1 <= month <= 12:
            if 1 <= day <= 31:
                return f'{year:04d}-{month:02d}-{day:02d}'
            return f'{year:04d}-{month:02d}'
        return f'{year:04d}'
    return ''


def is_construction_rail_way(tags):
    """Return True iff OSM tags represent a national/intercity railway under construction."""
    rw = (tags.get('railway') or '').lower()
    constr = (tags.get('construction') or '').lower()
    constr_rw = (tags.get('construction:railway') or '').lower()
    state = (tags.get('state') or '').lower()

    if rw == 'construction':
        if constr not in ALLOWED_CONSTRUCTION_VALUES:
            return False
        if constr_rw not in ALLOWED_CONSTRUCTION_VALUES:
            return False
    elif rw == 'rail' and state == 'construction':
        pass
    elif constr_rw in ('rail', 'highspeed', 'narrow_gauge') and rw in ('', 'construction'):
        pass
    else:
        return False

    if (tags.get('service') or '').lower() in EXCLUDED_SERVICES:
        return False
    if (tags.get('usage') or '').lower() in EXCLUDED_USAGES:
        return False
    if any((tags.get(k) or '').lower() == 'yes' for k in ('subway', 'tram', 'light_rail', 'monorail')):
        return False
    return True


def classify_construction_way(tags, rel_list, name):
    speed = parse_speed(tags)
    highspeed = (tags.get('highspeed') or '').lower() == 'yes'
    open_date = parse_opening_date(tags)
    for _, rt in rel_list:
        if not speed:
            speed = parse_speed(rt)
        if (rt.get('highspeed') or '').lower() == 'yes':
            highspeed = True
        if not open_date:
            open_date = parse_opening_date(rt)

    if speed >= 250:
        cls = 'HSR'
    elif speed >= 200:
        cls = 'HSR' if any(k in name for k in HSR_NAME_HINTS) else 'RR'
    elif speed > 0:
        cls = 'RR' if any(k in name for k in RR_NAME_HINTS) else 'R'
    elif highspeed or any(k in name for k in HSR_NAME_HINTS):
        cls = 'HSR'
    elif any(k in name for k in RR_NAME_HINTS):
        cls = 'RR'
    else:
        cls = 'R'
    return cls, speed, open_date


def haversine_km(coords):
    total = 0.0
    for i in range(1, len(coords)):
        lon1, lat1 = coords[i - 1]
        lon2, lat2 = coords[i]
        dlat = math.radians(lat2 - lat1)
        dlon = math.radians(lon2 - lon1)
        a = (
            math.sin(dlat * 0.5) ** 2
            + math.cos(math.radians(lat1))
            * math.cos(math.radians(lat2))
            * math.sin(dlon * 0.5) ** 2
        )
        total += 6371.0 * 2.0 * math.asin(min(1.0, math.sqrt(a)))
    return total


def encode_polyline5(coords):
    """Encode [(lon, lat), ...] into standard Google polyline5 (1e-5 deg ≈ 1.1 m)."""
    out = []
    plon = plat = 0
    for lon, lat in coords:
        ilon = round(lon * 100_000)
        ilat = round(lat * 100_000)
        for delta in (ilat - plat, ilon - plon):
            val = ~(delta << 1) if delta < 0 else (delta << 1)
            while val >= 0x20:
                out.append(chr((0x20 | (val & 0x1F)) + 63))
                val >>= 5
            out.append(chr(val + 63))
        plon, plat = ilon, ilat
    return ''.join(out)


def decode_polyline5(encoded):
    """Decode standard Google polyline5 back to [(lon, lat), ...]."""
    coords = []
    idx = 0
    lat = lon = 0
    length = len(encoded)
    while idx < length:
        for axis in (0, 1):
            shift = result = 0
            while idx < length:
                b = ord(encoded[idx]) - 63
                idx += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            delta = ~(result >> 1) if (result & 1) else (result >> 1)
            if axis == 0:
                lat += delta
            else:
                lon += delta
        coords.append((lon / 100_000.0, lat / 100_000.0))
    return coords


def stitch_segments(segments):
    """Merge endpoint-sharing polyline segments into continuous chains."""
    if len(segments) <= 1:
        return [list(seg) for seg in segments]
    adj = defaultdict(list)
    for idx, seg in enumerate(segments):
        a = (round(seg[0][0], 5), round(seg[0][1], 5))
        b = (round(seg[-1][0], 5), round(seg[-1][1], 5))
        adj[a].append((idx, False))
        adj[b].append((idx, True))

    used = [False] * len(segments)
    chains = []
    for i in range(len(segments)):
        if used[i]:
            continue
        used[i] = True
        chain = list(segments[i])
        while True:
            end = (round(chain[-1][0], 5), round(chain[-1][1], 5))
            nxt = next(((j, rev) for j, rev in adj[end] if not used[j]), None)
            if nxt is None:
                break
            j, rev = nxt
            used[j] = True
            part = list(reversed(segments[j])) if rev else segments[j]
            chain.extend(part[1:])
        while True:
            start = (round(chain[0][0], 5), round(chain[0][1], 5))
            nxt = next(((j, rev) for j, rev in adj[start] if not used[j]), None)
            if nxt is None:
                break
            j, rev = nxt
            used[j] = True
            part = segments[j] if rev else list(reversed(segments[j]))
            chain = part[:-1] + chain
        chains.append(chain)
    return chains


def build_dataset(ways_iter, way_rels, updated_date):
    """Build compact pure-WGS-84 construction rail JSON payload from (way_id, tags, coords)."""
    grouped = defaultdict(list)
    stats = Counter()
    cls_km = defaultdict(float)
    named_corridors = set()

    for wid, tags, coords in ways_iter:
        if len(coords) < 2 or not is_construction_rail_way(tags):
            stats['skipped_filter'] += 1
            continue
        km = haversine_km(coords)
        if coords[0] == coords[-1] and len(coords) >= 4 and km < 1.0:
            stats['skipped_polygon'] += 1
            continue

        rel_list = way_rels.get(wid, ())
        wname = clean_line_name(tags.get('name:zh') or tags.get('name') or '')
        rname = next((clean_line_name(rn) for rn, _ in rel_list if clean_line_name(rn)), '')
        name = wname or rname
        if name and SUBWAY_OR_NOISE_RE.search(name):
            stats['skipped_subway_noise'] += 1
            continue
        if not name and km < MIN_UNNAMED_KM:
            stats['skipped_short_unnamed'] += 1
            continue

        cls, speed, open_date = classify_construction_way(tags, rel_list, name)
        grouped[(cls, name, speed, open_date)].append(coords)
        stats[f'ways:{cls}'] += 1
        cls_km[cls] += km
        if name:
            named_corridors.add(name)

    records = []
    for (cls, name, speed, open_date), segs in sorted(grouped.items()):
        chains = stitch_segments(segs)
        chains.sort(key=lambda c: (round(c[0][0], 5), round(c[0][1], 5), len(c)))
        for chain in chains:
            if len(chain) < 2:
                continue
            seg_km = round(haversine_km(chain), 1)
            records.append([cls, name, speed, open_date, seg_km, encode_polyline5(chain)])

    return {
        'updated': updated_date,
        'source': 'OpenStreetMap',
        'stats': {
            'segments': len(records),
            'corridors': len(named_corridors),
            'totalKm': round(sum(cls_km.values()), 1),
            'hsrKm': round(cls_km['HSR'], 1),
            'rrKm': round(cls_km['RR'], 1),
            'rKm': round(cls_km['R'], 1),
        },
        'lines': records,
    }


def load_overpass_elements(data):
    els = data.get('elements', [])
    way_rels = defaultdict(list)
    for el in els:
        if el.get('type') != 'relation':
            continue
        rt = el.get('tags', {})
        rn = rt.get('name:zh') or rt.get('name') or ''
        for member in el.get('members', []):
            if member.get('type') == 'way':
                way_rels[member['ref']].append((rn, rt))

    ways = []
    seen = set()
    for el in els:
        if el.get('type') != 'way':
            continue
        wid = el['id']
        if wid in seen:
            continue
        seen.add(wid)
        geom = el.get('geometry') or []
        coords = [(pt['lon'], pt['lat']) for pt in geom if 'lon' in pt and 'lat' in pt]
        ways.append((wid, el.get('tags', {}), coords))

    ts = (data.get('osm3s') or {}).get('timestamp_osm_base') or ''
    updated = ts[:10] if len(ts) >= 10 and ts[4] == '-' else datetime.now(timezone.utc).strftime('%Y-%m-%d')
    return ways, way_rels, updated


def fetch_overpass(url=OVERPASS_URL, timeout=150):
    req = urllib.request.Request(
        url,
        data=urllib.parse.urlencode({'data': OVERPASS_QUERY}).encode('utf-8'),
        headers={'User-Agent': 'RailLive-Construction-Extractor/1.0', 'Accept-Encoding': 'gzip'},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        if resp.headers.get('Content-Encoding') == 'gzip':
            raw = gzip.decompress(raw)
    return json.loads(raw.decode('utf-8'))


def extract_from_pbfs(pbfs):
    if osmium is None:
        raise RuntimeError('pyosmium is required for --pbfs (`pip install osmium`).')

    class RelScan(_BaseHandler):
        def __init__(self):
            super().__init__()
            self.way_rels = defaultdict(list)

        def relation(self, r):
            tags = {t.k: t.v for t in r.tags}
            if tags.get('type') != 'route' or tags.get('route') not in ('railway', 'tracks'):
                return
            rn = tags.get('name:zh') or tags.get('name') or ''
            for m in r.members:
                if m.type == 'w':
                    self.way_rels[m.ref].append((rn, tags))

    class WayScan(_BaseHandler):
        def __init__(self, seen):
            super().__init__()
            self.seen = seen
            self.ways = []

        def way(self, w):
            if w.id in self.seen:
                return
            tags = {t.k: t.v for t in w.tags}
            if not is_construction_rail_way(tags):
                return
            coords = [(n.location.lon, n.location.lat) for n in w.nodes if n.location.valid()]
            if len(coords) >= 2:
                self.seen.add(w.id)
                self.ways.append((w.id, tags, coords))

    way_rels = defaultdict(list)
    seen = set()
    ways = []
    for pbf in pbfs:
        rscan = RelScan()
        rscan.apply_file(str(pbf), locations=False)
        for wid, items in rscan.way_rels.items():
            way_rels[wid].extend(items)
        wscan = WayScan(seen)
        wscan.apply_file(str(pbf), locations=True, idx='flex_mem')
        ways.extend(wscan.ways)
    updated = datetime.now(timezone.utc).strftime('%Y-%m-%d')
    return ways, way_rels, updated


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument('--overpass-json', type=Path, help='Cached Overpass API JSON dump')
    src.add_argument('--fetch-overpass', action='store_true', help='Fetch fresh data from Overpass API')
    src.add_argument('--pbfs', nargs='+', type=Path, help='Local OSM .pbf files (requires pyosmium)')
    ap.add_argument('--output', '-o', type=Path, required=True, help='Output JSON path (e.g. web/data/construction-rail.json)')
    args = ap.parse_args()

    if args.overpass_json:
        raw = json.loads(args.overpass_json.read_text(encoding='utf-8'))
        ways, way_rels, updated = load_overpass_elements(raw)
    elif args.fetch_overpass:
        raw = fetch_overpass()
        ways, way_rels, updated = load_overpass_elements(raw)
    else:
        ways, way_rels, updated = extract_from_pbfs(args.pbfs)

    dataset = build_dataset(ways, way_rels, updated)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(dataset, ensure_ascii=False, separators=(',', ':'))
    args.output.write_text(text + '\n', encoding='utf-8')
    st = dataset['stats']
    print(
        f"[Construction Rail] Wrote {args.output} ({len(text) / 1024:.1f} KB): "
        f"{st['segments']:,} segments, {st['corridors']:,} named corridors, "
        f"{st['totalKm']:,.1f} track-km (HSR {st['hsrKm']:,.1f} / RR {st['rrKm']:,.1f} / R {st['rKm']:,.1f})",
        flush=True,
    )


if __name__ == '__main__':
    main()
