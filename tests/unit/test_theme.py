"""Unit tests for the Dark Theme manager, map paint palette, and SEO dark stylesheet."""
import json
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[2]


class DarkThemeUnitTest(unittest.TestCase):
    def test_theme_resolution_and_lossless_map_toggle_in_node(self):
        node_code = r"""
const theme = require(process.argv[1]);
const assert = require('node:assert/strict');

assert.equal(theme.resolveTheme('auto', false), 'light');
assert.equal(theme.resolveTheme('auto', true), 'dark');
assert.equal(theme.resolveTheme('dark', false), 'dark');
assert.equal(theme.resolveTheme('light', true), 'light');

// Verify applyToStyle + lossless Dark -> Light -> Dark roundtrip on a fake Mapbox map.
const style = {
  layers: [
    {id: 'background', paint: {'background-color': '#f8f4f0'}},
    {id: 'ocean', paint: {'fill-color': '#bfd9f2'}},
    {id: 'osm_rail_hsr_surface', paint: {'line-color': '#e62e00'}},
    {id: 'station-pax-01-LT-name', paint: {'text-color': '#001027', 'text-halo-color': 'hsla(0,0%,100%,0.75)'}},
    {id: 'region-label', paint: {'text-color': '#17343a', 'text-halo-color': 'white'}},
  ],
};
const layerMap = new Map(style.layers.map(l => [l.id, l]));
const fakeMap = {
  getLayer: id => layerMap.get(id),
  getPaintProperty: (id, prop) => layerMap.get(id)?.paint?.[prop],
  setPaintProperty: (id, prop, val) => {
    const l = layerMap.get(id);
    if (!l.paint) l.paint = {};
    l.paint[prop] = val;
  },
};

theme.setPreference('dark', false);
assert.equal(theme.isDark(), true);
theme.applyToStyle(style);
assert.equal(layerMap.get('background').paint['background-color'], '#0d131a');
assert.equal(layerMap.get('ocean').paint['fill-color'], '#08111d');
assert.equal(layerMap.get('osm_rail_hsr_surface').paint['line-color'], '#ff4d2e');

theme.applyToMap(fakeMap);
assert.equal(layerMap.get('region-label').paint['text-color'], '#e6f0f8');

theme.setPreference('light', false);
assert.equal(theme.isDark(), false);
assert.equal(layerMap.get('background').paint['background-color'], '#f8f4f0');
assert.equal(layerMap.get('ocean').paint['fill-color'], '#bfd9f2');
assert.equal(layerMap.get('osm_rail_hsr_surface').paint['line-color'], '#e62e00');
assert.equal(layerMap.get('region-label').paint['text-color'], '#17343a');

theme.toggle();
assert.equal(theme.isDark(), true);
assert.equal(layerMap.get('background').paint['background-color'], '#0d131a');
process.stdout.write(JSON.stringify({layers: Object.keys(theme.DARK_MAP_PAINT).length}));
"""
        proc = subprocess.run(
            ['node', '-e', node_code, str(ROOT / 'web/theme.js')],
            capture_output=True,
            text=True,
            check=True,
        )
        info = json.loads(proc.stdout)
        self.assertGreaterEqual(info['layers'], 60)

    def test_dark_map_paint_targets_valid_known_layers(self):
        # Collect every layer ID from offline-style.json, build_basemap_tiles.py, and runtime overlays.
        offline_style = ROOT / 'inputs/raw/map/offline-style.json'
        known_layers = {
            'osm_platform', 'osm_subway', 'osm_rail_yard', 'osm_bridge_casing', 'osm_bridge_deck',
            'osm_rail_r2_low', 'osm_rail_r2_tunnel', 'osm_rail_r2_surface',
            'osm_rail_r_low', 'osm_rail_r_tunnel', 'osm_rail_r_surface',
            'osm_rail_rr_low', 'osm_rail_rr_tunnel', 'osm_rail_rr_surface',
            'osm_rail_hsr_low', 'osm_rail_hsr_tunnel', 'osm_rail_hsr_surface',
            'osm_subway_text', 'osm_rail_r2_text', 'osm_rail_r_text', 'osm_rail_rr_text', 'osm_rail_hsr_text',
            'rail-detail-track', 'rail-detail-name', 'rail-detail-junction', 'rail-detail-label',
            'station-pax-sub-LT-name', 'station-pax-245-LT-name', 'station-pax-mid-LT-name', 'station-pax-01-LT-name', 'selected-station-name',
            'trip-line', 'trip-estimate', 'trip-stop', 'trip-stop-name',
            'region-dot', 'region-label', 'selected-train-caption',
            'gps-accuracy-fill', 'gps-accuracy-line',
        }
        if offline_style.is_file():
            style_json = json.loads(offline_style.read_text(encoding='utf-8'))
            known_layers.update(layer['id'] for layer in style_json['layers'])
            proc = subprocess.run(
                ['node', '-e', 'process.stdout.write(JSON.stringify(Object.keys(require(process.argv[1]).DARK_MAP_PAINT)))', str(ROOT / 'web/theme.js')],
                capture_output=True,
                text=True,
                check=True,
            )
            dark_layers = set(json.loads(proc.stdout))
            unknown = sorted(dark_layers - known_layers)
            self.assertEqual(unknown, [], f'DARK_MAP_PAINT references unknown layer IDs: {unknown}')

    def test_html_and_seo_dark_theme_wiring(self):
        index_html = (ROOT / 'web/index.html').read_text(encoding='utf-8')
        self.assertIn('./theme.css', index_html)
        self.assertIn('./theme.js', index_html)
        self.assertIn('id="theme-toggle"', index_html)
        for option in ('auto', 'light', 'dark'):
            self.assertIn(f'data-theme-option="{option}"', index_html)

        seo_css = (ROOT / 'web/directory/seo.css').read_text(encoding='utf-8')
        self.assertIn('prefers-color-scheme: dark', seo_css)
        self.assertIn(':root[data-theme="dark"]', seo_css)
        self.assertIn(':root:not([data-theme="light"])', seo_css)
        seo_theme_js = (ROOT / 'web/directory/seo-theme.js').read_text(encoding='utf-8')
        self.assertIn('rails.theme', seo_theme_js)


if __name__ == '__main__':
    unittest.main()
