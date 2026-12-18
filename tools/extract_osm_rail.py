#!/usr/bin/env python3
"""
Extract pure WGS-84 railway geometries from OSM PBF files into a compact,
lossless (1e-6 deg microdegree delta-encoded) LZMA NDJSON archive.

Strictly preserves pure WGS-84 coordinates (zero basemap projection baked in)
so the intermediate dataset stays reusable for future pure-WGS-84 basemaps
and OSM track-level routing.
"""
import argparse
import collections
import gzip
import hashlib
import json
import lzma
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

try:
    import osmium
except ImportError:  # Allow importing pure-Python helpers (e.g. unit tests) without pyosmium installed.
    osmium = None

_BaseHandler = osmium.SimpleHandler if osmium is not None else object

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
from index_rail_map import fields  # noqa: E402

SPEED_RE = re.compile(r'(\d{2,3})')
CJK_RE = re.compile(r'[\u4e00-\u9fff]')
HEX_COLOR_RE = re.compile(r'^#[0-9a-fA-F]{3,6}$')
DIRECTION_SUFFIX_RE = re.compile(
    r'\s*[（(]?(上行|下行|左线|右线|正线|上行线|下行线|南下|北上|南向|北向|東行|西行|东行|西行)[）)]?$'
)

ALLOWED_RAILWAY = {'rail', 'subway', 'platform'}


def load_canonical_names(tiles_dir: Path):
    """Read curated clickable line names and HSR line set from baseline z=8 tiles."""
    all_names = set()
    hsr_names = set()
    z8 = tiles_dir / '8'
    if not z8.is_dir():
        return all_names, hsr_names
    for p in z8.glob('*/*.pbf'):
        for tag, data in fields(p.read_bytes()):
            if tag != 3:
                continue
            layer = collections.defaultdict(list)
            for k, v in fields(data):
                layer[k].append(v)
            if layer[1][0] != b'rail':
                continue
            keys = layer[3]
            vals = [
                next((v for k, v in fields(b) if k == 1), b'').decode('utf-8', 'ignore')
                for b in layer[4]
            ]
            nk = keys.index(b'name:zh') if b'name:zh' in keys else None
            tyk = keys.index(b'type') if b'type' in keys else None
            if nk is None:
                continue
            for feat in layer[2]:
                fl = collections.defaultdict(list)
                for k, v in fields(feat):
                    fl[k].append(v)
                if not fl[2]:
                    continue
                tags_raw = fl[2][0]
                pos = 0
                tnums = []
                while pos < len(tags_raw):
                    shift = 0
                    val = 0
                    while True:
                        b = tags_raw[pos]
                        pos += 1
                        val |= (b & 0x7F) << shift
                        if not (b & 0x80):
                            break
                        shift += 7
                    tnums.append(val)
                props = {tnums[i]: tnums[i + 1] for i in range(0, len(tnums) - 1, 2)}
                nm = vals[props[nk]] if nk in props else ''
                if not nm:
                    continue
                all_names.add(nm)
                if tyk is not None and tyk in props and vals[props[tyk]] in ('HSR', 'HSR2'):
                    hsr_names.add(nm)
    return all_names, hsr_names


def parse_speed(tags):
    for key in ('maxspeed', 'maxspeed:forward', 'maxspeed:backward'):
        v = tags.get(key)
        if v:
            m = SPEED_RE.search(v)
            if m:
                spd = int(m.group(1))
                if 20 <= spd <= 450:
                    return spd
    return 0


def clean_line_name(name):
    if not name:
        return ''
    s = name.strip()
    while True:
        nxt = DIRECTION_SUFFIX_RE.sub('', s).strip()
        if nxt == s:
            break
        s = nxt
    return s


