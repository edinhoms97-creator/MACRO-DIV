import sys
import tempfile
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


class DesktopApiTests(unittest.TestCase):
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


if __name__ == '__main__':
    unittest.main()
