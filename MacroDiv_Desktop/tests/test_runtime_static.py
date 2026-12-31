import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class RuntimeContractTests(unittest.TestCase):
    def test_all_javascript_ids_used_by_ui_exist(self):
        html = (ROOT / 'ui' / 'index.html').read_text(encoding='utf-8')
        script = (ROOT / 'ui' / 'app.js').read_text(encoding='utf-8')
        ids = set(re.findall(r'\bid=["\']([^"\']+)', html))
        used = set(re.findall(r"\$\('([^']+)'\)", script))
        self.assertEqual([], sorted(used - ids))
        self.assertFalse([value for value in ids if ' ' in value])

    def test_dom_exports_sale_and_common_guards(self):
        source = (ROOT / 'macrodiv' / 'page' / 'dom.js').read_text(encoding='utf-8')
        for name in ('findComposer', 'findSaleRoot', 'findPublish', 'dialogState', 'mediaCounts', 'preflight'):
            self.assertIn(name, source)
        self.assertIn('function findSaleRoot()', source)

    def test_no_application_http_bridge_is_referenced(self):
        source = (ROOT / 'main.py').read_text(encoding='utf-8')
        self.assertIn('window_url("ui/index.html")', source)
        self.assertIn('http_server=False', source)
        self.assertNotIn('bridge_cdp_postar', source.replace('# localhost API, HTTP handler or bridge_cdp_postar server in this app.', ''))


if __name__ == '__main__':
    unittest.main()
