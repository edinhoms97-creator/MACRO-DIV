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


class DesktopEntrypointTests(unittest.TestCase):
    def test_window_uses_file_uri_and_disables_http_server(self):
        fake_webview = types.ModuleType('webview')
        captured = {}
        fake_api = types.SimpleNamespace(close=lambda: None)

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
        module = types.ModuleType('webview')
        module.windows = [window] if window is not None else []
        module.file_dialog = types.SimpleNamespace(SAVE_FILE='save')
        return module

    def test_download_log_saves_and_returns_the_real_path(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, asset_dir=Path(__file__).resolve().parents[1], defer_startup=True)
            api.logs.record('sub-1', 'resultado', reason='teste')
            target = Path(directory) / 'saved.txt'
            window = Mock()
            # pywebview versions may return either a path string or a list.
            window.create_file_dialog.return_value = str(target)
            with patch.dict(sys.modules, {'webview': self.fake_webview(window)}):
                result = api.download_log('TXT')
            self.assertTrue(result['ok'], result)
            self.assertEqual(result['path'], str(target))
            self.assertEqual(target.read_bytes(), api.logs.txt_path.read_bytes())
            window.create_file_dialog.assert_called_once()
            api.close()

    def test_download_log_reports_cancellation_and_write_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, asset_dir=Path(__file__).resolve().parents[1], defer_startup=True)
            api.logs.record('sub-1', 'resultado', reason='teste')
            cancelled_window = Mock()
            cancelled_window.create_file_dialog.return_value = None
            with patch.dict(sys.modules, {'webview': self.fake_webview(cancelled_window)}):
                cancelled = api.download_log('txt')
            self.assertFalse(cancelled['ok'])
            self.assertTrue(cancelled['cancelled'])
            self.assertIn('cancelado', cancelled['error'])

            missing_window = self.fake_webview(None)
            with patch.dict(sys.modules, {'webview': missing_window}):
                missing = api.download_log('txt')
            self.assertFalse(missing['ok'])
            self.assertIn('janela', missing['error'])

            failed_window = Mock()
            failed_window.create_file_dialog.return_value = [str(Path(directory) / 'missing' / 'log.txt')]
            with patch.dict(sys.modules, {'webview': self.fake_webview(failed_window)}):
                failed = api.download_log('txt')
            self.assertFalse(failed['ok'])
            self.assertIn('Não foi possível salvar o log', failed['error'])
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


if __name__ == '__main__':
    unittest.main()
