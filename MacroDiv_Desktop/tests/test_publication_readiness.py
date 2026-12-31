import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macrodiv.automation import Publisher, PublishError
from macrodiv.browser import BrowserService
from macrodiv.logs import LogManager, normalize_modal
from macrodiv.readiness import PageLoadTimeout, goto_with_reload, wait_for_page_ready


class FakeReadyPage:
    def __init__(self, outcomes=None):
        self.outcomes = list(outcomes or [])
        self.waits = 0
        self.reloads = 0
        self.events = []
        self.url = "https://www.facebook.com/groups/1/"

    def wait_for_function(self, script, arg=None, timeout=None, polling=None):
        self.waits += 1
        self.events.append("wait")
        outcome = self.outcomes.pop(0) if self.outcomes else True
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def reload(self, **kwargs):
        self.reloads += 1
        self.events.append("reload")
        return SimpleNamespace(status=200)


class FakeNavigationPage(FakeReadyPage):
    def __init__(self, outcomes=None):
        super().__init__(outcomes)
        self.url = "about:blank"
        self.goto_calls = 0

    def goto(self, url, **kwargs):
        self.goto_calls += 1
        self.url = url
        raise TimeoutError("Timeout 60000ms exceeded")


class ReadinessTests(unittest.TestCase):
    def test_timeout_reloads_once_then_waits_for_real_dom(self):
        page = FakeReadyPage([TimeoutError("Timeout 5000ms exceeded"), True])
        result = wait_for_page_ready(page, "composer", reload_attempts=1)
        self.assertIs(result, page)
        self.assertEqual(page.reloads, 1)
        self.assertEqual(page.events, ["wait", "reload", "wait"])

    def test_reload_is_bounded_and_shared_with_navigation(self):
        page = FakeNavigationPage([TimeoutError("Timeout 5000ms exceeded")])
        budget = [0]
        goto_with_reload(page, "https://www.facebook.com/groups/1/", budget)
        self.assertEqual(budget, [1])
        self.assertEqual(page.reloads, 1)
        with self.assertRaises(PageLoadTimeout):
            wait_for_page_ready(page, "composer", reload_budget=budget, reload_attempts=1)
        self.assertEqual(page.reloads, 1)
        self.assertEqual(page.waits, 1)

    def test_reused_page_timeout_does_not_reload_a_draft(self):
        page = FakeReadyPage([TimeoutError("Timeout 5000ms exceeded")])
        with self.assertRaises(PageLoadTimeout):
            wait_for_page_ready(page, "composer", allow_reload=False)
        self.assertEqual(page.reloads, 0)

    def test_non_timeout_error_is_not_hidden_or_reloaded(self):
        page = FakeReadyPage([RuntimeError("DOM adapter failed")])
        with self.assertRaisesRegex(RuntimeError, "DOM adapter failed"):
            wait_for_page_ready(page, "group")
        self.assertEqual(page.reloads, 0)

    def test_destination_readiness_runs_before_return(self):
        page = DestinationPage()
        service = BrowserService.__new__(BrowserService)
        service._context = DestinationContext(page)
        service._controlled = {}
        destination = "https://www.facebook.com/groups/1/"
        with patch("macrodiv.browser.wait_for_page_ready") as ready:
            result = service.page_for_destination(destination, readiness="composer")
        self.assertIs(result, page)
        ready.assert_called_once()
        self.assertEqual(ready.call_args.args[1], "composer")
        self.assertTrue(ready.call_args.kwargs["allow_reload"])

    def test_reused_destination_waits_without_reloading(self):
        destination = "https://www.facebook.com/groups/1/"
        page = DestinationPage(destination)
        service = BrowserService.__new__(BrowserService)
        service._context = DestinationContext(page)
        service._controlled = {"key": page}
        with patch("macrodiv.browser.wait_for_page_ready") as ready:
            result = service.page_for_destination(destination, key="key", readiness="composer")
        self.assertIs(result, page)
        self.assertEqual(page.goto_calls, [])
        self.assertFalse(ready.call_args.kwargs["allow_reload"])

    def test_failed_initial_reload_does_not_try_a_fallback(self):
        page = ReloadFailurePage()
        service = BrowserService.__new__(BrowserService)
        first = "https://www.facebook.com/groups/1/"
        second = "https://www.facebook.com/groups/your_groups/"
        with self.assertRaises(PageLoadTimeout):
            service._goto_tool_page(page, first, fallback_urls=[second])
        self.assertEqual(page.goto_calls, [first])


