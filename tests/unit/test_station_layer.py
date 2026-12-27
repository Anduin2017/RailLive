"""Unit tests for the unified precise station GeoJSON layer and retired railway POI tiles."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'backend'))
sys.path.insert(0, str(ROOT / 'tools/snapshot'))

import build_basemap_tiles
import snapshot_layout
import station_symbols


class _FakeGraph:
    def __init__(self, pois, kid_for):
        self.pois = pois
        self.kid_for = kid_for

    def position(self, kid):
        poi = self.pois.get(kid)
        return poi['geom']['coordinates'] if poi else None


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


def _field_bytes(field_no, data):
    return _varint((field_no << 3) | 2) + _varint(len(data)) + data


def _field_varint(field_no, val):
    return _varint((field_no << 3) | 0) + _varint(val)


def _zigzag(n):
    return (n << 1) ^ (n >> 31)


def _make_mvt_point_layer(layer_name, features):
    keys = []
    vals = []
    key_idx = {}
    val_idx = {}

    def k_id(k):
        if k not in key_idx:
            key_idx[k] = len(keys)
            keys.append(k)
        return key_idx[k]

    def v_id(v):
        marker = (type(v), v)
        if marker not in val_idx:
            val_idx[marker] = len(vals)
            vals.append(v)
        return val_idx[marker]

    body = bytearray()
    body.extend(_field_bytes(1, layer_name.encode('utf-8')))
    for props, (px, py) in features:
        tags = bytearray()
        for k, v in props.items():
            tags.extend(_varint(k_id(k)))
            tags.extend(_varint(v_id(v)))
        geom = bytearray()
        geom.extend(_varint((1 << 3) | 1))
        geom.extend(_varint(_zigzag(px)))
        geom.extend(_varint(_zigzag(py)))
        feat = bytearray()
        feat.extend(_field_bytes(2, bytes(tags)))
        feat.extend(_field_varint(3, 1))
        feat.extend(_field_bytes(4, bytes(geom)))
        body.extend(_field_bytes(2, bytes(feat)))
    for k in keys:
        body.extend(_field_bytes(3, k.encode('utf-8')))
    for v in vals:
        if isinstance(v, int):
            body.extend(_field_bytes(4, _field_varint(4, v)))
        else:
            body.extend(_field_bytes(4, _field_bytes(1, str(v).encode('utf-8'))))
    body.extend(_field_varint(5, 4096))
    return _field_bytes(3, bytes(body))


class UnifiedStationLayerTest(unittest.TestCase):
    def test_split_style_retires_openmaptiles_and_wires_unified_stations_source(self):
        offline_style = {
            'version': 8,
            'sources': {
                'openmaptiles': {
                    'type': 'vector',
                    'tiles': ['/map/tiles/{z}/{x}/{y}.pbf'],
                    'minzoom': 1,
                    'maxzoom': 8,
                }
            },
            'layers': [
                {'id': 'background', 'type': 'background'},
                {'id': 'water', 'type': 'fill', 'source': 'openmaptiles', 'source-layer': 'water'},
                {'id': 'rail-legacy', 'type': 'line', 'source': 'openmaptiles', 'source-layer': 'rail'},
                {
                    'id': 'station-pax-245-LT',
                    'type': 'symbol',
                    'source': 'openmaptiles',
                    'source-layer': 'railpoi1',
                    'layout': {'icon-image': '{icon}', 'text-field': '{name:zh}'},
                },
                {
                    'id': 'station-pax-01-LT',
                    'type': 'symbol',
                    'source': 'openmaptiles',
                    'source-layer': 'railpoi0',
                    'layout': {'icon-image': '{icon}', 'text-field': '{name:zh}'},
                },
            ],
        }
        split = build_basemap_tiles.build_split_style(offline_style)
        self.assertNotIn('openmaptiles', split['sources'])
        self.assertEqual(
            split['sources']['stations'],
            {'type': 'geojson', 'data': '/map/station-symbols/stations.geojson'},
        )
        self.assertIn('scenery', split['sources'])
        self.assertIn('osm-rail', split['sources'])

        by_id = {layer['id']: layer for layer in split['layers']}
        self.assertEqual(by_id['water']['source'], 'scenery')
        self.assertNotIn('rail-legacy', by_id)
        for lid, minz in [
            ('station-pax-sub-LT', 9),
            ('station-pax-245-LT', 7),
            ('station-pax-mid-LT', 5),
            ('station-pax-01-LT', 3),
        ]:
            layer = by_id[lid]
            self.assertEqual(layer['source'], 'stations')
            self.assertNotIn('source-layer', layer)
            self.assertEqual(layer['minzoom'], minz)
            self.assertIn('filter', layer)
            self.assertEqual(layer['layout']['icon-image'], '')

        ids = [layer['id'] for layer in split['layers']]
        self.assertLess(ids.index('station-pax-sub-LT'), ids.index('station-pax-245-LT'))
        self.assertLess(ids.index('station-pax-245-LT'), ids.index('station-pax-mid-LT'))
        self.assertLess(ids.index('station-pax-mid-LT'), ids.index('station-pax-01-LT'))
        self.assertNotIn('railway', snapshot_layout.PUBLIC_MAP)

    def test_split_scenery_tile_strips_legacy_rail_and_poi_layers(self):
        tile = (
            _make_mvt_point_layer('water', [({'name': 'Pearl'}, (10, 10))])
            + _make_mvt_point_layer('railpoi0', [({'kid': 'k1', 'name:zh': '广州南'}, (20, 20))])
            + _make_mvt_point_layer('railpoi1', [({'kid': 'k2', 'name:zh': '顺德'}, (30, 30))])
        )
        scenery = build_basemap_tiles.split_scenery_tile(tile)
        self.assertIn(b'water', scenery)
        self.assertNotIn(b'railpoi0', scenery)
        self.assertNotIn(b'railpoi1', scenery)

    def test_build_stations_geojson_upgrades_coords_and_rescues_missing_active_stops(self):
        with tempfile.TemporaryDirectory() as tmp:
            tiles_z8 = Path(tmp) / '8'
            (tiles_z8 / '206').mkdir(parents=True)
            tile = _make_mvt_point_layer(
                'railpoi0',
                [({'kid': 'gzn_kid', 'name:zh': '广州南', 'type': 'S0', 'level': 7, 'anchor': 'R'}, (388, 232))],
            )
            (tiles_z8 / '206/110.pbf').write_bytes(tile)

            with closing(sqlite3.connect(':memory:')) as db:
                db.execute('CREATE TABLE stops (id TEXT, name TEXT, lon REAL, lat REAL)')
                db.execute('CREATE TABLE times (trip TEXT, station TEXT)')
                db.executemany(
                    'INSERT INTO stops VALUES (?, ?, ?, ?)',
                    [
                        ('IZQ', '广州南', 113.264038, 22.991414),
                        ('PYA', '番禺', 113.270213, 22.992464),
                        ('NEW', '新建城际', 113.30, 23.02),
                        ('IDL', '无车停靠站', 113.35, 23.05),
                    ],
                )
                db.executemany(
                    'INSERT INTO times VALUES (?, ?)',
                    [('T1', 'IZQ')] * 10 + [('T2', 'PYA')] * 155 + [('T3', 'NEW')] * 12,
                )

                graph = _FakeGraph(
                    pois={
                        'gzn_kid': {'geom': {'coordinates': [109.95479, 24.381405]}},
                        'pya_kid': {'geom': {'coordinates': [109.961203, 24.382597]}},
                    },
                    kid_for={'IZQ': 'gzn_kid', 'PYA': 'pya_kid'},
                )
                fc, stats = station_symbols.build_stations_geojson(graph, db, tiles_z8)
            self.assertEqual(fc['type'], 'FeatureCollection')
            self.assertEqual(stats['hubs'], 1)
            self.assertEqual(stats['rescued'], 2)
            self.assertEqual(stats['upgradedCoords'], 1)

            by_name = {f['properties']['name:zh']: f for f in fc['features']}
            # 广州南 keeps group=0 and upgrades to exact floating-point coordinates.
            self.assertEqual(by_name['广州南']['geometry']['coordinates'], [109.95479, 24.381405])
            self.assertEqual(by_name['广州南']['properties']['group'], 0)
            # 番禺 is rescued into group=2 with anchor placed east ('R'), away from 广州南.
            panyu = by_name['番禺']
            self.assertEqual(panyu['geometry']['coordinates'], [109.961203, 24.382597])
            self.assertEqual(panyu['properties']['kid'], 'pya_kid')
            self.assertEqual(panyu['properties']['group'], 2)
            self.assertEqual(panyu['properties']['type'], 'S2')
            self.assertEqual(panyu['properties']['level'], 350)
            self.assertEqual(panyu['properties']['anchor'], 'R')
            # GTFS-only active station falls back to projected coordinates and code as kid.
            self.assertIn('新建城际', by_name)
            self.assertEqual(by_name['新建城际']['properties']['kid'], 'NEW')
            # Inactive stop with 0 timetable calls is not added.
            self.assertNotIn('无车停靠站', by_name)


if __name__ == '__main__':
    unittest.main()
