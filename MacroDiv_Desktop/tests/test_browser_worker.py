import sys
import threading
import types
import unittest
from unittest.mock import patch

from macrodiv.browser import BrowserService


class FakeContext:
    def __init__(self):
        self._pages = []

    @property
    def pages(self):
        if threading.current_thread().name != 'macrodiv-playwright':
            raise AssertionError('Playwright context accessed outside its worker')
        return self._pages

    def set_default_timeout(self, value):
        return None


class FakeBrowser:
    def __init__(self, context):
        self._contexts = [context]

    @property
    def contexts(self):
        if threading.current_thread().name != 'macrodiv-playwright':
            raise AssertionError('Playwright browser accessed outside its worker')
        return self._contexts


class FakePlaywright:
    def __init__(self):
        self.context = FakeContext()
        self.browser = FakeBrowser(self.context)
        self.chromium = types.SimpleNamespace()

    def start(self):
        return self

    def stop(self):
        return None


class BrowserWorkerTests(unittest.TestCase):
    def test_status_snapshot_does_not_touch_playwright_objects_on_ui_thread(self):
        fake = FakePlaywright()
        playwright_module = types.ModuleType('playwright')
        sync_module = types.ModuleType('playwright.sync_api')
        sync_module.sync_playwright = lambda: fake
        playwright_module.sync_api = sync_module
        with patch.dict(sys.modules, {'playwright': playwright_module, 'playwright.sync_api': sync_module}):
            service = BrowserService()
            try:
                caller = threading.current_thread().ident
                result = service.call(lambda current: {'worker': threading.current_thread().ident})
                self.assertNotEqual(caller, result['worker'])
                # This must be a cached snapshot; FakeContext/FakeBrowser would
                # raise if status() touched them on the calling thread.
                status = service.status()
                self.assertFalse(status['connected'])
                self.assertTrue(status['playwright_available'])
            finally:
                service.close()


if __name__ == '__main__':
    unittest.main()