class ModalLogTests(unittest.TestCase):
    def test_modal_fields_are_derived_from_observed_count(self):
        opened = normalize_modal({"count": 2})
        self.assertEqual((opened["open"], opened["closed"], opened["count"]), (True, False, 2))
        self.assertEqual(opened["reason"], "dialog_open")
        closed = normalize_modal({"open": False})
        self.assertEqual((closed["open"], closed["closed"], closed["count"]), (False, True, 0))
        self.assertEqual(closed["reason"], "dialog_closed")
        self.assertEqual(normalize_modal({"open": None, "count": None})["reason"], "not_observed")

    def test_jsonl_and_txt_share_normalized_modal_and_are_fsynced(self):
        with tempfile.TemporaryDirectory() as directory:
            logs = LogManager(directory)
            with patch("macrodiv.logs.os.fsync") as sync:
                entry = logs.record("sub-1", "resultado", modal={"count": 1})
            self.assertGreaterEqual(sync.call_count, 2)
            self.assertEqual(entry["reason"], "dialog_open")
            self.assertEqual(entry["modal"]["closed"], False)
            saved = logs.read_jsonl()[0]
            self.assertEqual(saved["modal"]["count"], 1)
            self.assertEqual(saved["modal"]["reason"], "dialog_open")
            text = logs.txt_path.read_text(encoding="utf-8")
            self.assertIn("modal_open=True", text)
            self.assertIn("modal_closed=False", text)
            self.assertIn("modal_count=1", text)
            self.assertIn("modal_reason=dialog_open", text)


class DestinationPage(FakeReadyPage):
    def __init__(self, url="about:blank"):
        super().__init__()
        self.url = url
        self.goto_calls = []

    def is_closed(self):
        return False

    def title(self):
        return "Facebook"

    def bring_to_front(self):
        return None

    def goto(self, url, **kwargs):
        self.goto_calls.append(url)
        self.url = url
        return SimpleNamespace(status=200)


class ReloadFailurePage(DestinationPage):
    def goto(self, url, **kwargs):
        self.goto_calls.append(url)
        self.url = url
        raise TimeoutError("Timeout 60000ms exceeded")

    def reload(self, **kwargs):
        raise TimeoutError("Timeout 60000ms exceeded during reload")


class DestinationContext:
    def __init__(self, page):
        self.page = page
        self.pages = []

    def new_page(self):
        self.pages.append(self.page)
        return self.page


class ClickElement:
    def __init__(self):
        self.calls = 0

    def click(self, **kwargs):
        self.calls += 1
        raise TimeoutError("Timeout 5000ms exceeded waiting for element")


class DialogPage:
    url = "https://www.facebook.com/groups/1/"

    def evaluate(self, expression, argument=None):
        if "dialogState" in expression:
            return {"count": 1, "open": True, "closed": False, "busy": False}
        raise AssertionError(expression)


class ObservationPage(DialogPage):
    def __init__(self, monitored, modal=None):
        self.monitored = monitored
        self.modal = modal or {"count": 0, "open": False, "closed": True}

    def evaluate(self, expression, argument=None):
        if ".wait(" in expression:
            return self.monitored
        if "dialogState" in expression:
            return self.modal
        if ".context()" in expression:
            return {"schema": 1}
        raise AssertionError(expression)


class MediaRoot:
    def __init__(self, counts):
        self.counts = counts

    def evaluate(self, expression, argument=None):
        if "isConnected" in expression:
            return True
        if "mediaCounts" in expression:
            return self.counts
        if "busy" in expression:
            return False
        raise AssertionError(expression)


class MediaManager:
    def __init__(self, path):
        self.path = path

    def resolve(self, reference):
        return self.path


class WaitPage:
    def wait_for_timeout(self, milliseconds):
        return None


