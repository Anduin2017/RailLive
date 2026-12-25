"""Regression checks for legal attribution, dual-license boundaries, and disclaimers."""
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[2]


class LegalNoticesTest(unittest.TestCase):
    def test_about_panel_and_third_party_remove_unverified_redistribution_claim(self):
        for rel in ('web/index.html', 'THIRD_PARTY.md', 'inputs/README.md'):
            text = (ROOT / rel).read_text(encoding='utf-8')
            self.assertNotIn('再分发授权仍待核实', text, f'Stale unverified claim remains in {rel}')
            self.assertNotIn('未确认整套资源的公开再分发授权', text, f'Stale unverified claim remains in {rel}')
            self.assertNotIn('aiursoft.com', text.lower(), f'Personal repo must stay isolated from aiursoft.com ({rel})')

    def test_cc_by_sa_license_file_and_attribution_links_exist(self):
        cc_file = ROOT / 'licenses/CC-BY-SA-4.0.txt'
        self.assertTrue(cc_file.is_file(), 'Missing licenses/CC-BY-SA-4.0.txt')
        self.assertIn('Attribution-ShareAlike 4.0 International', cc_file.read_text(encoding='utf-8'))

        index_html = (ROOT / 'web/index.html').read_text(encoding='utf-8')
        self.assertIn('https://creativecommons.org/licenses/by-sa/4.0/', index_html)
        self.assertIn('./licenses/CC-BY-SA-4.0.txt', index_html)
        self.assertIn('中国国家铁路集团有限公司', index_html)
        self.assertIn('https://github.com/Anduin2017/RailLive/issues', index_html)
        self.assertIn('不覆盖上述第三方及衍生数据', index_html)

        third_party = (ROOT / 'THIRD_PARTY.md').read_text(encoding='utf-8')
        self.assertIn('https://creativecommons.org/licenses/by-sa/4.0/', third_party)
        self.assertIn('licenses/CC-BY-SA-4.0.txt', third_party)
        self.assertIn('中国国家铁路集团有限公司', third_party)
        self.assertIn('https://github.com/Anduin2017/RailLive/issues', third_party)

        app_js = (ROOT / 'web/app.js').read_text(encoding='utf-8')
        self.assertIn('CC BY-SA 4.0', app_js)

    def test_public_repo_excludes_third_party_raw_snapshots_and_scrapers(self):
        tracked = subprocess.run(
            ['git', 'ls-files', 'inputs/raw'],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        self.assertEqual(tracked, '', 'Third-party inputs/raw must not be tracked in the public repo')
        self.assertFalse((ROOT / 'tools/snapshot/collect_cnrail.py').exists(), 'Upstream scraper must not live in the public repo')
        self.assertFalse((ROOT / 'tools/snapshot/download_map.py').exists(), 'Upstream tile downloader must not live in the public repo')

        gitignore = (ROOT / '.gitignore').read_text(encoding='utf-8')
        self.assertIn('/inputs/raw/', gitignore)

        common_src = (ROOT / 'tools/snapshot/cnrail_common.py').read_text(encoding='utf-8')
        self.assertNotIn('urllib', common_src)
        self.assertNotIn('urlopen', common_src)

        for rel in ('tools/snapshot/build_cnrail.py', 'tools/snapshot/audit_cnrail.py'):
            src = (ROOT / rel).read_text(encoding='utf-8')
            self.assertNotIn('collect_cnrail', src)
            self.assertIn('cnrail_common', src)

    def test_seo_footer_and_about_privacy_notice(self):
        index_html = (ROOT / 'web/index.html').read_text(encoding='utf-8')
        self.assertIn('隐私说明', index_html)
        self.assertIn('不设第三方统计追踪', index_html)
        self.assertIn('不向服务器上传个人位置信息', index_html)

        seo_pages = (ROOT / 'backend/seo_pages.py').read_text(encoding='utf-8')
        self.assertIn('中国国家铁路集团有限公司', seo_pages)
        self.assertIn('https://github.com/Anduin2017/RailLive/blob/master/THIRD_PARTY.md', seo_pages)
        self.assertIn('https://github.com/Anduin2017/RailLive/issues', seo_pages)
        self.assertNotIn('aiursoft.com', seo_pages.lower())


if __name__ == '__main__':
    unittest.main()