def canonicalize_name(name, canonical_set):
    if not name or not canonical_set:
        return ''
    if name in canonical_set:
        return name
    variants = []
    for old, new in (
        ('高速铁路', '高速线'),
        ('高铁', '高速线'),
        ('城际铁路', '城际线'),
        ('城际高铁', '城际线'),
        ('客运专线', '客专线'),
        ('客专', '客专线'),
        ('铁路', '线'),
    ):
        if name.endswith(old):
            variants.append(name[:-len(old)] + new)
    if not name.endswith('线'):
        variants.append(name + '线')
        variants.append(name + '高速线')
    stripped = re.sub(r'[（(][^）)]*[）)]$', '', name).strip()
    if stripped and stripped != name:
        variants.append(stripped)
        for old, new in (('高速铁路', '高速线'), ('高铁', '高速线'), ('铁路', '线')):
            if stripped.endswith(old):
                variants.append(stripped[:-len(old)] + new)
    for v in variants:
        if v in canonical_set:
            return v
    return ''


def pick_primary_name(way_tags, rel_infos, canonical_set):
    candidates = []
    seen_lines = []
    seen_set = set()

    def add_line(nm):
        if nm and nm not in seen_set and CJK_RE.search(nm):
            seen_set.add(nm)
            seen_lines.append(nm)

    wname = clean_line_name(way_tags.get('name:zh') or way_tags.get('name') or '')
    if wname and CJK_RE.search(wname):
        wcan = canonicalize_name(wname, canonical_set)
        if wcan:
            candidates.append((0, len(wcan), wcan))
            add_line(wcan)
        else:
            is_line = any(k in wname for k in ('线', '高铁', '铁路', '城际', '客专', '联络', '線', '高鐵', '鐵路'))
            candidates.append((2 if is_line else 4, len(wname), wname))
            add_line(wname)

    for rname, is_hsr, is_main, _ in rel_infos:
        cn = clean_line_name(rname)
        if not cn or not CJK_RE.search(cn):
            continue
        rcan = canonicalize_name(cn, canonical_set)
        if rcan:
            add_line(rcan)
            candidates.append((0 if (is_hsr or is_main) else 1, len(rcan), rcan))
        else:
            add_line(cn)
            candidates.append((3 if (is_hsr or is_main) else 5, len(cn), cn))

    primary = sorted(candidates)[0][2] if candidates else ''
    return primary, '|'.join(seen_lines[:8])


class RelationScanner(_BaseHandler):
    def __init__(self, canonical_set, hsr_set):
        super().__init__()
        self.canonical_set = canonical_set
        self.hsr_set = hsr_set
        self.way_rels = defaultdict(list)
        self.subway_rels = {}
        self.rel_count = 0

    def relation(self, r):
        tags = r.tags
        if tags.get('type') != 'route':
            return
        route = tags.get('route', '')
        if route not in ('railway', 'tracks', 'subway'):
            return
        if any(k in tags for k in ('construction', 'proposed', 'abandoned', 'disused')):
            return
        name = tags.get('name:zh') or tags.get('name') or ''
        if route == 'subway':
            colour = (tags.get('colour') or tags.get('color') or '').strip()
            if name or colour:
                cname = clean_line_name(name)
                for m in r.members:
                    if m.type == 'w' and m.ref not in self.subway_rels:
                        self.subway_rels[m.ref] = (cname, colour)
            return
        if not name:
            return
        way_ids = [m.ref for m in r.members if m.type == 'w']
        if not way_ids:
            return
        cname = clean_line_name(name)
        canon = canonicalize_name(cname, self.canonical_set)
        usage = tags.get('usage', '')
        operator = tags.get('operator', '') + tags.get('operator:zh', '')
        is_hsr = (
            tags.get('highspeed') == 'yes'
            or parse_speed(tags) >= 200
            or (canon in self.hsr_set)
            or any(k in cname for k in ('高速', '高铁', '客专', '城际', '高鐵'))
        )
        is_main = (
            is_hsr
            or usage == 'main'
            or (bool(canon) and usage not in ('branch', 'industrial', 'tourism', 'military'))
            or (
                len(way_ids) >= 25
                and usage not in ('branch', 'industrial', 'tourism', 'military')
                and any(k in (operator + cname) for k in ('中国铁路', '国铁', '铁路', '鐵路', '线', '線'))
            )
        )
        self.rel_count += 1
        rel_len = len(way_ids)
        for wid in way_ids:
            self.way_rels[wid].append((cname, is_hsr, is_main, rel_len))


