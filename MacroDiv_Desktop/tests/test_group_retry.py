import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from macrodiv.automation import (
    GROUP_PUBLICATION_BUDGET_SECONDS,
    Publisher,
    PublishError,
    publicar_grupo_com_retentativa,
)
from macrodiv.logs import LogManager
from macrodiv.queue import QueueManager


DESTINATION = "https://www.facebook.com/groups/123/"


class ModalRoot:
    def __init__(self, present):
        self.present = present

    def evaluate(self, expression, argument=None):
        return self.present


class ModalPage:
    url = DESTINATION

    def __init__(self, modal=None):
        self.modal = modal or {"open": False, "closed": True, "count": 0}
        self.waits = []

    def evaluate(self, expression, argument=None):
        if "dialogState" in expression:
            return self.modal
        raise AssertionError(expression)

    def wait_for_timeout(self, milliseconds):
        self.waits.append(milliseconds)


class ClickButton:
    def __init__(self, fail=False):
        self.fail = fail
        self.clicks = 0

    def bounding_box(self):
        return {"x": 1, "y": 2, "width": 100, "height": 40}

    def evaluate(self, expression, argument=None):
        return "token"

    def click(self, **kwargs):
        self.clicks += 1
        if self.fail:
            raise RuntimeError("resposta perdida")


