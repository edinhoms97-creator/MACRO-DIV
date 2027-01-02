import json
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import main
from macrodiv.desktop import DesktopAPI
from macrodiv.queue import QueueManager
from macrodiv.storage import AppPaths, LocalRepository


class _Hook:
    """Minimal pywebview event hook double (``+=`` registers a callback)."""

    def __init__(self):
        self.callback = None

    def __iadd__(self, callback):
        self.callback = callback
        return self


class DesktopEntrypointTests(unittest.TestCase):
    def test_default_profile_folder_is_created_on_windows_boot(self):
        profile = Mock()
        profile.exists.return_value = False
        with patch('main.os.name', 'nt'), patch('main.Path', return_value=profile) as path:
            main.ensure_default_profile_dir()
        path.assert_called_once_with(main.DEFAULT_PROFILE_DIR)
        profile.mkdir.assert_called_once_with(parents=True, exist_ok=True)

    def test_window_uses_file_uri_and_disables_http_server(self):
        fake_webview = types.ModuleType('webview')
        captured = {}
        fake_api = types.SimpleNamespace(
            close=lambda: None,
            get_license_status=lambda: {'ok': True, 'valid': True, 'plan_code': 'M1'},
        )

        def create_window(title, **kwargs):
            captured.update(kwargs)
            return object()

        def start(**kwargs):
            captured.update(kwargs)

        fake_webview.create_window = create_window
        fake_webview.start = start
        with patch.dict(sys.modules, {'webview': fake_webview}), \
             patch('macrodiv.desktop.DesktopAPI', return_value=fake_api), \
             patch('atexit.register'):
            main.main()
        self.assertTrue(captured['url'].startswith('file://'))
        self.assertNotIn('http://', captured['url'])
        self.assertFalse(captured['http_server'])
        self.assertIs(captured['js_api'], fake_api)

    def test_main_window_opens_full_screen(self):
        """The main app opens maximized (tela cheia) right after the boot gate."""
        fake_webview = types.ModuleType('webview')
        captured = {}
        fake_api = types.SimpleNamespace(
            close=lambda: None,
            get_license_status=lambda: {'ok': True, 'valid': True, 'plan_code': 'M1'},
            finish_startup=lambda: {'ok': True},
        )

        def create_window(title, **kwargs):
            captured['title'] = title
            captured.update(kwargs)
            return types.SimpleNamespace(events=types.SimpleNamespace(loaded=_Hook()))

        fake_webview.create_window = create_window
        fake_webview.start = lambda **kwargs: None
        with patch.dict(sys.modules, {'webview': fake_webview}), \
             patch('macrodiv.desktop.DesktopAPI', return_value=fake_api), \
             patch('atexit.register'):
            main.main()
        self.assertEqual(captured['title'], 'MACRODIV')
        self.assertTrue(captured.get('maximized') is True, captured)

    def test_loaded_event_defers_recovery_until_ui_loads(self):
        class EventHook:
            def __init__(self):
                self.callback = None

            def __iadd__(self, callback):
                self.callback = callback
                return self

            def fire(self):
                self.callback()

        loaded = EventHook()
        window = types.SimpleNamespace(events=types.SimpleNamespace(loaded=loaded))
        fake_webview = types.ModuleType('webview')
        fake_webview.create_window = lambda *args, **kwargs: window
        fake_webview.start = lambda **kwargs: None
        finished = threading.Event()
        fake_api = types.SimpleNamespace(
            close=lambda: None,
            get_license_status=lambda: {'ok': True, 'valid': True, 'plan_code': 'M1'},
            finish_startup=Mock(side_effect=lambda: finished.set() or {'ok': True}),
        )
        with patch.dict(sys.modules, {'webview': fake_webview}), \
             patch('macrodiv.desktop.DesktopAPI', return_value=fake_api), \
             patch('atexit.register'):
            main.main()
            fake_api.finish_startup.assert_not_called()
            loaded.fire()
            self.assertTrue(finished.wait(2), 'deferred startup was not triggered')
        fake_api.finish_startup.assert_called_once_with()


