"""Pure unit tests for static HTML asset content-hash cache-busting."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))

from build_static import stamp_asset_hashes


class StaticAssetHashTest(unittest.TestCase):
    def test_stamps_all_local_js_and_css_and_changes_on_edit(self):
        with TemporaryDirectory() as tmp:
            site = Path(tmp)
            (site / 'vendor').mkdir()
            (site / 'directory').mkdir()
            (site / 'lines').mkdir()

            (site / 'app.js').write_text('console.log("v1");\n', encoding='utf-8')
            (site / 'static-data.js').write_text('window.staticRailData={};\n', encoding='utf-8')
            (site / 'app.css').write_text('body{color:#111;}\n', encoding='utf-8')
            (site / 'vendor/mapbox-gl.js').write_text('// mapbox\n', encoding='utf-8')
            (site / 'directory/seo.css').write_text('main{margin:0;}\n', encoding='utf-8')

            (site / 'index.html').write_text(
                '<!doctype html><head>'
                '<link rel="stylesheet" href="./app.css">'
                '<!-- static-data -->'
                '<script defer src="./vendor/mapbox-gl.js"></script>'
                '<script defer src="./app.js?v=legacy1"></script>'
                '<link rel="canonical" href="https://raillive.anduinlab.com/">'
                '</head>',
                encoding='utf-8',
            )
            (site / 'lines/l1.html').write_text(
                '<link rel="stylesheet" href="../directory/seo.css">',
                encoding='utf-8',
            )

            digests_v1 = stamp_asset_hashes(site)
            idx1 = (site / 'index.html').read_text(encoding='utf-8')
            line1 = (site / 'lines/l1.html').read_text(encoding='utf-8')

            self.assertNotIn('<!-- static-data -->', idx1)
            self.assertNotIn('legacy1', idx1)
            app_hash_v1 = digests_v1[(site / 'app.js').resolve()]
            static_hash = digests_v1[(site / 'static-data.js').resolve()]
            seo_hash = digests_v1[(site / 'directory/seo.css').resolve()]
            self.assertIn(f'./app.js?v={app_hash_v1}', idx1)
            self.assertIn(f'./static-data.js?v={static_hash}', idx1)
            self.assertIn(f'../directory/seo.css?v={seo_hash}', line1)
            self.assertIn('https://raillive.anduinlab.com/', idx1)

            # Mutating app.js must produce a strictly different ?v= digest on re-stamp.
            (site / 'app.js').write_text('console.log("v2");\n', encoding='utf-8')
            digests_v2 = stamp_asset_hashes(site)
            app_hash_v2 = digests_v2[(site / 'app.js').resolve()]
            self.assertNotEqual(app_hash_v1, app_hash_v2)
            idx2 = (site / 'index.html').read_text(encoding='utf-8')
            self.assertIn(f'./app.js?v={app_hash_v2}', idx2)

    def test_missing_local_asset_fails_fast(self):
        with TemporaryDirectory() as tmp:
            site = Path(tmp)
            (site / 'index.html').write_text('<script defer src="./does-not-exist.js"></script>', encoding='utf-8')
            with self.assertRaises(FileNotFoundError):
                stamp_asset_hashes(site)


if __name__ == '__main__':
    unittest.main()
