"""Compile pure WGS-84 OSM railway geometries into a z=1..12 MVT v2.1 pyramid.

Applies `to_map_coordinates()` ONLY at tile-projection time so the upstream
WGS-84 archive remains unpolluted (clean path to future pure-WGS-84 basemaps
and track-level routing).
"""
import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
import gzip
import hashlib
import json
import lzma
import math
import os
from pathlib import Path
import shutil
import ssl
import struct
import time
import urllib.request

from shapely.geometry import LineString, MultiLineString, MultiPolygon, Polygon, box
from shapely.ops import linemerge

from index_rail_map import to_map_coordinates

ROOT = Path(__file__).resolve().parent
EXTENT = 4096
BUFFER = 128

SIMPLIFY_PX = {
    1: 4.0, 2: 3.5, 3: 3.0, 4: 2.5, 5: 2.0,
    6: 1.6, 7: 1.4, 8: 1.2,
    9: 1.0, 10: 0.8,
    11: 0.5, 12: 0.35,
}


def lonlat_to_merc_unit(lon, lat):
    lat = max(-85.05112878, min(85.05112878, lat))
    x = (lon + 180.0) / 360.0
    sin_lat = math.sin(math.radians(lat))
    y = 0.5 - math.log((1.0 + sin_lat) / (1.0 - sin_lat)) / (4.0 * math.pi)
    return x, y


def _varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _zigzag(n):
    return (n << 1) ^ (n >> 31)


def _field_varint(field_no, val):
    return _varint((field_no << 3) | 0) + _varint(val)


def _field_bytes(field_no, data):
    return _varint((field_no << 3) | 2) + _varint(len(data)) + data


def _encode_value(v):
    if isinstance(v, bool):
        return _field_varint(7, 1 if v else 0)
    if isinstance(v, int):
        return _field_varint(4, v) if v >= 0 else _field_varint(6, _zigzag(v))
    if isinstance(v, float):
        return _varint((3 << 3) | 1) + struct.pack('<d', v)
    return _field_bytes(1, str(v).encode('utf-8'))


def _encode_linestrings(lines):
    cmds = []
    cx = cy = 0
    for pts in lines:
        clean = []
        for x, y in pts:
            if not clean or (x != clean[-1][0] or y != clean[-1][1]):
                clean.append((x, y))
        if len(clean) < 2:
            continue
        x0, y0 = clean[0]
        cmds.append((1 & 0x7) | (1 << 3))
        cmds.append(_zigzag(x0 - cx))
        cmds.append(_zigzag(y0 - cy))
        cx, cy = x0, y0
        cmds.append((2 & 0x7) | ((len(clean) - 1) << 3))
        for x, y in clean[1:]:
            cmds.append(_zigzag(x - cx))
            cmds.append(_zigzag(y - cy))
            cx, cy = x, y
    return cmds


def _signed_area(ring):
    area = 0
    for (x1, y1), (x2, y2) in zip(ring, ring[1:]):
        area += x1 * y2 - x2 * y1
    return area


def _encode_polygons(polys):
    cmds = []
    cx = cy = 0
    for ring in polys:
        clean = []
        for x, y in ring:
            if not clean or (x != clean[-1][0] or y != clean[-1][1]):
                clean.append((x, y))
        if len(clean) >= 2 and clean[0] == clean[-1]:
            clean.pop()
        if len(clean) < 3:
            continue
        area = _signed_area(clean + [clean[0]])
        if area == 0:
            continue
        if area < 0:
            clean.reverse()
        x0, y0 = clean[0]
        cmds.append((1 & 0x7) | (1 << 3))
        cmds.append(_zigzag(x0 - cx))
        cmds.append(_zigzag(y0 - cy))
        cx, cy = x0, y0
        cmds.append((2 & 0x7) | ((len(clean) - 1) << 3))
        for x, y in clean[1:]:
            cmds.append(_zigzag(x - cx))
            cmds.append(_zigzag(y - cy))
            cx, cy = x, y
        cmds.append((7 & 0x7) | (1 << 3))
    return cmds


def _pack_uints(arr):
    buf = bytearray()
    for v in arr:
        buf.extend(_varint(v))
    return bytes(buf)


