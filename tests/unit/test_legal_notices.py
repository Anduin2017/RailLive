"""Regression checks for legal attribution, dual-license boundaries, and disclaimers."""
from pathlib import Path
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


if __name__ == '__main__':
    unittest.main()
