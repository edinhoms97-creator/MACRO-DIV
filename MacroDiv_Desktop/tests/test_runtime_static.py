import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class RuntimeContractTests(unittest.TestCase):
    def test_all_javascript_ids_used_by_ui_exist(self):
        html = (ROOT / 'ui' / 'index.html').read_text(encoding='utf-8')
        scripts = [ROOT / 'ui' / 'app.js', ROOT / 'ui' / 'core.js']
        scripts += sorted((ROOT / 'ui' / 'screens').glob('*.js'))
        ids = set(re.findall(r'\bid=["\']([^"\']+)', html))
        used = set()
        for script_path in scripts:
            used.update(re.findall(r"\$\('([^']+)'\)", script_path.read_text(encoding='utf-8')))
        self.assertEqual([], sorted(used - ids))
        self.assertFalse([value for value in ids if ' ' in value])

    def test_screen_scripts_are_classic_file_uri_compatible_scripts(self):
        html = (ROOT / 'ui' / 'index.html').read_text(encoding='utf-8')
        for name in ('core.js', 'screens/publish.js', 'screens/groups.js', 'screens/logs.js', 'screens/settings.js', 'app.js'):
            self.assertIn(f'<script src="{name}"></script>', html)
        self.assertNotIn('type="module"', html)

    def test_brand_banner_is_extended_and_fully_contained(self):
        css = (ROOT / 'ui' / 'styles.css').read_text(encoding='utf-8')
        match = re.search(r'\.brand img\s*\{([^}]*)\}', css)
        self.assertIsNotNone(match)
        declarations = match.group(1)
        for expected in ('width: 100%', 'height: auto', 'aspect-ratio: 2 / 1', 'object-fit: contain'):
            self.assertIn(expected, declarations)
        self.assertNotIn('height: 42px', declarations)
        html = (ROOT / 'ui' / 'index.html').read_text(encoding='utf-8')
        self.assertIn('alt="Banner Macro Divulgações"', html)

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

    def test_attached_shell_has_no_hidden_legacy_controls_or_demo_counts(self):
        html = (ROOT / 'ui' / 'index.html').read_text(encoding='utf-8')
        self.assertNotIn('legacy-contracts', html)
        for element_id in ('message', 'postMode', 'groupResults', 'cookieJson', 'logEntries'):
            self.assertNotIn(f'id="{element_id}"', html)
        for element_id in ('queue-total', 'queue-success', 'queue-fail', 'queue-uncertain'):
            self.assertRegex(html, rf'id="{element_id}">0<')
        self.assertNotIn('value="Público"', html)
        self.assertNotIn('value="Privado"', html)


if __name__ == '__main__':
    unittest.main()
