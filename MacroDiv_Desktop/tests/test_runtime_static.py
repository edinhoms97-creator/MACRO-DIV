import hashlib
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
        for name in ('core.js', 'screens/publish.js', 'screens/groups.js', 'screens/logs.js', 'screens/settings.js', 'screens/marketplace.js', 'app.js'):
            self.assertIn(f'<script src="{name}"></script>', html)
        self.assertNotIn('type="module"', html)

    def test_brand_uses_extended_macro_asset_and_desktop_api_url(self):
        css = (ROOT / 'ui' / 'compat.css').read_text(encoding='utf-8')
        match = re.search(r'#brand-image\s*\{([^}]*)\}', css)
        self.assertIsNotNone(match)
        declarations = match.group(1)
        for expected in ('width: 100%', 'height: auto', 'aspect-ratio: 2 / 1', 'object-fit: contain'):
            self.assertIn(expected, declarations)
        self.assertNotIn('aspect-ratio: 1 / 1', declarations)
        self.assertNotIn('object-fit: cover', declarations)
        self.assertIn('flex-direction: column', css)
        html = (ROOT / 'ui' / 'index.html').read_text(encoding='utf-8')
        self.assertIn('id="brand-image" src="assets/Macro.jpg"', html)
        self.assertIn('alt="MACRODIV"', html)
        self.assertIn("invoke('get_brand_asset_url')", (ROOT / 'ui' / 'core.js').read_text(encoding='utf-8'))
        self.assertIn('<link rel="stylesheet" href="compat.css" />', html)
        self.assertEqual(
            {path.name for path in (ROOT / 'ui' / 'assets').iterdir() if path.is_file()},
            {'Macro.jpg', 'app-icon.ico', 'icon-16.png', 'icon-32.png', 'icon-48.png', 'icon-128.png', 'pix-doacao.png', 'pix-11913028882.png', 'suporte-whatsapp.png'},
        )
        self.assertEqual(
            hashlib.sha256((ROOT / 'ui' / 'assets' / 'Macro.jpg').read_bytes()).hexdigest(),
            'b4f00308cb6ac0cb1b14140b78d62f56db5086c3565564270bd3442c8e0ab420',
        )

    def test_logs_screen_has_no_download_controls_or_handlers(self):
        html = (ROOT / 'ui' / 'index.html').read_text(encoding='utf-8')
        logs_js = (ROOT / 'ui' / 'screens' / 'logs.js').read_text(encoding='utf-8')
        desktop = (ROOT / 'macrodiv' / 'desktop.py').read_text(encoding='utf-8')
        for element_id in ('btn-download-txt', 'btn-download-jsonl', 'btn-download-report'):
            self.assertNotIn(f'id="{element_id}"', html)
            self.assertNotIn(element_id, logs_js)
        self.assertNotIn('downloadLog', logs_js)
        self.assertNotIn('download_log', logs_js)
        self.assertNotIn('def download_log', desktop)
        self.assertIn('def export_report', desktop)
        self.assertIn('exportReport', logs_js)
        self.assertIn('btn-export-queue-log', html)

    def test_official_stylesheet_base_is_preserved_without_legacy_theme(self):
        css = (ROOT / 'ui' / 'styles.css').read_text(encoding='utf-8')
        self.assertEqual(
            hashlib.sha256(css.encode('utf-8')).hexdigest(),
            '63ea038941cb213f0dd871acd8084e54b168c9eb093b8058716b04234db8eb61',
        )
        self.assertNotIn('Desktop functional adapters', css)
        lowered = css.lower()
        self.assertNotRegex(lowered, r'color-scheme\s*:\s*light')
        for legacy in ('#f3f5fa', '#f8fafc', '#5b5bd6', '#4646b8'):
            self.assertNotIn(legacy, lowered)
        root = re.search(r':root\s*\{([^}]*)\}', css)
        self.assertIsNotNone(root)
        variables = dict(re.findall(r'(--[\w-]+)\s*:\s*([^;]+);', root.group(1)))
        self.assertEqual(variables['--bg-app'], '#1e1f22')
        self.assertEqual(variables['--bg-shell'], '#232428')
        self.assertEqual(variables['--bg-card'], '#2b2d31')
        self.assertEqual(variables['--accent'], '#d96226')
        for old_variable in ('--bg', '--surface', '--surface-2', '--primary'):
            self.assertNotIn(old_variable, variables)
        html = (ROOT / 'ui' / 'index.html').read_text(encoding='utf-8')
        self.assertNotIn('<style', html.lower())
        self.assertIn('<link rel="stylesheet" href="styles.css" />', html)
        self.assertIn('<link rel="stylesheet" href="compat.css" />', html)

    def test_reference_demo_controls_and_inline_script_are_not_copied(self):
        html = (ROOT / 'ui' / 'index.html').read_text(encoding='utf-8')
        for element_id in ('btn-copy-pix', 'input-pix-key', 'chk-verify-group', 'toggle-remove-offline', '1', '2', '3', '4'):
            self.assertNotIn(f'id="{element_id}"', html)
        for script_attributes in re.findall(r'<script[^>]*>', html, re.I):
            self.assertIn('src=', script_attributes)
        for demo in ('119130288882', 'C:\\MacroPerfil', '42 grupos ativos', '142 grupos', '2.410 grupos', '24/10/2024', 'Promoção especial desta semana'):
            self.assertNotIn(demo, html)

    def test_support_popup_and_preview_action_layout_are_present(self):
        html = (ROOT / 'ui' / 'index.html').read_text(encoding='utf-8')
        # Payment is 100% outside the app: no QR/PIX/Mercado Pago inside.
        for forbidden in ('mercadopago', 'pix-11913028882', 'btn-copy-pix', 'Copiar chave PIX', 'Mercado Pago'):
            self.assertNotIn(forbidden, html)
        for element_id in (
            'support-popup', 'support-popup-qr', 'license-key-input',
            'btn-activate-license', 'btn-license-cancel', 'license-feedback',
            'license-status-text', 'license-status-panel', 'license-data-status',
            'license-data-plan', 'license-data-expires', 'license-logo',
            'mp-popup-feedback', 'btn-open-mp-popup',
        ):
            self.assertIn(f'id="{element_id}"', html)
        # No bypass: the activador has no "Continuar" entry.
        self.assertNotIn('btn-support-continue', html)
        self.assertNotIn('>Continuar<', html)
        # Layout identical to the Was a Sender activador (MACRODIV skin/icon).
        for marker in (
            'license-card', 'license-head', 'license-body', 'license-main',
            'license-side', 'license-status-panel', 'license-data',
            'license-side-title', 'license-label', 'license-hint',
            'license-actions', 'license-btn--primary', 'license-btn--ghost',
            'license-mode-badge', 'license-status-line',
        ):
            self.assertIn(marker, html)
        self.assertIn('Ativação de licença', html)
        self.assertIn('Digite sua chave de acesso:', html)
        self.assertIn('Suporte / Chave', html)
        self.assertIn('>ATIVAR<', html)
        self.assertIn('>CANCELAR<', html)
        self.assertIn('src="assets/icon-128.png"', html)
        css_compat = (ROOT / 'ui' / 'compat.css').read_text(encoding='utf-8')
        self.assertIn('grid-template-columns: minmax(0, 1.55fr) minmax(160px, 0.85fr)', css_compat)
        self.assertIn('body[data-license-page="1"]', css_compat)
        self.assertIn('data-license-page', html)
        main_py = (ROOT / 'main.py').read_text(encoding='utf-8')
        self.assertIn('+ "#license=1"', main_py)
        popup = html.split('id="support-popup"', 1)[1].split('<!-- Modal de Detalhes', 1)[0]
        self.assertIn('MCR-', popup)
        self.assertIn('assets/suporte-whatsapp.png', popup)
        self.assertIn('wa.link/oreg15', popup)
        self.assertNotIn('chave PIX', popup)
        self.assertNotIn('PIX', popup)
        self.assertNotIn('btn-copy-pix-popup', popup)
        settings = (ROOT / 'ui' / 'screens' / 'settings.js').read_text(encoding='utf-8')
        self.assertIn('activateLicense', settings)
        self.assertIn("on('btn-activate-license', 'click', activateLicense)", settings)
        app_js = (ROOT / 'ui' / 'app.js').read_text(encoding='utf-8')
        # Single validation screen: the activador (main.py). The app window
        # never re-opens the license modal on its own at boot.
        self.assertNotIn('showSupportPopup();\n    }', app_js)
        self.assertEqual(app_js.count('showSupportPopup('), 1)
        self.assertNotIn('link.mercadopago.com.br', settings)
        desktop = (ROOT / 'macrodiv' / 'desktop.py').read_text(encoding='utf-8')
        self.assertIn('def activate_license', desktop)
        self.assertIn('def get_license_status', desktop)
        self.assertNotIn('LICENSE_ADMIN_TOKEN', desktop)
        licensing = (ROOT / 'macrodiv' / 'licensing.py').read_text(encoding='utf-8')
        # Online contract audited for project knwyyngxbjeuxauzibcg.
        self.assertIn('https://knwyyngxbjeuxauzibcg.supabase.co', licensing)
        self.assertIn('sb_publishable_epxzVoI29mId9Z4REcqVnA_foPzhKKi', licensing)
        self.assertIn('VALIDATE_RPC = "validate_license_macrodiv"', licensing)
        self.assertIn('p_key_hash', licensing)
        self.assertIn('p_plan_code', licensing)
        self.assertNotIn('p_product_code', licensing)
        self.assertNotIn('sb_secret_', licensing)
        self.assertNotIn('service_role', licensing)
        self.assertIn('MCR-T7-', licensing)
        self.assertIn('license.dat', licensing)
        self.assertNotIn('LICENSE_ADMIN_TOKEN', licensing)
        footer = re.search(r'<div class="fb-preview-footer".*?</div>', html, re.S)
        self.assertIsNotNone(footer)
        for label in ('Curtir', 'Comentar', 'Compartilhar'):
            self.assertIn(label, footer.group(0))
        self.assertNotIn('<span>·</span>', footer.group(0))
        css = (ROOT / 'ui' / 'compat.css').read_text(encoding='utf-8')
        self.assertIn('grid-template-columns: repeat(3, minmax(0, 1fr))', css)
        self.assertIn('align-items: center', css)
        self.assertIn('.preferences-options', css)
        self.assertIn('flex-wrap: nowrap', css)
        self.assertIn('.support-popup-actions', css)
        self.assertIn('text-decoration: underline', css)

    def test_common_json_and_group_queue_ignore_legacy_sale_flag(self):
        publish = (ROOT / 'ui' / 'screens' / 'publish.js').read_text(encoding='utf-8')
        self.assertNotIn("UI.switchView('marketplace')", publish)
        self.assertNotIn('Este rascunho é de venda. Abra a aba Marketplace', publish)
        self.assertIn("mode: 'common', group_urls: selectedUrls()", publish)
        self.assertIn('state.legacySaleDraft = false;', publish)

    def test_marketplace_screen_and_attachment_removal_are_wired(self):
        html = (ROOT / 'ui' / 'index.html').read_text(encoding='utf-8')
        self.assertIn('data-view="marketplace"', html)
        self.assertIn('id="view-marketplace"', html)
        self.assertIn('Marketplace (Item)', html)
        self.assertIn('Grupo de vendas (Item)', html)
        self.assertIn('id="marketplace-quantity"', html)
        self.assertIn('min="1" max="6"', html)
        self.assertIn('id="btn-remove-attachment"', html)
        publish = (ROOT / 'ui' / 'screens' / 'publish.js').read_text(encoding='utf-8')
        marketplace = (ROOT / 'ui' / 'screens' / 'marketplace.js').read_text(encoding='utf-8')
        self.assertIn('removeCurrentMedia', publish)
        self.assertIn('data-remove-media', publish)
        self.assertIn('removePhoto', marketplace)
        self.assertIn('clearSlotPhotos', marketplace)
        self.assertIn('continue_marketplace_flow', marketplace)

    def test_marketplace_controls_intervals_json_and_unchecked_preferences(self):
        html = (ROOT / 'ui' / 'index.html').read_text(encoding='utf-8')
        marketplace = (ROOT / 'ui' / 'screens' / 'marketplace.js').read_text(encoding='utf-8')
        publish = (ROOT / 'ui' / 'screens' / 'publish.js').read_text(encoding='utf-8')
        css = (ROOT / 'ui' / 'compat.css').read_text(encoding='utf-8')
        for element_id in (
            'marketplace-interval-min', 'marketplace-interval-max',
            'marketplace-export-json', 'marketplace-load-json', 'importMarketplaceMessages',
            'marketplace-json-target',
        ):
            self.assertIn(f'id="{element_id}"', html)
        self.assertIn('Intervalo mínimo (segundos)', html)
        self.assertIn('Intervalo máximo (segundos)', html)
        self.assertNotIn('id="salePublic" checked', html)
        self.assertNotIn('id="salePickup" checked', html)
        self.assertNotIn('id="saleDelivery" checked', html)
        self.assertIn('encontro_publico: false, retirada: false, entrega: false', marketplace)
        self.assertNotIn('meetingPreferences.public === undefined', marketplace)
        self.assertNotIn('meetingPreferences[key] === undefined ? true', publish)
        self.assertIn('download_marketplace_messages', marketplace)
        self.assertIn('import_marketplace_messages', marketplace)
        self.assertIn('.marketplace-slot .media-chip-name', css)
        self.assertIn('text-overflow: ellipsis', css)
        self.assertIn('.marketplace-slot .batch-actions', css)

    def test_packaging_and_runtime_resolve_the_new_brand_asset(self):
        import main
        spec = (ROOT / 'MacroDiv_Desktop.spec').read_text(encoding='utf-8')
        self.assertIn('ROOT / "ui" / "assets" / "Macro.jpg"', spec)
        self.assertIn('(str(BRAND_ASSET), "ui/assets")', spec)
        self.assertIn('icon=str(APP_ICON)', spec)
        self.assertIn('name="MACRODIV"', spec)
        self.assertIn('<title>MACRODIV</title>', (ROOT / 'ui' / 'index.html').read_text(encoding='utf-8'))
        workflow = (ROOT.parent / '.github' / 'workflows' / 'build-windows.yml').read_text(encoding='utf-8')
        self.assertIn('MACRODIV.exe', workflow)
        self.assertNotIn('MacroDiv_Desktop.exe', workflow)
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
