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

    def test_brand_uses_new_square_macro_asset_without_cropping(self):
        css = (ROOT / 'ui' / 'styles.css').read_text(encoding='utf-8')
        match = re.search(r'\.brand img,\s*\.brand-image\s*\{([^}]*)\}', css)
        self.assertIsNotNone(match)
        declarations = match.group(1)
        for expected in ('width: 100%', 'height: auto', 'aspect-ratio: 1 / 1', 'object-fit: contain'):
            self.assertIn(expected, declarations)
        self.assertNotIn('height: 42px', declarations)
        html = (ROOT / 'ui' / 'index.html').read_text(encoding='utf-8')
        self.assertIn('src="assets/Macro.jpg"', html)
        self.assertIn('alt="Macro Divulgações"', html)
        self.assertEqual(
            {path.name for path in (ROOT / 'ui' / 'assets').iterdir() if path.is_file()},
            {'Macro.jpg', 'app-icon.ico', 'icon-16.png', 'icon-32.png', 'icon-48.png', 'icon-128.png', 'pix-doacao.png'},
        )

    def test_stylesheet_is_completely_dark_without_legacy_colors_or_gradients(self):
        css = (ROOT / 'ui' / 'styles.css').read_text(encoding='utf-8').lower()
        self.assertIn('color-scheme: dark', css)
        self.assertNotRegex(css, r'color-scheme\s*:\s*light')
        self.assertNotIn('gradient', css)
        root = re.search(r':root\s*\{([^}]*)\}', css)
        self.assertIsNotNone(root)
        variables = dict(re.findall(r'(--[\w-]+)\s*:\s*([^;]+);', root.group(1)))
        for name in ('--bg', '--surface', '--surface-2', '--surface-3', '--sidebar'):
            color = variables[name].lstrip('#')
            self.assertLess(int(color[:2], 16), 64, name)
        self.assertEqual(variables['--primary'], '#d58a42')
        self.assertEqual(variables['--text'], '#f0efe9')
        for selector, body in re.findall(r'([^{}]+)\{([^{}]*)\}', css):
            for declaration in body.split(';'):
                prop, separator, value = declaration.partition(':')
                if separator and prop.strip() in ('background', 'background-color'):
                    for color in re.findall(r'#[0-9a-f]{3,8}\b', value):
                        digits = color[1:]
                        if len(digits) == 3:
                            digits = ''.join(character * 2 for character in digits)
                        self.assertLess(int(digits[:2], 16), 128, f'{selector.strip()} has a light background')
        html = (ROOT / 'ui' / 'index.html').read_text(encoding='utf-8')
        self.assertNotIn('<style', html.lower())
        self.assertIn('<link rel="stylesheet" href="styles.css" />', html)

    def test_packaging_and_runtime_resolve_the_new_brand_asset(self):
        import main
        spec = (ROOT / 'MacroDiv_Desktop.spec').read_text(encoding='utf-8')
        self.assertIn('ROOT / "ui" / "assets" / "Macro.jpg"', spec)
        self.assertIn('(str(BRAND_ASSET), "ui/assets")', spec)
        self.assertIn('icon=str(APP_ICON)', spec)
        self.assertEqual(main.brand_asset_path(), ROOT / 'ui' / 'assets' / 'Macro.jpg')
        self.assertIn('resource_path("ui/assets/Macro.jpg")', (ROOT / 'main.py').read_text(encoding='utf-8'))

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