class LicenseGateTests(unittest.TestCase):
    """Boot gate: no valid license.dat => only the activador window opens."""

    def fake_webview(self, license_info):
        created = []

        class Window:
            def __init__(self, title, **kwargs):
                self.title = title
                self.uid = 'master' if not created else 'child_%d' % len(created)
                self.url = kwargs.get('url')
                self.kwargs = kwargs
                self.destroyed = False
                self.loaded_urls = []
                self.resized = []
                self.maximized = False
                self.events = types.SimpleNamespace(loaded=self._hook())
            def _hook(self):
                class Hook:
                    def __iadd__(inner, callback):
                        inner.callback = callback
                        return inner
                    def clear(inner):
                        return None
                    def wait(inner, timeout=None):
                        return True
                return Hook()
            def load_url(self, url):
                self.url = url
                self.loaded_urls.append(url)
            def resize(self, width, height):
                self.resized.append((width, height))
            def maximize(self):
                self.maximized = True
            def destroy(self):
                self.destroyed = True

        fake = types.ModuleType('webview')
        fake.create_window = lambda title, **kwargs: created.append(Window(title, **kwargs)) or created[-1]
        fake.start = lambda **kwargs: None
        created_api = []

        class Api:
            def __init__(self):
                self.finish_startup = Mock()
                self.license_only = False
            def get_license_status(self):
                return dict(license_info)
            def set_license_only_window(self, value=True):
                self.license_only = bool(value)
                return {'ok': True}

        api = Api()
        return fake, api, created

    def run_gate(self, license_info, asset_dir):
        fake, api, created = self.fake_webview(license_info)
        windows = []
        main_calls = []

        def create_main():
            main_calls.append(1)
            window = fake.create_window('MACRODIV', url=main.window_url('ui/index.html'))
            windows.append(window)
            return window

        with patch.object(main, 'brand_asset_path'), \
             patch.object(main, 'ensure_default_profile_dir'), \
             patch.object(main, 'window_url', lambda rel: 'file:///' + rel), \
             patch.dict(sys.modules, {'webview': fake}), \
             patch('macrodiv.desktop.DesktopAPI', return_value=api), \
             patch('atexit.register'):
            gate = main._LicenseActivator(fake, api, create_main)
            gate.run()
        return fake, api, gate, created, main_calls

    def test_invalid_license_opens_only_the_activator_window(self):
        fake, api, gate, created, main_calls = self.run_gate(
            {'ok': True, 'valid': False, 'reason': 'license_file_missing'}, Path('.'))
        self.assertEqual(main_calls, [])
        self.assertEqual(len(created), 1)
        window = created[0]
        self.assertIn('#license=1', window.url)
        self.assertNotIn('?license=1', window.url)
        self.assertIn('Ativa', window.title)
        self.assertTrue(window.kwargs.get('resizable') is False)
        self.assertEqual(window.kwargs.get('width'), 660)
        self.assertEqual(window.kwargs.get('height'), 400)
        self.assertTrue(api.license_only)
        self.assertIs(gate._activator, window)
        self.assertIsNone(gate._main_window)
        # No bypass: activador exposes no "Continuar" entry in the HTML.
        html = (Path(__file__).resolve().parents[1] / 'ui' / 'index.html').read_text(encoding='utf-8')
        popup = html.split('id="support-popup"', 1)[1].split('<!-- Modal de Detalhes', 1)[0]
        self.assertNotIn('btn-support-continue', popup)
        self.assertNotIn('>Continuar<', popup)

    def test_valid_license_opens_the_main_window_directly(self):
        fake, api, gate, created, main_calls = self.run_gate(
            {'ok': True, 'valid': True, 'plan_code': 'M1'}, Path('.'))
        self.assertEqual(len(main_calls), 1)
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0].title, 'MACRODIV')
        self.assertEqual(created[0].url, 'file:///ui/index.html')
        self.assertFalse(api.license_only)
        self.assertIsNone(gate._activator)

    def test_activation_turns_the_activator_into_the_main_window(self):
        """Validated license -> the activador window BECOMES the app window.

        Closing it before another window existed made pywebview exit its GUI
        loop (Application.Exit on WinForms), so the app never opened.
        """
        fake, api, gate, created, main_calls = self.run_gate(
            {'ok': True, 'valid': False, 'reason': 'license_file_missing'}, Path('.'))
        self.assertEqual(main_calls, [])
        window = created[0]
        gate._activate_main_content = lambda activator: main.turn_into_app_window(activator)
        # Simulate the successful activation writing license.dat.
        api.get_license_status = lambda: {'ok': True, 'valid': True, 'plan_code': 'M1'}
        result = gate.open_main_after_activation()
        self.assertTrue(result['ok'], result)
        # No window was destroyed: the activador itself is now the app window.
        self.assertFalse(window.destroyed)
        self.assertEqual(len(window.loaded_urls), 1)
        self.assertTrue(window.loaded_urls[0].startswith('file://'))
        self.assertTrue(window.loaded_urls[0].endswith('/ui/index.html'))
        self.assertEqual(window.title, 'MACRODIV')
        self.assertTrue(window.maximized)
        self.assertIn((1440, 960), window.resized)
        # And no second window was created (single-window app).
        self.assertEqual(len(created), 1)
        self.assertIs(gate._main_window, window)

    def test_activation_without_the_activador_falls_back_to_the_main_window(self):
        """No activador window left (e.g. unlocked from the app): create one."""
        fake, api, gate, created, main_calls = self.run_gate(
            {'ok': True, 'valid': False, 'reason': 'license_file_missing'}, Path('.'))
        gate._activator = None
        api.get_license_status = lambda: {'ok': True, 'valid': True, 'plan_code': 'M1'}
        result = gate.open_main_after_activation()
        self.assertTrue(result['ok'], result)
        self.assertEqual(len(main_calls), 1)
        self.assertFalse(created[0].destroyed)

    def test_activation_failure_keeps_the_activator_open(self):
        fake, api, gate, created, main_calls = self.run_gate(
            {'ok': True, 'valid': False, 'reason': 'license_file_missing'}, Path('.'))
        api.get_license_status = lambda: {'ok': True, 'valid': True, 'plan_code': 'M1'}
        gate._activate_main_content = lambda activator: (_ for _ in ()).throw(RuntimeError('boom'))
        gate.main_window_factory = lambda: (_ for _ in ()).throw(RuntimeError('boom'))
        result = gate.open_main_after_activation()
        self.assertFalse(result['ok'])
        self.assertIn('boom', result['error'])
        self.assertTrue(api.license_only)
        self.assertFalse(created[0].destroyed)
        self.assertEqual(main_calls, [])

    def test_activation_opens_a_new_window_when_the_activator_cannot_be_reused(self):
        fake, api, gate, created, main_calls = self.run_gate(
            {'ok': True, 'valid': False, 'reason': 'license_file_missing'}, Path('.'))
        api.get_license_status = lambda: {'ok': True, 'valid': True, 'plan_code': 'M1'}
        gate._activate_main_content = lambda activator: (_ for _ in ()).throw(RuntimeError('boom'))
        result = gate.open_main_after_activation()
        self.assertTrue(result['ok'], result)
        # The app window is created BEFORE the activador is closed.
        self.assertEqual(len(main_calls), 1)
        self.assertTrue(created[0].destroyed)
        self.assertIsNotNone(gate._main_window)

    def test_activation_without_valid_license_does_not_open_the_app(self):
        fake, api, gate, created, main_calls = self.run_gate(
            {'ok': True, 'valid': False, 'reason': 'license_file_missing'}, Path('.'))
        result = gate.open_main_after_activation()
        self.assertFalse(result['ok'])
        self.assertEqual(main_calls, [])
        self.assertFalse(created[0].destroyed)

    def test_activation_clears_the_license_only_flag_before_opening_the_app(self):
        """Validated in the activador -> the window that opens is the unlocked app."""
        fake, api, gate, created, main_calls = self.run_gate(
            {'ok': True, 'valid': False, 'reason': 'license_file_missing'}, Path('.'))
        self.assertTrue(api.license_only)
        gate._activate_main_content = lambda activator: main.turn_into_app_window(activator)
        api.get_license_status = lambda: {'ok': True, 'valid': True, 'plan_code': 'M1'}
        result = gate.open_main_after_activation()
        self.assertTrue(result['ok'], result)
        # Flag cleared so the app window loads unlocked and never asks again.
        self.assertFalse(api.license_only)
        # The same window now hosts the unlocked app (nothing was destroyed).
        self.assertFalse(created[0].destroyed)
        self.assertEqual(len(created[0].loaded_urls), 1)
        self.assertTrue(created[0].loaded_urls[0].endswith('/ui/index.html'))
        self.assertIs(gate._main_window, created[0])

    def test_cancel_closes_the_activator_and_never_shows_the_app(self):
        fake, api, gate, created, main_calls = self.run_gate(
            {'ok': True, 'valid': False, 'reason': 'license_expired'}, Path('.'))
        gate.quit()
        self.assertTrue(created[0].destroyed)
        self.assertEqual(main_calls, [])
        self.assertIsNone(gate._main_window)


