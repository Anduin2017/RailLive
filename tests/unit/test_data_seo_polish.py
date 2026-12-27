"""Unit tests for PR A: geographic station linking, SEO accuracy/dark theme, axis fallback, and line catalog cleanup."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'backend'))
sys.path.insert(0, str(ROOT / 'tools/snapshot'))

import catalog
import index_rail_map as irm
import railway_graph
import station_symbols
import train_classes


def _make_poi(name, coord, tele_code=None):
    view = {'name': name}
    if tele_code is not None:
        view['tele_code'] = tele_code
    return {
        'name': name,
        'featureType': '火车站',
        'geom': {'type': 'Point', 'coordinates': list(coord)},
        'exd': [{'view': 'station', 'data': view}],
    }


def _offset_lon(lon, lat, meters_east):
    return lon + meters_east / (111320.0 * abs(__import__('math').cos(__import__('math').radians(lat))))


class DataSeoPolishUnitTest(unittest.TestCase):
    def test_railway_graph_links_legacy_code_yard_offset_and_foreign_homonym(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute('CREATE TABLE stops (id TEXT, name TEXT, lon REAL, lat REAL)')
            db.execute('CREATE TABLE station_aliases (alias TEXT, station TEXT)')
            db.execute('CREATE TABLE line_stations (line TEXT, position INTEGER, name TEXT, code TEXT, mileage TEXT)')

            # 1. Renamed telegraph code (辽宁朝阳 VET vs CNRail old VBT), ~170 m apart
            lon1, lat1 = 120.403845, 41.597996
            p1 = irm.to_map_coordinates(_offset_lon(lon1, lat1, 170), lat1)
            # 2. Yard offset > 0.2 km (马鞍山南 MNU, no tele_code), ~600 m apart
            lon2, lat2 = 118.498611, 31.599371
            p2 = irm.to_map_coordinates(_offset_lon(lon2, lat2, 600), lat2)
            # 3. Same Chinese name in another country (海阳 KYK in Shandong vs Vietnam > 2000 km away)
            lon3, lat3 = 121.175398, 36.716893
            p3_cn = irm.to_map_coordinates(_offset_lon(lon3, lat3, 80), lat3)
            p3_vn = irm.to_map_coordinates(106.32, 20.94)
            # 4. Ambiguous local pair (two same-name POIs within 3 km) must NOT link
            lon4, lat4 = 116.40, 39.90
            p4_a = irm.to_map_coordinates(_offset_lon(lon4, lat4, 150), lat4)
            p4_b = irm.to_map_coordinates(_offset_lon(lon4, lat4, 3000), lat4)

            db.executemany(
                'INSERT INTO stops VALUES (?, ?, ?, ?)',
                [
                    ('VET', '辽宁朝阳', lon1, lat1),
                    ('MNU', '马鞍山南', lon2, lat2),
                    ('KYK', '海阳', lon3, lat3),
                    ('AMB', '歧义站', lon4, lat4),
                ],
            )

            doc = {
                'poi': {
                    'kid_lncy': _make_poi('辽宁朝阳', p1, tele_code='VBT'),
                    'kid_masn': _make_poi('马鞍山南', p2),
                    'kid_hy_cn': _make_poi('海阳', p3_cn),
                    'kid_hy_vn': _make_poi('海阳', p3_vn),
                    'kid_amb_a': _make_poi('歧义站', p4_a),
                    'kid_amb_b': _make_poi('歧义站', p4_b),
                },
                'feature': {},
                'coordinateQuality': {
                    'VET': 'reference',
                    'MNU': 'reference',
                    'KYK': 'reference',
                    'AMB': 'reference',
                },
            }
            graph = railway_graph.RailwayGraph(doc, db, {})
        self.assertEqual(graph.kid_for.get('VET'), 'kid_lncy')
        self.assertEqual(graph.kid_for.get('MNU'), 'kid_masn')
        self.assertEqual(graph.kid_for.get('KYK'), 'kid_hy_cn')
        self.assertNotIn('AMB', graph.kid_for)
        searchable_ids = {item['id'] for item in graph.searchable}
        self.assertNotIn('kid_lncy', searchable_ids)
        self.assertNotIn('kid_masn', searchable_ids)
        self.assertNotIn('kid_hy_cn', searchable_ids)
        self.assertIn('kid_hy_vn', searchable_ids)

    def test_catalog_lines_default_sort_and_ambiguous_map_dedup(self):
        self.assertEqual(catalog.DEFAULT_SORT['lines'], 'stations')
        with closing(sqlite3.connect(':memory:')) as db:
            db.row_factory = sqlite3.Row
            db.execute('CREATE TABLE line_stations (line TEXT, position INTEGER, name TEXT, code TEXT, mileage TEXT)')

            class _FakeGraph:
                metro_names = set()
                map_candidates = {'京港高速线': ['eid1', 'eid2'], '跨段线': ['eid3', 'eid4']}
                map_links = {}
                title = {'eid1': '京港高速线'}
                eid_for = {'京港高速线': 'eid1'}
                line_names = {'eid1': {'京港高速线'}}
                features = {
                    'eid1': {
                        'name': '京港高速线',
                        'railtype': '高速铁路',
                        'stations': [{'name': '雄安', 'mileage': '0 km'}, {'name': '合肥北城', 'mileage': '930 km'}],
                    }
                }

            rows = list(catalog.line_rows(db, {}, {}, {'京港高速线', '跨段线'}, lambda *_: None, _FakeGraph()))
        names = [r['name'] for r in rows]
        self.assertEqual(names.count('京港高速线'), 1, f'Duplicate canonical/map line emitted: {rows}')
        self.assertIn('跨段线', names)
        self.assertEqual(next(r['id'] for r in rows if r['name'] == '跨段线'), 'map:跨段线')

    def test_station_symbols_axis_falls_back_to_adjacent_reference_bearing(self):
        # Verify the reference-bearing fallback directly when no z=8 rail tile covers a terminus.
        class _FakeGraph:
            pois = {'k1': {}, 'k2': {}}
            positions_for = {'k1': [('e1', 0)], 'k2': [('e1', 1)]}
            line_names = {'e1': {'青烟直通线'}}
            features = {'e1': {'stations': [{'kid': 'k1'}, {'kid': 'k2'}]}}

            def position(self, kid):
                return [118.20, 39.11] if kid == 'k1' else [118.10, 39.18]

        orig_root = station_symbols.ROOT
        try:
            import tempfile
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                (tmp_path / 'map/tiles/8').mkdir(parents=True)
                (tmp_path / 'map/rail-detail.geojson').write_text('{"type":"FeatureCollection","features":[]}')
                station_symbols.ROOT = tmp_path
                axes = station_symbols.build_axes(_FakeGraph())
        finally:
            station_symbols.ROOT = orig_root

        self.assertIn('k1', axes)
        self.assertIn('k2', axes)
        # Track goes NW-SE (~125-145 deg), definitely not missing!
        self.assertTrue(110 <= axes['k1'] <= 155, axes)

    def test_seo_hsr_train_epoch_classification(self):
        # Dec 28 T/K are HSR EMU; pre-Dec 28 Nov T/K remain conventional.
        self.assertTrue(train_classes.is_emu_train_number('G8', '20261102'))
        self.assertTrue(train_classes.is_emu_train_number('T3288', '20261228'))
        self.assertTrue(train_classes.is_emu_train_number('K7933', '20261228'))
        self.assertFalse(train_classes.is_emu_train_number('T109', '20261102'))
        self.assertFalse(train_classes.is_emu_train_number('K5131', '20261102'))
        self.assertFalse(train_classes.is_emu_train_number('Z16', '20261228'))


if __name__ == '__main__':
    unittest.main()