def encode_mvt_tile(layers_dict):
    tile_buf = bytearray()
    for layer_name, feats in layers_dict.items():
        if not feats:
            continue
        keys = []
        key_idx = {}
        vals = []
        val_idx = {}
        layer_buf = bytearray()
        layer_buf.extend(_field_varint(15, 2))
        layer_buf.extend(_field_bytes(1, layer_name.encode('utf-8')))
        layer_buf.extend(_field_varint(5, EXTENT))

        for gtype, gcmds, props in feats:
            if not gcmds:
                continue
            tags = []
            for k, v in props.items():
                if v == '' or v is None:
                    continue
                ki = key_idx.get(k)
                if ki is None:
                    ki = len(keys)
                    key_idx[k] = ki
                    keys.append(k)
                vk = (type(v).__name__, v)
                vi = val_idx.get(vk)
                if vi is None:
                    vi = len(vals)
                    val_idx[vk] = vi
                    vals.append(v)
                tags.append(ki)
                tags.append(vi)
            fbuf = bytearray()
            if tags:
                fbuf.extend(_field_bytes(2, _pack_uints(tags)))
            fbuf.extend(_field_varint(3, gtype))
            fbuf.extend(_field_bytes(4, _pack_uints(gcmds)))
            layer_buf.extend(_field_bytes(2, bytes(fbuf)))

        for k in keys:
            layer_buf.extend(_field_bytes(3, k.encode('utf-8')))
        for v in vals:
            layer_buf.extend(_field_bytes(4, _encode_value(v)))
        tile_buf.extend(_field_bytes(3, bytes(layer_buf)))
    return bytes(tile_buf)


def _extract_lines(geom):
    if geom.is_empty:
        return []
    if isinstance(geom, LineString):
        return [list(geom.coords)]
    if isinstance(geom, MultiLineString):
        return [list(g.coords) for g in geom.geoms if not g.is_empty]
    if hasattr(geom, 'geoms'):
        out = []
        for g in geom.geoms:
            out.extend(_extract_lines(g))
        return out
    return []


def _extract_polys(geom):
    if geom.is_empty:
        return []
    if isinstance(geom, Polygon):
        return [list(geom.exterior.coords)]
    if isinstance(geom, MultiPolygon):
        return [list(g.exterior.coords) for g in geom.geoms if not g.is_empty]
    if hasattr(geom, 'geoms'):
        out = []
        for g in geom.geoms:
            out.extend(_extract_polys(g))
        return out
    return []


def _build_tile(args):
    z, tx, ty, items, out_dir_str = args
    scale = (1 << z) * EXTENT
    ox = tx * EXTENT
    oy = ty * EXTENT
    clip_rect = box(-BUFFER, -BUFFER, EXTENT + BUFFER, EXTENT + BUFFER)
    tol = SIMPLIFY_PX.get(z, 0.5)

    by_layer = defaultdict(list)
    line_groups = defaultdict(list)

    for layer, is_poly, merc_pts, props in items:
        local = [(x * scale - ox, y * scale - oy) for x, y in merc_pts]
        if is_poly:
            if len(local) < 4:
                continue
            try:
                poly = Polygon(local)
                if not poly.is_valid:
                    poly = poly.buffer(0)
                clipped = poly.intersection(clip_rect)
            except Exception:
                continue
            rings = [
                [(int(round(px)), int(round(py))) for px, py in r]
                for r in _extract_polys(clipped)
            ]
            if rings:
                cmds = _encode_polygons(rings)
                if cmds:
                    by_layer[layer].append((3, cmds, props))
        else:
            if len(local) < 2:
                continue
            try:
                clipped = LineString(local).intersection(clip_rect)
            except Exception:
                continue
            parts = _extract_lines(clipped)
            if not parts:
                continue
            p = dict(props)
            if z <= 8:
                p.pop('brunnel', None)
                p.pop('service', None)
                p.pop('speed', None)
                if z <= 5:
                    p.pop('lines', None)
            pkey = (layer, tuple(sorted(p.items())))
            for pts in parts:
                if len(pts) >= 2:
                    line_groups[pkey].append(LineString(pts))

    for (layer, pitems), segs in line_groups.items():
        props = dict(pitems)
        merged = linemerge(segs) if len(segs) > 1 else segs[0]
        int_lines = []
        for pts in _extract_lines(merged):
            if len(pts) < 2:
                continue
            if tol > 0 and len(pts) > 2:
                pts = list(LineString(pts).simplify(tol, preserve_topology=False).coords)
            int_lines.append([(int(round(px)), int(round(py))) for px, py in pts])
        if int_lines:
            cmds = _encode_linestrings(int_lines)
            if cmds:
                by_layer[layer].append((2, cmds, props))

    raw = encode_mvt_tile(by_layer)
    if not raw:
        return (z, 0)
    out_path = Path(out_dir_str) / str(z) / str(tx) / f'{ty}.pbf'
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(raw)
    return (z, len(raw))