class RailExtractor(_BaseHandler):
    def __init__(self, way_rels, subway_rels, canonical_set, hsr_set, seen_ids, out_fp):
        super().__init__()
        self.way_rels = way_rels
        self.subway_rels = subway_rels
        self.canonical_set = canonical_set
        self.hsr_set = hsr_set
        self.seen_ids = seen_ids
        self.out_fp = out_fp
        self.stats = Counter()

    def _emit(self, layer, is_poly, minzoom, props, coords):
        d = []
        px = py = 0
        for x, y in coords:
            ix, iy = round(x * 1_000_000), round(y * 1_000_000)
            d.append(ix - px)
            d.append(iy - py)
            px, py = ix, iy
        clean_props = {k: v for k, v in props.items() if v != '' and v is not None}
        if clean_props.get('name') == clean_props.get('name:zh'):
            clean_props.pop('name', None)
        rec = [layer, 1 if is_poly else 0, minzoom, clean_props, d]
        self.out_fp.write(json.dumps(rec, ensure_ascii=False, separators=(',', ':')) + '\n')

    def way(self, w):
        tags = w.tags
        rw = tags.get('railway')
        if rw not in ALLOWED_RAILWAY:
            return
        if tags.get('state') in ('proposed', 'construction', 'abandoned', 'disused'):
            self.stats['rejected_state'] += 1
            return
        if w.id in self.seen_ids:
            return

        coords = [(n.location.lon, n.location.lat) for n in w.nodes if n.location.valid()]
        if len(coords) < 2:
            return

        if rw == 'platform':
            if len(coords) < 4 or coords[0] != coords[-1]:
                return
            layer_tag = tags.get('layer', '')
            if (
                tags.get('subway') == 'yes'
                or tags.get('station') == 'subway'
                or tags.get('tunnel') not in (None, '', 'no')
                or (layer_tag.lstrip('-').isdigit() and int(layer_tag) < 0)
            ):
                return
            self.seen_ids.add(w.id)
            self._emit('platform', True, 12, {'name': clean_line_name(tags.get('name:zh') or tags.get('name') or '')}, coords)
            self.stats['platform'] += 1
            return

        if rw == 'subway':
            if tags.get('service') in ('yard', 'siding'):
                return
            r_name, r_colour = self.subway_rels.get(w.id, ('', ''))
            name = clean_line_name(tags.get('name:zh') or tags.get('name') or '') or r_name
            colour = (tags.get('colour') or tags.get('color') or r_colour or '#7b8ea8').strip()
            if not HEX_COLOR_RE.match(colour):
                colour = '#7b8ea8'
            brunnel = 'tunnel' if tags.get('tunnel') not in (None, '', 'no') else (
                'bridge' if tags.get('bridge') not in (None, '', 'no') else ''
            )
            self.seen_ids.add(w.id)
            self._emit('subway', False, 9, {'name:zh': name, 'colour': colour, 'brunnel': brunnel}, coords)
            self.stats['subway'] += 1
            return

        rel_infos = self.way_rels.get(w.id, ())
        primary_name, all_lines = pick_primary_name(tags, rel_infos, self.canonical_set)
        speed = parse_speed(tags)
        service = tags.get('service', '')
        usage = tags.get('usage', '')
        rel_hsr = any(r[1] for r in rel_infos)
        rel_main = any(r[2] for r in rel_infos)
        in_canonical = primary_name in self.canonical_set
        in_hsr_catalog = primary_name in self.hsr_set
        is_hsr_named = in_hsr_catalog or any(k in primary_name for k in ('高速', '高铁', '客专', '城际', '高鐵'))
        is_hsr = (
            tags.get('highspeed') == 'yes'
            or speed >= 200
            or in_hsr_catalog
            or (rel_hsr and not service and (speed == 0 or speed >= 120))
            or (not service and is_hsr_named and (speed == 0 or speed >= 120))
        )

        if service in ('siding', 'yard', 'crossover', 'spur') or usage in ('industrial', 'military', 'tourism'):
            cls = 'YARD'
            minzoom = 11
            trunk = 0
        elif is_hsr:
            if (
                speed >= 250
                or in_hsr_catalog
                or (tags.get('highspeed') == 'yes' and is_hsr_named)
                or (is_hsr_named and (speed == 0 or speed >= 80))
            ):
                cls = 'HSR'
            else:
                cls = 'RR'
            minzoom = 1
            trunk = 1
        elif usage == 'main' or (usage != 'branch' and (rel_main or in_canonical)):
            cls = 'R'
            minzoom = 1
            trunk = 1
        elif usage == 'branch':
            cls = 'R2'
            minzoom = 6
            trunk = 0
        else:
            cls = 'R2' if primary_name else 'MINOR'
            minzoom = 8 if primary_name else 10
            trunk = 0

        brunnel = ''
        if tags.get('tunnel') not in (None, '', 'no'):
            brunnel = 'tunnel'
        elif tags.get('bridge') not in (None, '', 'no'):
            brunnel = 'bridge'

        props = {
            'type': cls,
            'trunk': '1' if trunk else '0',
            'brunnel': brunnel,
            'name:zh': primary_name,
        }
        if all_lines and all_lines != primary_name:
            props['lines'] = all_lines
        if service:
            props['service'] = service
        if speed:
            props['speed'] = speed

        self.seen_ids.add(w.id)
        self._emit('rail', False, minzoom, props, coords)
        self.stats[f'rail:{cls}'] += 1
        if in_canonical:
            self.stats['canonical_matched'] += 1
        if brunnel:
            self.stats[f'brunnel:{brunnel}'] += 1