class DesktopApiTests(unittest.TestCase):
    def test_brand_asset_url_uses_the_packaged_asset_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            asset_dir = Path(directory)
            brand = asset_dir / 'ui' / 'assets' / 'Macro.jpg'
            brand.parent.mkdir(parents=True)
            brand.write_bytes(b'brand')
            api = DesktopAPI(data_dir=directory, asset_dir=asset_dir, defer_startup=True)
            result = api.get_brand_asset_url()
            self.assertTrue(result['ok'], result)
            self.assertEqual(result['url'], brand.resolve().as_uri())
            api.close()

    def test_state_and_media_roundtrip_without_browser(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, asset_dir=Path(__file__).resolve().parents[1])
            state = api.get_state()
            self.assertTrue(state['ok'])
            self.assertFalse(state['browser']['connected'])
            payload = 'data:image/png;base64,ZmFrZQ=='
            saved = api.save_media(payload, 'foto.png')
            self.assertTrue(saved['ok'], saved)
            self.assertNotIn('path', saved['media'])
            draft = api.save_draft({
                'mode': 'common', 'message': 'Olá',
                'variations': [{'id': 'draft', 'text': 'Olá', 'photos': [saved['media']]}],
                'selected_group_urls': ['https://www.facebook.com/groups/123/'],
                'listing': {},
            })
            self.assertTrue(draft['ok'], draft)
            self.assertEqual(draft['draft']['selected_group_urls'], ['https://www.facebook.com/groups/123/'])
            api.close()

    def test_internal_managers_are_not_exposed_recursively(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, asset_dir=Path(__file__).resolve().parents[1])
            for name in ('paths', 'repository', 'logs', 'media', 'publisher', 'queue', 'groups'):
                self.assertFalse(getattr(getattr(api, name), '_serializable'))
            self.assertFalse(hasattr(api, 'asset_dir'))
            self.assertTrue(hasattr(api, '_asset_dir'))

    def test_type_inspection_accepts_group_objects(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, asset_dir=Path(__file__).resolve().parents[1])
            api.browser = Mock()
            api.browser.status.return_value = {'connected': True}
            api.groups = Mock()
            api.groups.start_type_inspection.return_value = {'running': False}
            url = 'https://www.facebook.com/groups/123/'
            result = api.start_group_type_inspection([{'url': url}])
            self.assertTrue(result['ok'])
            api.groups.start_type_inspection.assert_called_once_with([url])

    def test_cookie_readback_contains_metadata_but_not_values(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, asset_dir=Path(__file__).resolve().parents[1], defer_startup=True)
            saved = api.save_cookies('[{"domain":".facebook.com","name":"session","value":"secret-value","session":true}]')
            self.assertTrue(saved['ok'], saved)
            read = api.get_cookies()
            self.assertTrue(read['ok'])
            self.assertEqual(read['cookies'][0]['name'], 'session')
            self.assertNotIn('value', read['cookies'][0])
            self.assertNotIn('secret-value', str(read))
            api.close()

    def test_cookie_connection_requires_saved_session(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, asset_dir=Path(__file__).resolve().parents[1], defer_startup=True)
            result = api.start_browser_connect({'mode': 'cookies', 'launch': False})
            self.assertFalse(result['ok'])
            self.assertIsNone(api._operation_thread)
            api.close()

    def test_clear_group_results_returns_preserved_draft(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, asset_dir=Path(__file__).resolve().parents[1], defer_startup=True)
            api.save_draft({
                'mode': 'common', 'message': 'Texto local',
                'variations': [{'id': 'draft', 'text': 'Texto local'}],
                'selected_group_urls': ['https://www.facebook.com/groups/123/'], 'listing': {},
            })
            groups = api.repository.get('groups.json')
            groups['items'] = [{'url': 'https://www.facebook.com/groups/123/', 'name': 'Grupo salvo'}]
            api.repository.set('groups.json', groups)
            result = api.clear_group_results('all')
            self.assertTrue(result['ok'], result)
            self.assertEqual(result['draft']['message'], 'Texto local')
            self.assertEqual(result['draft']['selected_group_urls'], [])
            api.close()

    @staticmethod
    def fake_webview(window):
        """Fake matching pywebview 6: only ``FileDialog`` exists.

        ``webview.file_dialog`` never existed in pywebview (5.x exposes
        ``SAVE_DIALOG``/``OPEN_DIALOG``), so the fake must not provide it.
        """
        module = types.ModuleType('webview')
        module.windows = [window] if window is not None else []
        module.FileDialog = types.SimpleNamespace(OPEN=10, FOLDER=20, SAVE=30)
        return module

    @staticmethod
    def fake_webview_5(window):
        module = types.ModuleType('webview')
        module.windows = [window] if window is not None else []
        module.OPEN_DIALOG = 10
        module.FOLDER_DIALOG = 20
        module.SAVE_DIALOG = 30
        return module

    def test_log_download_api_is_not_exposed_and_automatic_logs_remain(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, asset_dir=Path(__file__).resolve().parents[1], defer_startup=True)
            api.logs.record('sub-1', 'resultado', reason='teste')
            self.assertFalse(hasattr(api, 'download_log'))
            self.assertTrue(api.logs.jsonl_path.is_file())
            self.assertTrue(api.logs.txt_path.is_file())
            api.close()

    def test_export_report_uses_the_same_explicit_save_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, asset_dir=Path(__file__).resolve().parents[1], defer_startup=True)
            target = Path(directory) / 'report.json'
            def write_report(destination):
                Path(destination).write_text('{"ok": true}', encoding='utf-8')
                return Path(destination)
            api.queue.write_report = Mock(side_effect=write_report)
            window = Mock()
            window.create_file_dialog.return_value = [str(target)]
            with patch.dict(sys.modules, {'webview': self.fake_webview(window)}):
                result = api.export_report()
            self.assertTrue(result['ok'], result)
            self.assertEqual(result['path'], str(target))
            self.assertTrue(target.is_file())
            api.close()

    def test_dialog_kind_supports_pywebview_5_and_6(self):
        api = DesktopAPI(data_dir=tempfile.mkdtemp(), asset_dir=Path(__file__).resolve().parents[1], defer_startup=True)
        try:
            self.assertEqual(api._dialog_kind(self.fake_webview(None), 'SAVE'),
                             self.fake_webview(None).FileDialog.SAVE)
            self.assertEqual(api._dialog_kind(self.fake_webview(None), 'OPEN'),
                             self.fake_webview(None).FileDialog.OPEN)
            self.assertEqual(api._dialog_kind(self.fake_webview_5(None), 'SAVE'), 30)
            self.assertEqual(api._dialog_kind(self.fake_webview_5(None), 'OPEN'), 10)
            # A module without any constant still resolves the pywebview values.
            bare = types.ModuleType('webview')
            self.assertEqual(api._dialog_kind(bare, 'SAVE'), 30)
            self.assertEqual(api._dialog_kind(bare, 'OPEN'), 10)
        finally:
            api.close()

    def test_download_messages_writes_the_json_and_import_messages_reads_it_back(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, asset_dir=Path(__file__).resolve().parents[1], defer_startup=True)
            saved = api.save_draft({
                'mode': 'common', 'message': 'Mensagem salva no JSON',
                'variations': [{'id': 'draft', 'text': 'Mensagem salva no JSON'}],
                'selected_group_urls': [],
            })
            self.assertTrue(saved['ok'], saved)
            target = Path(directory) / 'macrodiv-mensagens.json'
            window = Mock()
            window.create_file_dialog.return_value = [str(target)]
            with patch.dict(sys.modules, {'webview': self.fake_webview(window)}):
                result = api.download_messages(True)
            self.assertTrue(result['ok'], result)
            self.assertEqual(Path(result['path']), target)
            self.assertTrue(target.is_file())
            self.assertEqual(result['messages'], 1)
            # The dialog received pywebview's SAVE constant (not a fake attr).
            self.assertEqual(window.create_file_dialog.call_args[0][0], 30)
            bundle = json.loads(target.read_text(encoding='utf-8'))
            self.assertEqual(bundle['format'], 'macrodiv-messages')
            self.assertEqual(bundle['messages'][0]['text'], 'Mensagem salva no JSON')
            # Clear the draft and load the exported file back.
            api.save_draft({'mode': 'common', 'message': '', 'variations': [], 'selected_group_urls': []})
            imported = api.import_messages(bundle, True, True)
            self.assertTrue(imported['ok'], imported)
            self.assertEqual(imported['imported'], 1)
            self.assertEqual(imported['draft']['variations'][0]['text'], 'Mensagem salva no JSON')
            api.close()

    def test_download_messages_reports_a_cancelled_dialog(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, asset_dir=Path(__file__).resolve().parents[1], defer_startup=True)
            window = Mock()
            window.create_file_dialog.return_value = None
            with patch.dict(sys.modules, {'webview': self.fake_webview(window)}):
                result = api.download_messages(True)
            self.assertFalse(result['ok'])
            self.assertIn('cancelada', result['error'])
            api.close()

    def test_download_messages_works_on_pywebview_5(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, asset_dir=Path(__file__).resolve().parents[1], defer_startup=True)
            api.save_draft({'mode': 'common', 'message': 'Pywebview 5',
                            'variations': [{'id': 'draft', 'text': 'Pywebview 5'}],
                            'selected_group_urls': []})
            target = Path(directory) / 'v5.json'
            window = Mock()
            window.create_file_dialog.return_value = [str(target)]
            with patch.dict(sys.modules, {'webview': self.fake_webview_5(window)}):
                result = api.download_messages(True)
            self.assertTrue(result['ok'], result)
            self.assertTrue(target.is_file())
            self.assertEqual(window.create_file_dialog.call_args[0][0], 30)
            api.close()

    def test_enqueue_rejects_groups_outside_the_current_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, asset_dir=Path(__file__).resolve().parents[1], defer_startup=True)
            from macrodiv.licensing import LicenseManager
            api.license = LicenseManager(Path(directory) / 'license', validator=lambda *_a, **_k: None)
            self.assertTrue(api.activate_license('MCR-M1-TESTE-CHAVE-LOCAL').get('valid'))
            try:
                api.save_draft({
                    'mode': 'common', 'message': 'Mensagem',
                    'variations': [{'id': 'draft', 'text': 'Mensagem'}],
                    'selected_group_urls': ['https://www.facebook.com/groups/1/'],
                })
                accepted = api.enqueue({
                    'mode': 'common', 'group_urls': ['https://www.facebook.com/groups/1/'],
                    'variations': [{'text': 'Mensagem'}], 'replace': True,
                })
                self.assertTrue(accepted['ok'], accepted)
                # Explicit entries from another selection are refused.
                blocked = api.enqueue({
                    'mode': 'common', 'group_urls': ['https://www.facebook.com/groups/2/'],
                    'entries': [{'group_url': 'https://www.facebook.com/groups/1/', 'message': 'Mensagem'}],
                })
                self.assertFalse(blocked['ok'])
                self.assertIn('seleção atual', blocked['error'])
                # The persisted selection follows the queue it produced.
                self.assertEqual(
                    api.repository.get('draft.json')['selected_group_urls'],
                    ['https://www.facebook.com/groups/1/'],
                )
                self.assertEqual(
                    api.repository.get('queue.json')['items'][0]['group_url'],
                    'https://www.facebook.com/groups/1/',
                )
            finally:
                api.close()

    def test_discard_stale_queue_clears_previous_selection_before_a_new_run(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, asset_dir=Path(__file__).resolve().parents[1], defer_startup=True)
            from macrodiv.licensing import LicenseManager
            api.license = LicenseManager(Path(directory) / 'license', validator=lambda *_a, **_k: None)
            self.assertTrue(api.activate_license('MCR-M1-TESTE-CHAVE-LOCAL').get('valid'))
            try:
                api.save_draft({
                    'mode': 'common', 'message': 'Mensagem',
                    'variations': [{'id': 'draft', 'text': 'Mensagem'}],
                    'selected_group_urls': ['https://www.facebook.com/groups/1/'],
                })
                first = api.enqueue({
                    'mode': 'common', 'group_urls': ['https://www.facebook.com/groups/1/'],
                    'variations': [{'text': 'Mensagem'}], 'replace': True, 'delay_min': 5, 'delay_max': 5,
                })
                self.assertTrue(first['ok'], first)
                # New modality/selection: the old pending rows must not run.
                new_selection = ['https://www.facebook.com/groups/2/']
                api.save_draft({
                    'mode': 'common', 'message': 'Mensagem',
                    'variations': [{'id': 'draft', 'text': 'Mensagem'}],
                    'selected_group_urls': new_selection,
                })
                discarded = api.discard_stale_queue(new_selection)
                self.assertTrue(discarded['ok'], discarded)
                self.assertEqual(discarded['removed'], 1)
                self.assertEqual(api.repository.get('queue.json')['items'], [])
                second = api.enqueue({
                    'mode': 'common', 'group_urls': new_selection,
                    'variations': [{'text': 'Mensagem'}], 'replace': False, 'delay_min': 5, 'delay_max': 5,
                })
                self.assertTrue(second['ok'], second)
                urls = [item['group_url'] for item in api.repository.get('queue.json')['items']]
                self.assertEqual(urls, ['https://www.facebook.com/groups/2/'])
                # And start_queue refuses a queue whose rows left the selection.
                api.save_draft({
                    'mode': 'common', 'message': 'Mensagem',
                    'variations': [{'id': 'draft', 'text': 'Mensagem'}],
                    'selected_group_urls': ['https://www.facebook.com/groups/9/'],
                })
                api.browser = Mock()
                api.browser.status.return_value = {'connected': True}
                api._apply_saved_cookies = Mock()
                blocked = api.start_queue()
                self.assertFalse(blocked['ok'])
                self.assertIn('seleção atual', blocked['error'])
            finally:
                api.close()


if __name__ == '__main__':
    unittest.main()