def _iter_features(archive_path: Path):
    name = str(archive_path)
    if name.endswith('.xz'):
        opener = lambda p: lzma.open(p, 'rt', encoding='utf-8')
    elif name.endswith('.gz'):
        opener = lambda p: gzip.open(p, 'rt', encoding='utf-8')
    else:
        opener = lambda p: p.open('r', encoding='utf-8')

    with opener(archive_path) as f:
        for line in f:
            rec = json.loads(line)
            if isinstance(rec, list):
                # Compact delta-encoded microdegree format: [layer, is_poly, minzoom, props, deltas]
                layer, is_poly, minzoom, props, deltas = rec
                coords = []
                px = py = 0
                for i in range(0, len(deltas), 2):
                    px += deltas[i]
                    py += deltas[i + 1]
                    coords.append((px / 1_000_000.0, py / 1_000_000.0))
                yield layer, bool(is_poly), minzoom, props, coords
            else:
                yield (
                    rec['layer'],
                    rec['geom_type'] == 'Polygon',
                    rec['minzoom'],
                    rec['props'],
                    rec['coords'],
                )


def resolve_osm_archive(manifest_path: Path, cache_dir: Path, source_data_dir: Path | None = None) -> Path:
    """Locate the pure WGS-84 OSM rail archive via env override, local cache, or manifest URL."""
    env_override = os.environ.get('RAILLIVE_OSM_RAIL_PATH', '').strip()
    if env_override:
        p = Path(env_override).expanduser().resolve()
        if not p.is_file():
            raise FileNotFoundError(f'RAILLIVE_OSM_RAIL_PATH not found: {p}')
        return p

    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    filename = manifest['filename']
    expected_sha = manifest.get('sha256', '').lower()

    candidates = []
    if source_data_dir is not None:
        candidates.append(source_data_dir / filename)
    candidates.append(cache_dir / filename)

    for cand in candidates:
        if cand.is_file():
            if expected_sha:
                with cand.open('rb') as f:
                    actual = hashlib.file_digest(f, 'sha256').hexdigest()
                if actual != expected_sha:
                    if os.environ.get('RAILLIVE_OSM_ALLOW_UNPINNED') == '1':
                        print(f'[OSM Tiles] Using freshly extracted unpinned archive {cand.name} (sha256={actual[:12]}...)', flush=True)
                        return cand
                    raise ValueError(f'SHA-256 mismatch for {cand}: expected {expected_sha}, got {actual}')
            return cand

    url = manifest.get('url', '')
    if not url:
        raise FileNotFoundError(f'Missing OSM rail archive {filename} in {cache_dir} and no URL configured')
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_dir / filename
    tmp = cache_dir / (filename + '.tmp')
    print(f'[OSM Tiles] Downloading {url} -> {target}...', flush=True)
    req = urllib.request.Request(url, headers={'User-Agent': 'RailLive-Builder/1.0'})
    with urllib.request.urlopen(req, context=ssl.create_default_context(), timeout=180) as resp, tmp.open('wb') as out:
        shutil.copyfileobj(resp, out)
    with tmp.open('rb') as f:
        actual = hashlib.file_digest(f, 'sha256').hexdigest()
    if expected_sha and actual != expected_sha:
        tmp.unlink(missing_ok=True)
        raise ValueError(f'Downloaded {url} failed SHA-256 check: expected {expected_sha}, got {actual}')
    tmp.replace(target)
    return target


