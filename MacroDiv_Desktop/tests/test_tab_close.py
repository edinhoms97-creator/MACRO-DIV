import tempfile
import unittest

from macrodiv.automation import Publisher
from macrodiv.logs import LogManager

DESTINATION = "https://www.facebook.com/groups/123/"
ITEM = {"submission_id": "s1", "group_url": DESTINATION, "mode": "common", "message": "Oi"}


class FakePage:
    def __init__(self, close_works=True, url=DESTINATION):
        self.url = url
        self.closed = False
        self.close_calls = 0
        self.close_works = close_works

    def is_closed(self):
        return self.closed

    def close(self):
        self.close_calls += 1
        if self.close_works:
            self.closed = True

    def wait_for_timeout(self, milliseconds):
        return None


class FakeService:
    def __init__(self, page):
        self.page = page
        self._controlled = {"key": page}

    def page_for_destination(self, destination, **kwargs):
        return self.page

    def reload_budget_for(self, page):
        return [0]

    def reload_allowed_for(self, page):
        return False


class TabCloseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.logs = LogManager(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def publisher(self):
        publisher = Publisher(log_manager=self.logs)
        publisher._wait = lambda page, ms: None
        return publisher

    def test_group_tab_is_closed_after_success_and_control_map_is_cleared(self):
        publisher = self.publisher()
        publisher._execute_page_body = lambda *args: {"status": "sucesso", "ok": True}
        page = FakePage()
        service = FakeService(page)
        state = publisher._new_state(ITEM)
        publisher._publish(service, ITEM, state, None)
        self.assertTrue(page.closed)
        self.assertEqual(page.close_calls, 1)
        self.assertEqual(service._controlled, {})
        self.assertTrue(state["_tab_closed"])
        self.assertIn("group_tab_closed", (self.logs.jsonl_path and open(self.logs.jsonl_path, encoding="utf-8").read()))

    def test_group_tab_is_closed_after_failure(self):
        publisher = self.publisher()

        def boom(*args):
            raise RuntimeError("falhou no composer")

        publisher._execute_page_body = boom
        page = FakePage()
        service = FakeService(page)
        state = publisher._new_state(ITEM)
        with self.assertRaises(RuntimeError):
            publisher._publish(service, ITEM, state, None)
        self.assertTrue(page.closed)
        self.assertEqual(page.close_calls, 1)
        self.assertEqual(service._controlled, {})
        self.assertEqual(page.url, DESTINATION)

    def test_unconfirmed_close_is_logged_without_raising(self):
        publisher = self.publisher()
        publisher._execute_page_body = lambda *args: {"status": "sucesso", "ok": True}
        page = FakePage(close_works=False)
        service = FakeService(page)
        state = publisher._new_state(ITEM)
        result = publisher._publish(service, ITEM, state, None)
        self.assertEqual(result["status"], "sucesso")
        body = open(self.logs.jsonl_path, encoding="utf-8").read()
        self.assertIn("group_tab_close_unconfirmed", body)

    def test_next_group_opens_only_after_the_previous_tab_is_closed(self):
        """A serialized loop never has two group tabs open at the same time."""
        publisher = self.publisher()
        publisher._execute_page_body = lambda page, item, state, cancel: {"status": "sucesso", "ok": True}

        class LoopService(FakeService):
            def __init__(self):
                super().__init__(FakePage())
                self.live = []
                self.pages = []

            def page_for_destination(self, destination, **kwargs):
                # Opening the next group tab is only allowed once every
                # previous tab is closed.
                still_open = [tab for tab in self.pages if not tab.closed]
                if still_open:
                    raise AssertionError("previous group tab was still open")
                page = FakePage(url=destination)
                self.pages.append(page)
                self.live.append(page)
                self.page = page
                self._controlled = {"key": page}
                return page

            def reload_budget_for(self, page):
                return [0]

            def reload_allowed_for(self, page):
                return False

        service = LoopService()
        for index in (1, 2, 3):
            item = {"submission_id": f"s{index}", "group_url": f"https://www.facebook.com/groups/{index}/",
                    "mode": "common", "message": "Oi"}
            state = publisher._new_state(item)
            publisher._publish(service, item, state, None)
            self.assertTrue(service.page.closed)
        self.assertEqual([tab.close_calls for tab in service.pages], [1, 1, 1])


if __name__ == "__main__":
    unittest.main()
