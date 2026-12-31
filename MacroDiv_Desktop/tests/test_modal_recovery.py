import json
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macrodiv.automation import Publisher, PublishError
from macrodiv.browser import BrowserService
from macrodiv.logs import LogManager
from macrodiv.readiness import PageLoadTimeout, wait_for_page_ready


class ModalRecoveryTests(unittest.TestCase):
    def test_identity_fallback_is_not_a_second_validation_barrier(self):
        publisher = Publisher()
        page = Mock()
        page.url = "https://www.facebook.com/groups/123/"
        page.evaluate.side_effect = lambda expression, argument=None: (
            {"blocked": False} if "preflight" in expression else
            {"count": 2, "open": True, "activeComposer": True, "composerCount": 1, "blockingComposerCount": 1}
        )
        root = Mock(spec=["evaluate"])
        root.evaluate.side_effect = lambda expression, argument=None: (
            False if "busy" in expression else
            True if any(text in expression for text in ("isConnected", "closest", "activeComposerDialog")) else
            None
        )
        editor = Mock(spec=["evaluate"])
        button = Mock(spec=["evaluate", "is_visible", "is_enabled", "get_attribute"])
        button.evaluate.return_value = False
        button.is_visible.return_value = True
        button.is_enabled.return_value = True
        button.get_attribute.return_value = None
        publisher._composer = Mock(return_value=(root, editor))
        fallback_token = ("root", "editor")
        publisher._composer_token = Mock(return_value=fallback_token)
        publisher._root_handle = Mock(return_value=button)
        publisher.editor_writer = SimpleNamespace(read=lambda _editor: "mensagem")
        publisher._identity = Mock(side_effect=AssertionError("identity must not block fallback"))

        context = publisher._validate_common(
            page, {}, "mensagem", page.url, None, {"preview_required": False},
            allow_identity_fallback=True, identity_fallback_token=fallback_token,
        )
        self.assertEqual(context[-1], button)
        publisher._identity.assert_not_called()

        publisher._composer_token.return_value = ("replacement", "editor")
        with self.assertRaises(PublishError) as caught:
            publisher._validate_common(
                page, {}, "mensagem", page.url, None, {"preview_required": False},
                allow_identity_fallback=True, identity_fallback_token=fallback_token,
            )
        self.assertEqual(caught.exception.reason, "identity_missing")

    def test_identity_warning_allows_common_send_to_continue(self):
        log = Mock()
        publisher = Publisher(log_manager=log)
        page = Mock()
        page.url = "https://www.facebook.com/groups/123/"
        page.evaluate.side_effect = lambda expression, argument=None: (
            {"count": 2, "open": True} if "dialogState" in expression else {
                "modal_count": 2, "dialog_labels": ["Criar post"],
                "composer_found": True, "post_btn_enabled": True,
                "active_composer": True, "dialog_open": True,
            }
        )
        root, editor, button = object(), object(), object()
        publisher._open_common_composer = Mock(return_value=(root, editor))
        publisher._write_common_message = Mock()
        publisher._wait_composer = Mock(return_value=(root, editor))
        publisher._attach_media = Mock(return_value={
            "kind": "none", "photos": 0, "video": 0, "preview_required": False,
        })
        publisher._wait_identity = Mock(side_effect=PublishError("identity_missing", "sem autor"))
        publisher._identity_fallback_allowed = Mock(return_value=True)
        publisher._arm_baseline = Mock(return_value={"baseline": {"complete": True}, "verification": {}})
        publisher._validate_common = Mock(return_value=(root, editor, button))

        def click(page, item, state, validator, baseline, media, destination, timeout_ms, final_validator=None):
            validator()
            final_validator()
            return {"status": "incerto", "reason": "click_outcome_unconfirmed"}

        publisher._click_and_observe = Mock(side_effect=click)
        item = {"submission_id": "s", "group_url": page.url, "mode": "common"}
        state = {"url": page.url}
        result = publisher._publish_common(page, item, state, "mensagem", page.url, None)
        self.assertEqual(result["status"], "incerto")
        self.assertTrue(state["identity_fallback"])
        self.assertIsNone(publisher._arm_baseline.call_args.args[5])
        self.assertTrue(publisher._validate_common.call_args.kwargs["allow_identity_fallback"])
        self.assertTrue(any(call.args[1] == "aviso" for call in log.record.call_args_list))

    def test_opener_error_rechecks_and_retries_only_the_trigger(self):
        publisher = Publisher()
        page, opener, fresh = Mock(), Mock(), Mock()
        publisher._wait = Mock()
        publisher._wait_composer = Mock(return_value=None)
        publisher._dialog_state = Mock(return_value={"open": False})
        publisher._element = Mock(return_value=fresh)
        publisher._click_before_send = Mock()
        result = publisher._scroll_and_recheck_opener(
            page, opener, "composer_open_timeout_error", "não abriu",
        )
        self.assertIsNone(result)
        publisher._element.assert_called_once()
        publisher._click_before_send.assert_called_once_with(
            fresh, "composer_open_timeout_error", "não abriu",
        )

    def test_trigger_timeout_is_normalized_after_recovery(self):
        publisher = Publisher()
        page, opener = Mock(), Mock()
        publisher._click_before_send = Mock(side_effect=PublishError("composer_open_timeout", "timeout"))
        publisher._scroll_and_recheck_opener = Mock(return_value=None)
        publisher._dialog_state = Mock(return_value={"open": False})
        with self.assertRaises(PublishError) as caught:
            publisher._click_composer_trigger(page, opener, "não abriu")
        self.assertEqual(caught.exception.reason, "composer_open_timeout_error")
        publisher._scroll_and_recheck_opener.assert_called_once_with(
            page, opener, "composer_open_timeout_error", "não abriu",
        )

    def test_missing_composer_after_click_also_rechecks_trigger(self):
        publisher = Publisher()
        page, opener = Mock(), Mock()
        publisher._click_before_send = Mock()
        publisher._wait_composer = Mock(return_value=None)
        publisher._scroll_and_recheck_opener = Mock(return_value=None)
        publisher._dialog_state = Mock(return_value={"open": False})
        with self.assertRaises(PublishError) as caught:
            publisher._click_composer_trigger(page, opener, "não abriu")
        self.assertEqual(caught.exception.reason, "composer_open_timeout_error")
        publisher._scroll_and_recheck_opener.assert_called_once()

    def test_reload_limit_is_configurable_and_shared(self):
        page = Mock()
        page.wait_for_function.side_effect = [
            TimeoutError("Timeout 5000ms exceeded"),
            TimeoutError("Timeout 5000ms exceeded"),
            True,
        ]
        result = wait_for_page_ready(page, "composer", reload_attempts=2)
        self.assertIs(result, page)
        self.assertEqual(page.reload.call_count, 2)

        budget = [1]
        page = Mock()
        page.wait_for_function.side_effect = TimeoutError("Timeout 5000ms exceeded")
        with self.assertRaises(PageLoadTimeout):
            wait_for_page_ready(page, "composer", reload_attempts=2, reload_budget=budget)
        self.assertEqual(page.reload.call_count, 1)
        self.assertEqual(budget, [2])

    def test_pre_opener_wait_uses_shared_reload_budget_and_network_idle(self):
        publisher = Publisher(reload_attempts=1, page_ready_timeout_ms=1234)
        page = Mock()
        page.url = "https://www.facebook.com/groups/123/"
        publisher._composer = Mock(return_value=None)
        publisher._dialog_state = Mock(return_value={"open": False})
        state = {"reload_budget": [0]}
        with patch("macrodiv.automation.wait_for_page_ready") as ready:
            publisher._wait_before_opener(page, {"reload_attempts": 1}, state)
        kwargs = ready.call_args.kwargs
        self.assertIs(kwargs["reload_budget"], state["reload_budget"])
        self.assertTrue(kwargs["network_idle"])
        self.assertTrue(kwargs["allow_reload"])
        self.assertEqual(kwargs["timeout_ms"], 1234)

        state["allow_reload"] = False
        with patch("macrodiv.automation.wait_for_page_ready") as ready:
            publisher._wait_before_opener(page, {}, state)
        self.assertFalse(ready.call_args.kwargs["allow_reload"])

    def test_reload_reinjects_runtime_and_initial_timeout_uses_readiness(self):
        publisher = Publisher()
        page = Mock()
        page.url = "https://www.facebook.com/groups/123/"
        publisher._composer = Mock(return_value=None)
        publisher._dialog_state = Mock(return_value={"open": False})
        state = {"reload_budget": [0]}

        def reload_once(*args, **kwargs):
            kwargs["reload_budget"][0] += 1

        with patch("macrodiv.automation.wait_for_page_ready", side_effect=reload_once), \
                patch.object(publisher, "_inject") as inject:
            publisher._wait_before_opener(page, {}, state)
        inject.assert_called_once_with(page)

        publisher._composer = Mock(side_effect=TimeoutError("Timeout 5000ms exceeded"))
        with patch("macrodiv.automation.wait_for_page_ready") as ready:
            publisher._wait_before_opener(page, {}, {"reload_budget": [0]})
        ready.assert_called_once()

    def test_old_runtime_is_rejected_before_any_click(self):
        publisher = Publisher()
        publisher._runtime = Mock(return_value="")
        page = Mock()
        page.evaluate.side_effect = lambda expression, argument=None: (
            False if str(expression).startswith("!!(") else None
        )
        page.add_script_tag.side_effect = RuntimeError("CSP blocked")
        with self.assertRaises(PublishError) as caught:
            publisher._inject(page)
        self.assertEqual(caught.exception.reason, "runtime_incompatible")

    def test_reused_tab_preserves_shared_reload_budget(self):
        destination = "https://www.facebook.com/groups/123/"
        page = Mock()
        page.url = destination
        page.is_closed.return_value = False
        page.title.return_value = "Facebook"
        budget = [1]
        service = BrowserService.__new__(BrowserService)
        service._context = Mock()
        service._controlled = {"key": page}
        service._reload_budgets = {id(page): budget}
        with patch("macrodiv.browser.wait_for_page_ready") as ready:
            result = service.page_for_destination(
                destination, key="key", readiness="composer",
                reload_attempts=2, page_ready_timeout_ms=1234,
            )
        self.assertIs(result, page)
        self.assertIs(service.reload_budget_for(page), budget)
        self.assertFalse(service.reload_allowed_for(page))
        self.assertIs(ready.call_args.kwargs["reload_budget"], budget)
        self.assertFalse(ready.call_args.kwargs["allow_reload"])
        self.assertEqual(ready.call_args.kwargs["reload_attempts"], 2)
        self.assertEqual(ready.call_args.kwargs["timeout_ms"], 1234)

    def test_debug_json_is_whitelisted_and_redacted(self):
        with tempfile.TemporaryDirectory() as directory:
            logs = LogManager(directory)
            publisher = Publisher(log_manager=logs)
            state = {"debug_modal": {
                "modal_count": 2, "dialog_labels": ["Criar post", "cookie=abc"],
                "composer_found": True, "post_btn_enabled": True,
            }}
            result = {
                "reason": "identity_missing",
                "url": "https://www.facebook.com/groups/123/?token=secret",
                "modal": {"count": 2}, "error": "timeout token=secret",
                "motivo": "falha",
            }
            publisher._write_debug_modal({"group_url": result["url"]}, state, result)
            raw = logs.debug_modal_path.read_text(encoding="utf-8")
            payload = json.loads(raw)
            self.assertEqual(set(payload), {
                "url", "modal_count", "dialog_labels", "composer_found",
                "post_btn_enabled", "error", "reason",
            })
            self.assertEqual(payload["url"], "https://www.facebook.com/groups/123/")
            self.assertEqual(payload["modal_count"], 2)
            self.assertNotIn("secret", raw)
            self.assertNotIn("abc", raw)
            self.assertTrue(payload["composer_found"])
            self.assertTrue(payload["post_btn_enabled"])

    def test_debug_json_redacts_bare_and_json_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            logs = LogManager(directory)
            logs.write_debug_modal({
                "reason": "editor_missing", "url": "not-a-url?token=secret",
                "dialog_labels": ['{"token":"abc"}'], "error": "cookie abc",
            })
            raw = logs.debug_modal_path.read_text(encoding="utf-8")
            payload = json.loads(raw)
            self.assertIsNone(payload["url"])
            self.assertEqual(payload["error"], "[redacted]")
            self.assertNotIn("secret", raw)
            self.assertNotIn("abc", raw)

    def test_debug_is_written_even_if_result_log_fails(self):
        class Browser:
            def call(self, callback):
                raise PublishError("editor_missing", "editor ausente")

        with tempfile.TemporaryDirectory() as directory:
            logs = LogManager(directory)
            publisher = Publisher(log_manager=logs)

            def record(submission_id, event, **fields):
                if event == "resultado":
                    raise OSError("log unavailable")
                return {}

            logs.record = record
            with self.assertRaises(OSError):
                publisher.publish(Browser(), {"submission_id": "s", "group_url": "https://www.facebook.com/groups/123/"})
            payload = json.loads(logs.debug_modal_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["reason"], "editor_missing")

    def test_debug_json_is_not_written_for_unrelated_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            logs = LogManager(directory)
            self.assertIsNone(logs.write_debug_modal({"reason": "automation_error"}))
            self.assertIsNone(logs.write_debug_modal({"reason": "composer_open_timeout"}))
            self.assertFalse(logs.debug_modal_path.exists())


if __name__ == "__main__":
    unittest.main()