class GroupRetryTests(unittest.TestCase):
    def test_budget_is_120_seconds_and_starts_after_editor_write(self):
        publisher = Publisher()
        with patch("macrodiv.automation.time.monotonic", return_value=100.0):
            state = {}
            publisher._start_group_budget(state)
        self.assertEqual(state["group_deadline"], 100.0 + GROUP_PUBLICATION_BUDGET_SECONDS)
        self.assertEqual(GROUP_PUBLICATION_BUDGET_SECONDS, 120)
        self.assertEqual(state["group_budget_started_after"], "editor_write_confirmed")

        page = Mock()
        page.url = DESTINATION
        root, editor = Mock(), Mock()
        root.evaluate.return_value = True
        editor.evaluate.return_value = True
        events = []
        publisher._open_common_composer = Mock(return_value=(root, editor))
        publisher._write_common_message = Mock(side_effect=lambda *args: events.append("write"))
        publisher._start_group_budget = Mock(side_effect=lambda state: events.append("budget"))
        publisher._wait_composer = Mock(return_value=(root, editor))
        publisher._attach_media = Mock(return_value={"kind": "none", "photos": 0, "video": 0, "preview_required": False})
        publisher._wait_identity = Mock(side_effect=PublishError("identity_missing", "sem autor"))
        publisher._click_and_observe = Mock(return_value={"status": "incerto"})
        publisher._publish_common(
            page, {"submission_id": "s", "group_url": DESTINATION, "mode": "common"},
            {"url": DESTINATION}, "mensagem", DESTINATION, None,
        )
        self.assertEqual(events, ["write", "budget"])

    def test_slow_dialog_read_uses_prewrite_readiness(self):
        publisher = Publisher()
        page = Mock()
        state = {"reload_budget": [0]}
        publisher._wait_composer = Mock(side_effect=[None, None])
        publisher._dialog_state = Mock(side_effect=[
            TimeoutError("Timeout 5000ms exceeded"), {"open": False},
        ])
        publisher._wait_before_opener = Mock()
        publisher._element = Mock(return_value=None)
        result = publisher._open_common_composer(page, "common", {}, state)
        self.assertIsNone(result)
        publisher._wait_before_opener.assert_called_once_with(page, {}, state)

    def test_reload_is_forbidden_after_the_modal_write(self):
        publisher = Publisher()
        page = Mock()
        state = {"group_budget_started": True, "reload_budget": [0]}
        with patch("macrodiv.automation.wait_for_page_ready") as ready:
            with self.assertRaises(PublishError) as caught:
                publisher._wait_before_opener(page, {}, state)
        self.assertEqual(caught.exception.reason, "reload_after_write_forbidden")
        ready.assert_not_called()
        page.reload.assert_not_called()

    def test_execute_page_passes_the_six_backend_values(self):
        publisher = Publisher()
        publisher._inject = Mock()
        publisher._capture_modal = Mock()
        page = Mock()
        page.url = DESTINATION
        page.evaluate.return_value = {"blocked": False}
        item = {
            "submission_id": "sub-1", "group_url": DESTINATION, "mode": "common",
            "message": "mensagem", "photos": [], "video": None,
        }
        state = publisher._new_state(item)
        with patch("macrodiv.automation.publicar_grupo_com_retentativa", return_value={"status": "incerto"}) as function:
            publisher._execute_page(page, item, state, None)
        args = function.call_args.args
        self.assertEqual(len(args), 6)
        self.assertIs(args[0], page)
        self.assertEqual(args[1], DESTINATION)
        self.assertEqual(args[2], "mensagem")
        self.assertEqual(args[3], {"photos": [], "video": None})
        self.assertIsNone(args[4])
        self.assertEqual(args[5], "sub-1")

    def test_direct_page_uses_prewrite_readiness_with_reload_policy(self):
        publisher = Publisher()
        publisher._inject = Mock()
        publisher._capture_modal = Mock()
        page = Mock()
        page.url = DESTINATION
        page.evaluate.return_value = {"blocked": False}
        item = {
            "submission_id": "sub-direct", "group_url": DESTINATION, "mode": "common",
            "message": "mensagem", "photos": [], "video": None,
        }
        state = publisher._new_state(item)
        state.update({"direct_page": True, "allow_reload": True})
        with patch("macrodiv.automation.wait_for_page_ready") as ready, patch(
            "macrodiv.automation.publicar_grupo_com_retentativa", return_value={"status": "incerto"},
        ):
            publisher._execute_page(page, item, state, None)
        self.assertEqual(ready.call_args.args[1], "composer")
        self.assertTrue(ready.call_args.kwargs["allow_reload"])
        self.assertIs(ready.call_args.kwargs["reload_budget"], state["reload_budget"])

    def test_modal_close_is_success_and_open_modal_is_uncertain(self):
        publisher = Publisher()
        item = {"submission_id": "s", "group_url": DESTINATION}
        baseline = {"complete": True, "kind": "modal_close", "identity_ok": False}
        closed_state = {
            "click_attempted": True, "click_known": True,
            "modal_root": ModalRoot(False), "modal": {"open": True},
        }
        result = publisher._observe_group_modal(
            ModalPage(), item, closed_state, baseline, DESTINATION, 0,
        )
        self.assertEqual(result["status"], "sucesso")
        self.assertFalse(result["baseline"]["identity_ok"])
        self.assertEqual(QueueManager._validate_result(item, result)["status"], "sucesso")

        open_state = {
            "click_attempted": True, "click_known": True,
            "modal_root": ModalRoot(True), "modal": {"open": True},
        }
        result = publisher._observe_group_modal(
            ModalPage({"open": True, "closed": False, "count": 1}),
            item, open_state, baseline, DESTINATION, 0,
        )
        self.assertEqual(result["status"], "incerto")
        self.assertEqual(result["reason"], "modal_close_timeout")
        self.assertEqual(QueueManager._validate_result(item, result)["status"], "incerto")

    def test_missing_exact_handle_never_confirms_closure(self):
        publisher = Publisher()
        state = {"click_attempted": True, "click_known": True}
        result = publisher._observe_group_modal(
            ModalPage(), {"submission_id": "s"}, state,
            {"complete": True, "kind": "modal_close"}, DESTINATION, 0,
        )
        self.assertEqual(result["status"], "incerto")
        self.assertEqual(result["reason"], "modal_close_timeout")
        self.assertFalse(result["evidence"]["dialogClosed"])

    def test_remount_is_not_closure_but_inert_overlay_is_ignored(self):
        publisher = Publisher()
        item = {"submission_id": "s", "group_url": DESTINATION}
        baseline = {"complete": True, "kind": "modal_close", "identity_ok": False}
        remount_state = {
            "click_attempted": True, "click_known": True, "modal_root": ModalRoot(False),
        }
        remount_page = ModalPage({
            "open": True, "closed": False, "count": 1,
            "activeComposer": True, "composerCount": 1,
        })
        result = publisher._observe_group_modal(remount_page, item, remount_state, baseline, DESTINATION, 0)
        self.assertEqual(result["status"], "incerto")

        overlay_state = {
            "click_attempted": True, "click_known": True, "modal_root": ModalRoot(False),
        }
        overlay_page = ModalPage({
            "open": True, "closed": False, "count": 1,
            "activeComposer": False, "composerCount": 0,
        })
        result = publisher._observe_group_modal(overlay_page, item, overlay_state, baseline, DESTINATION, 0)
        self.assertEqual(result["status"], "sucesso")

    def test_expired_budget_prevents_the_final_click(self):
        publisher = Publisher()
        button = ClickButton()
        context = (ModalRoot(True), object(), button)
        item = {"submission_id": "s", "group_url": DESTINATION}
        state = {
            "click_attempted": False, "click_known": False,
            "group_deadline": time.monotonic() - 1,
        }
        with self.assertRaises(PublishError) as caught:
            publisher._click_and_observe(
                ModalPage(), item, state, lambda: context,
                {"complete": True, "kind": "modal_close"}, {"kind": "none"},
                DESTINATION, group_modal_close=True,
            )
        self.assertEqual(caught.exception.reason, "group_budget_exceeded")
        self.assertEqual(caught.exception.status, "falha")
        self.assertEqual(button.clicks, 0)

    def test_lost_click_response_is_observed_without_a_second_click(self):
        publisher = Publisher()
        page = ModalPage()
        root, editor = ModalRoot(False), object()
        button = ClickButton(fail=True)
        context = (root, editor, button)
        publisher._stabilize = Mock(return_value=(context, button.bounding_box(), "token"))
        item = {"submission_id": "s", "group_url": DESTINATION}
        baseline = {"complete": True, "kind": "modal_close", "identity_ok": False}
        state = {
            "click_attempted": False, "click_known": False,
            "group_deadline": time.monotonic() + 120,
        }
        result = publisher._click_and_observe(
            page, item, state, lambda: context, baseline, {"kind": "none"},
            DESTINATION, timeout_ms=1000, group_modal_close=True,
        )
        self.assertEqual(button.clicks, 1)
        self.assertEqual(result["status"], "sucesso")
        self.assertFalse(result["click_known"])
        self.assertEqual(QueueManager._validate_result(item, result)["status"], "sucesso")

    def test_open_modal_after_click_is_incerto_and_never_retried(self):
        publisher = Publisher()
        page = ModalPage({"open": True, "closed": False, "count": 1})
        root, editor = ModalRoot(True), object()
        button = ClickButton()
        context = (root, editor, button)
        publisher._stabilize = Mock(return_value=(context, button.bounding_box(), "token"))
        item = {"submission_id": "s", "group_url": DESTINATION}
        baseline = {"complete": True, "kind": "modal_close", "identity_ok": False}
        state = {"click_attempted": False, "click_known": False}
        result = publisher._click_and_observe(
            page, item, state, lambda: context, baseline, {"kind": "none"},
            DESTINATION, timeout_ms=0, group_modal_close=True,
        )
        self.assertEqual(button.clicks, 1)
        self.assertEqual(result["status"], "incerto")
        self.assertEqual(result["reason"], "modal_close_timeout")

    def test_public_function_accepts_paths_and_writes_both_log_files(self):
        with tempfile.TemporaryDirectory() as directory:
            logs = LogManager(directory)
            publisher = Publisher(log_manager=logs)
            result = {
                "status": "incerto", "reason": "modal_close_timeout", "attempt": 1,
                "url": DESTINATION, "destination": DESTINATION,
                "modal": {"open": True, "closed": False, "count": 1},
            }
            publisher._execute_page = Mock(return_value=result)
            item = {
                "submission_id": "sub-log", "group_url": DESTINATION,
                "mode": "common", "message": "mensagem", "photos": [], "video": None,
            }
            returned = publisher.publish_on_page(ModalPage(), item)
            self.assertIs(returned, result)
            jsonl = Path(logs.jsonl_path).read_text(encoding="utf-8")
            text = Path(logs.txt_path).read_text(encoding="utf-8")
            self.assertIn("sub-log", jsonl)
            self.assertIn("sub-log", text)
            self.assertIn("modal_close_timeout", jsonl)

            # The standalone entry point accepts the same six values and a
            # simple path list; its browser preparation is mocked here.
            with patch("macrodiv.automation.Publisher.publish_on_page", return_value=result) as publish:
                publicar_grupo_com_retentativa(
                    ModalPage(), DESTINATION, "mensagem", [], directory, "sub-direct",
                )
            direct_item = publish.call_args.args[1]
            self.assertEqual(direct_item["submission_id"], "sub-direct")
            self.assertEqual(direct_item["photos"], [])


if __name__ == "__main__":
    unittest.main()
