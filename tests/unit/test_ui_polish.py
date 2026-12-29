"""Unit tests for PR B: UI layout polish, modal centering, hairline hiding, and telecode search."""
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[2]


class UiPolishAndTelecodeUnitTest(unittest.TestCase):
    def test_css_and_js_polish_rules_present(self):
        app_css = (ROOT / 'web/app.css').read_text(encoding='utf-8')
        self.assertIn('.sidebar[data-window=info]:has(>#panel:empty){display:none}', app_css)
        self.assertIn('.station-overview-card{', app_css)
        self.assertIn('.station-board-inline{', app_css)
        self.assertIn('.isochrone-panel.isochrone-inline{', app_css)
        self.assertIn('.live-heading{gap:4px;flex-wrap:nowrap}', app_css)
        self.assertIn('.live-heading strong{display:none}', app_css)
        self.assertIn('.region-status[hidden]{display:none}', app_css)

        catalog_css = (ROOT / 'web/catalog.css').read_text(encoding='utf-8')
        self.assertIn('inset:0;margin:auto', catalog_css)
        self.assertIn('.catalog-dialog.map-settings{height:fit-content}', catalog_css)

        theme_css = (ROOT / 'web/theme.css').read_text(encoding='utf-8')
        self.assertIn(':root[data-theme=dark] .train-color-legend span::before', theme_css)
        self.assertIn(':root[data-theme=dark] .station-overview-card', theme_css)

    def test_static_data_telecode_search_and_catalog_match(self):
        node_code = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');

const records = {
  'search-trains': [],
  'search-stations': [
    {id: 'PYA', name: '番禺', lat: 22.99, lon: 113.27},
    {id: 'AOH', name: '上海虹桥', lat: 31.19, lon: 121.32},
    {id: 'pya', name: 'SourceGhost', sourceOnly: true},
  ],
  'catalog/lines': [],
  'catalog/stations': [
    {id: 'PYA', name: '番禺', code: 'PYA', total: 155, origin: 30, through: 96, terminal: 29, lines: 3},
    {id: 'AOH', name: '上海虹桥', code: 'AOH', total: 1447, origin: 555, through: 361, terminal: 531, lines: 4},
  ],
};
const manifest = Object.fromEntries(Object.keys(records).map((k, i) => [k, 'aa' + String(i).padStart(62, '0')]));
const byHash = Object.fromEntries(Object.entries(manifest).map(([k, h]) => [h, records[k]]));

const sandbox = {
  window: {},
  location: {href: 'https://raillive.anduinlab.com/'},
  URL,
  URLSearchParams,
  TextEncoder,
  Uint8Array,
  Response,
  fetch: async (url) => {
    const body = url.includes('index.json')
      ? JSON.stringify(manifest)
      : JSON.stringify(byHash[url.split('/objects/')[1].replace('/', '').replace('.gz', '')]);
    const buf = Buffer.from(body, 'utf-8');
    return {
      ok: true,
      status: 200,
      json: async () => JSON.parse(body),
      blob: async () => ({
        slice: (a, b) => ({ arrayBuffer: async () => buf.subarray(a, b) }),
        text: async () => body,
      }),
    };
  },
};
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf-8'), sandbox);

(async () => {
  const api = sandbox.window.staticRailData;
  const r1 = await api.get('/api/search?q=PYA');
  assert.equal(r1.stations.length, 1);
  assert.equal(r1.stations[0].id, 'PYA');
  assert.equal(r1.stations[0].name, '番禺');

  const r2 = await api.get('/api/search?q=aoh');
  assert.equal(r2.stations.length, 1);
  assert.equal(r2.stations[0].id, 'AOH');

  const c1 = await api.get('/api/catalog/stations?q=pya');
  assert.equal(c1.rows.length, 1);
  assert.equal(c1.rows[0].code, 'PYA');
  process.stdout.write('OK\n');
})().catch(err => {
  console.error(err);
  process.exit(1);
});
"""
        proc = subprocess.run(
            ['node', '-e', node_code, str(ROOT / 'web/static-data.js')],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc.stdout.strip(), 'OK')


if __name__ == '__main__':
    unittest.main()