def compile_tiles(archive_path: Path, out_dir: Path, minzoom=1, maxzoom=12, jobs=None, wgs84=False):
    t0 = time.time()
    workers = jobs or min(12, os.cpu_count() or 4)
    print(f'[OSM Tiles] Loading {archive_path.name} (project={"WGS-84" if wgs84 else "to_map_coordinates"}, jobs={workers})...', flush=True)
    features = []
    for layer, is_poly, minz, props, coords in _iter_features(archive_path):
        if wgs84:
            merc = [lonlat_to_merc_unit(x, y) for x, y in coords]
        else:
            merc = [lonlat_to_merc_unit(*to_map_coordinates(x, y)) for x, y in coords]
        xs = [p[0] for p in merc]
        ys = [p[1] for p in merc]
        features.append((layer, is_poly, merc, props, minz, (min(xs), min(ys), max(xs), max(ys))))
    print(f'[OSM Tiles] Loaded & projected {len(features):,} features in {time.time()-t0:.1f}s', flush=True)

    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    total_tiles = 0
    total_bytes = 0
    for z in range(minzoom, maxzoom + 1):
        zt0 = time.time()
        n = 1 << z
        pad = BUFFER / (EXTENT * n)
        buckets = defaultdict(list)
        for layer, is_poly, merc, props, minz, (x0, y0, x1, y1) in features:
            if z < minz:
                continue
            tx0 = max(0, int(math.floor((x0 - pad) * n)))
            tx1 = min(n - 1, int(math.floor((x1 + pad) * n)))
            ty0 = max(0, int(math.floor((y0 - pad) * n)))
            ty1 = min(n - 1, int(math.floor((y1 + pad) * n)))
            item = (layer, is_poly, merc, props)
            for tx in range(tx0, tx1 + 1):
                for ty in range(ty0, ty1 + 1):
                    buckets[(tx, ty)].append(item)

        tasks = [(z, tx, ty, items, str(out_dir)) for (tx, ty), items in buckets.items()]
        z_tiles = 0
        z_bytes = 0
        z_max = 0
        with ProcessPoolExecutor(max_workers=workers) as ex:
            for _, sz in ex.map(_build_tile, tasks, chunksize=max(1, len(tasks) // (workers * 4))):
                if sz > 0:
                    z_tiles += 1
                    z_bytes += sz
                    if sz > z_max:
                        z_max = sz
        total_tiles += z_tiles
        total_bytes += z_bytes
        avg_kb = (z_bytes / z_tiles / 1024) if z_tiles else 0
        print(f'  z={z:2d}: tiles={z_tiles:5,d} | total={z_bytes/1e6:6.2f} MB | avg={avg_kb:5.1f} KB | max={z_max/1024:6.1f} KB ({time.time()-zt0:.1f}s)', flush=True)

    print(f'[OSM Tiles] DONE in {time.time()-t0:.1f}s: {total_tiles:,} tiles, {total_bytes/1e6:.2f} MB', flush=True)
    return total_tiles, total_bytes


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--archive', type=Path, help='Explicit pure WGS-84 archive path')
    ap.add_argument('--manifest', type=Path, default=ROOT / 'data/osm-rail.json')
    ap.add_argument('--cache', type=Path, default=Path(os.environ.get('RAILLIVE_OSM_CACHE_DIR', str(ROOT / 'data'))))
    ap.add_argument('--output', type=Path, default=ROOT / 'map/osm-rail')
    ap.add_argument('--minzoom', type=int, default=1)
    ap.add_argument('--maxzoom', type=int, default=12)
    ap.add_argument('--jobs', type=int, default=None)
    ap.add_argument('--wgs84', action='store_true', help='Skip to_map_coordinates (future pure WGS-84 Route B)')
    args = ap.parse_args()

    archive = args.archive or resolve_osm_archive(args.manifest, args.cache, ROOT / 'data')
    compile_tiles(archive, args.output, args.minzoom, args.maxzoom, args.jobs, args.wgs84)


if __name__ == '__main__':
    main()