class PublisherBarrierTests(unittest.TestCase):
    def test_preparation_timeout_has_specific_reason_and_no_final_click(self):
        element = ClickElement()
        with self.assertRaises(PublishError) as caught:
            Publisher._click_before_send(element, "composer_open_timeout", "não abriu")
        self.assertEqual(caught.exception.reason, "composer_open_timeout")
        self.assertEqual(caught.exception.status, "falha")
        self.assertEqual(element.calls, 1)

    def test_editor_write_timeout_has_specific_reason(self):
        publisher = Publisher()
        root, editor = Mock(), Mock()
        root.evaluate.return_value = True
        editor.evaluate.return_value = True
        publisher._wait_composer = lambda *args: (root, editor)
        publisher.editor_writer = SimpleNamespace(read=lambda editor: "")
        publisher._write_editor = Mock(side_effect=TimeoutError("Timeout 5000ms exceeded"))
        with self.assertRaises(PublishError) as caught:
            publisher._write_common_message(object(), "mensagem")
        self.assertEqual(caught.exception.reason, "editor_write_timeout")
        self.assertEqual(caught.exception.status, "falha")

    def test_raw_timeout_is_not_reported_as_generic_automation_error(self):
        result = Publisher()._error_result(
            {"submission_id": "s", "group_url": DialogPage.url},
            {"click_attempted": False}, TimeoutError("Timeout 5000ms exceeded"),
        )
        self.assertEqual(result["status"], "falha")
        self.assertEqual(result["reason"], "automation_timeout")

    def test_identity_wait_retries_the_active_dialog(self):
        publisher = Publisher()
        root = Mock()
        root.evaluate.return_value = True
        publisher._active_dialog_root = lambda page: root
        publisher._wait = lambda *args: None
        publisher._identity = Mock(side_effect=[
            PublishError("identity_missing", "ainda montando"),
            {"authorUrl": "https://www.facebook.com/perfil"},
        ])
        result = publisher._wait_identity(object(), root, attempts=2)
        self.assertEqual(result["authorUrl"], "https://www.facebook.com/perfil")
        self.assertEqual(publisher._identity.call_count, 2)

    def test_error_result_keeps_real_open_modal_snapshot(self):
        publisher = Publisher()
        state = {}
        publisher._capture_modal(DialogPage(), state)
        result = publisher._error_result(
            {"submission_id": "s", "group_url": DialogPage.url}, state,
            PublishError("editor_missing", "erro antes do clique"),
        )
        self.assertEqual(result["status"], "falha")
        self.assertEqual(result["modal"]["open"], True)
        self.assertEqual(result["modal"]["closed"], False)
        self.assertEqual(result["modal"]["count"], 1)
        self.assertEqual(result["modal"]["reason"], "dialog_open")

    def test_closed_modal_without_confirmation_remains_uncertain(self):
        publisher = Publisher()
        page = ObservationPage({"status": "incerto", "reason": "observation"})
        result = publisher._observe(
            page, {"submission_id": "s", "group_url": page.url},
            {"click_attempted": True, "click_known": True},
            {"complete": True}, {"kind": "none"}, page.url, 1,
        )
        self.assertEqual(result["status"], "incerto")
        self.assertEqual(result["reason"], "modal_closed_unconfirmed")
        self.assertEqual(result["modal"]["reason"], "dialog_closed")

    def test_unknown_modal_state_is_not_inferred_as_open(self):
        publisher = Publisher()
        page = ObservationPage(
            {"status": "sucesso", "reason": "confirmed", "evidence": {"kind": "own_post"}},
            modal={"open": None, "closed": None, "count": None},
        )
        result = publisher._observe(
            page, {"submission_id": "s", "group_url": page.url},
            {"click_attempted": True, "click_known": True},
            {"complete": True}, {"kind": "none"}, page.url, 1,
        )
        self.assertEqual(result["status"], "sucesso")
        self.assertIsNone(result["catalogConfirmation"]["dialogStillOpen"])

    def test_existing_matching_media_is_reused_without_another_upload(self):
        with tempfile.TemporaryDirectory() as directory:
            photo = Path(directory) / "foto.jpg"
            photo.write_bytes(b"fake image")
            publisher = Publisher(media_manager=MediaManager(photo))
            root = MediaRoot({"attachments": 1, "visual": 1})
            result = publisher._attach_media(
                WaitPage(), {"photos": [{"id": "p"}], "video": None}, root,
            )
            self.assertTrue(result["reused_existing"])
            self.assertEqual(result["counts"], {"attachments": 1, "visual": 1})

    def test_existing_media_count_mismatch_stops_before_upload(self):
        with tempfile.TemporaryDirectory() as directory:
            photo = Path(directory) / "foto.jpg"
            photo.write_bytes(b"fake image")
            publisher = Publisher(media_manager=MediaManager(photo))
            root = MediaRoot({"attachments": 2, "visual": 2})
            with self.assertRaises(PublishError) as caught:
                publisher._attach_media(
                    WaitPage(), {"photos": [{"id": "p"}], "video": None}, root,
                )
            self.assertEqual(caught.exception.reason, "media_conflict")


if __name__ == "__main__":
    unittest.main()