def extract_pbfs(pbfs, output: Path, tiles_dir: Path):
    if osmium is None:
        raise RuntimeError('pyosmium is required to extract OSM PBF files (`pip install osmium`).')
    canonical_set, hsr_set = load_canonical_names(tiles_dir)
    print(f'[OSM Extract] Loaded {len(canonical_set):,} canonical line names ({len(hsr_set):,} HSR)', flush=True)

    output.parent.mkdir(parents=True, exist_ok=True)
    if str(output).endswith('.xz'):
        opener = lambda p: lzma.open(p, 'wt', encoding='utf-8', preset=6)
    elif str(output).endswith('.gz'):
        opener = lambda p: gzip.open(p, 'wt', encoding='utf-8', compresslevel=6)
    else:
        opener = lambda p: p.open('w', encoding='utf-8')

    seen_ids = set()
    total_stats = Counter()
    t0 = time.time()
    with opener(output) as out_fp:
        for pbf in pbfs:
            tp = time.time()
            print(f'[OSM Extract] Scanning relations in {pbf.name}...', flush=True)
            rscan = RelationScanner(canonical_set, hsr_set)
            rscan.apply_file(str(pbf), locations=False)
            print(f'  relations: {rscan.rel_count:,} rail ({len(rscan.way_rels):,} ways), {len(rscan.subway_rels):,} subway ways ({time.time()-tp:.1f}s)', flush=True)
            ext = RailExtractor(rscan.way_rels, rscan.subway_rels, canonical_set, hsr_set, seen_ids, out_fp)
            ext.apply_file(str(pbf), locations=True, idx='flex_mem')
            total_stats.update(ext.stats)
            print(f'  extracted {pbf.name} in {time.time()-tp:.1f}s (running unique ways: {len(seen_ids):,})', flush=True)

    with output.open('rb') as f:
        digest = hashlib.file_digest(f, 'sha256').hexdigest()
    print(f'[OSM Extract] DONE in {time.time()-t0:.1f}s -> {output} ({output.stat().st_size/1e6:.2f} MB, {len(seen_ids):,} features, sha256={digest})', flush=True)
    print(f'[OSM Extract] Stats: {dict(sorted(total_stats.items()))}', flush=True)
    return len(seen_ids), digest


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('pbfs', nargs='+', type=Path, help='One or more OSM .pbf files (e.g. china + taiwan)')
    ap.add_argument('--output', '-o', type=Path, required=True, help='Output .ndjson.xz / .ndjson.gz / .ndjson')
    ap.add_argument('--tiles', type=Path, default=ROOT / 'inputs/raw/map/tiles', help='Baseline z=8 tiles for canonical line names')
    args = ap.parse_args()
    extract_pbfs(args.pbfs, args.output, args.tiles)


if __name__ == '__main__':
    main()
