"""Safe Facebook publishing through Playwright/CDP.

The important safety invariant is at the bottom of this module: once the final
native click is attempted, there is no DOM fallback and no second click. An
unknown outcome remains uncertain and the controlled tab is left for review.
"""
from __future__ import annotations

import time
import uuid
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Callable

from .logs import DEBUG_MODAL_REASONS, LogManager, normalize_modal
from .publisher_text import EditorWriteError, EditorWriter, prepare_message, same_editor_text
from .readiness import PageLoadTimeout, is_page_timeout, wait_for_page_ready
from .urls import group_base_url, normalize_mode, same_destination, same_group, validate_listing
from .variations import MAX_IMAGE_BYTES, MAX_VIDEO_BYTES

PAGE_DIR = Path(__file__).resolve().parent / "page"
RUNTIME_FILES = ("shared.js", "verification.js", "evidence.js", "feed-reader.js", "dom.js")
TRANSIENT_REASONS = {
    "modal_missing", "modal_changed", "secondary_dialog", "busy",
    "button_missing", "button_disabled", "button_timeout", "geometry_unavailable",
    "composer_open_timeout", "trigger_timeout", "identity_missing",
}

# The queue owns one submission_id per group.  This budget bounds only the
# work after the editor write has been confirmed; it is not a license to click
# Postar/Publicar again after an uncertain click.
GROUP_PUBLICATION_BUDGET_SECONDS = 120
GROUP_PUBLICATION_POLL_MS = 250

# Internal queue/page state is kept out of the public six-argument contract.
# Context variables also make the handoff safe if another queue is started in
# a different thread while a group is being prepared.
_GROUP_PUBLICATION_CONTEXT = ContextVar("macrodiv_group_publication", default=None)


class _AttachmentResolver:
    """Resolve file paths supplied by the standalone group-publication API.

    Desktop queue items normally use MediaManager references.  The public
    function also accepts paths so it can be used by backend callers without
    constructing a MediaManager.  No path is ever used as a DOM selector or as
    a fallback editor.
    """

    @staticmethod
    def resolve(reference: Any) -> Path:
        if isinstance(reference, dict):
            reference = reference.get("path") or reference.get("file") or reference.get("source")
        if reference is None:
            raise ValueError("O anexo não informa um arquivo local.")
        path = Path(reference).expanduser()
        if not path.is_file():
            raise FileNotFoundError(f"O anexo não foi encontrado: {path}")
        return path.resolve()


def _attachment_fields(anexos: Any, video: Any = None) -> tuple[list[Any], Any]:
    """Accept both queue media references and a simple list of file paths."""
    if isinstance(anexos, dict):
        video = anexos.get("video", video)
        photos = anexos.get("photos", anexos.get("media", [])) or []
    elif anexos is None:
        photos = []
    elif isinstance(anexos, (list, tuple)):
        photos = list(anexos)
    else:
        photos = [anexos]
    if not isinstance(photos, list):
        raise ValueError("A lista de anexos é inválida.")
    return photos, video


class PublishError(RuntimeError):
    def __init__(self, reason: str, message: str, status: str = "falha", restriction: bool = False):
        super().__init__(message)
        self.reason = reason
        self.message = message
        self.status = status
        self.restriction = restriction


def same_geometry(first: dict[str, Any] | None, second: dict[str, Any] | None) -> bool:
    if not first or not second:
        return False
    try:
        return all(float(first[key]) == float(second[key]) for key in ("x", "y", "width", "height"))
    except (KeyError, TypeError, ValueError):
        return False


def _now_ms() -> int:
    return int(time.time() * 1000)


class Publisher:
    def __init__(self, log_manager=None, media_manager=None, runtime_dir: str | Path | None = None, editor_writer=None, reload_attempts: int = 1, page_ready_timeout_ms: int = 45000):
        self.log = log_manager
        self.media = media_manager
        self.runtime_dir = Path(runtime_dir) if runtime_dir else PAGE_DIR
        self.reload_attempts = max(0, int(reload_attempts))
        self.page_ready_timeout_ms = max(1000, int(page_ready_timeout_ms))
        # Text preparation/editor I/O is a separate domain adapter.  The
        # Publisher still owns stability, final validation and the single click.
        self.editor_writer = editor_writer or EditorWriter()
        self._runtime_cache: dict[str, str] = {}

    @staticmethod
    def prepare_message(value: Any) -> str:
        """Prepare content before any browser action, without link rewriting."""
        return prepare_message(value)

    def _write_editor(self, editor, message: str) -> str:
        return self.editor_writer.write(editor, message)

    def _confirm_editor(self, editor, message: str) -> bool:
        return self.editor_writer.confirmed(editor, message)

    def _runtime(self, name: str) -> str:
        if name not in self._runtime_cache:
            self._runtime_cache[name] = (self.runtime_dir / name).read_text(encoding="utf-8")
        return self._runtime_cache[name]

    def _inject(self, page) -> None:
        ready_expression = "!!(globalThis.MacroDiv && globalThis.IIEvidence && globalThis.IIFeedReader && globalThis.IIVerification && globalThis.MacroDiv.runtimeVersion === 'active-dialog-v2' && globalThis.IIEvidence.runtimeVersion === 'identity-active-dialog-v2' && typeof globalThis.MacroDiv.activeComposerDialog === 'function' && typeof globalThis.MacroDiv.modalDiagnostics === 'function')"
        try:
            ready = page.evaluate(ready_expression)
        except Exception:
            ready = False
        if ready:
            return
        for name in RUNTIME_FILES:
            source = self._runtime(name)
            try:
                page.add_script_tag(content=source)
            except Exception:
                # Playwright script injection can be affected by a page CSP.
                # evaluate executes in the page's main world without a server or
                # extension isolated world and is the safe fallback here.
                page.evaluate(source)
        try:
            ready = page.evaluate(ready_expression)
        except Exception:
            ready = False
        if not ready:
            raise PublishError(
                "runtime_incompatible",
                "O runtime de seleção de dialog não foi carregado; nenhum clique foi feito.",
            )

    @staticmethod
    def _element(page, expression: str, argument: Any = None):
        handle = page.evaluate_handle(expression) if argument is None else page.evaluate_handle(expression, argument)
        return handle.as_element()

    @staticmethod
    def _wait(page, milliseconds: int) -> None:
        page.wait_for_timeout(max(0, int(milliseconds)))

    @staticmethod
    def _new_state(item: dict[str, Any]) -> dict[str, Any]:
        return {
            "click_attempted": False, "click_known": False,
            "url": item.get("group_url"), "reload_budget": [0],
        }

    def _start_group_budget(self, state: dict[str, Any]) -> None:
        """Start the 120 s budget only after the modal text is confirmed."""
        if state.get("group_deadline") is not None:
            return
        started = time.monotonic()
        state["group_budget_started_at"] = started
        state["group_deadline"] = started + GROUP_PUBLICATION_BUDGET_SECONDS
        state["group_budget_started_after"] = "editor_write_confirmed"
        state["group_budget_started"] = True

    def _group_remaining_ms(self, state: dict[str, Any], default_ms: int) -> int:
        deadline = state.get("group_deadline")
        if deadline is None:
            return max(0, int(default_ms))
        remaining = int((float(deadline) - time.monotonic()) * 1000)
        return max(0, min(max(0, int(default_ms)), remaining))

    def _group_ensure_budget(self, state: dict[str, Any]) -> None:
        if state.get("group_deadline") is None:
            return
        if self._group_remaining_ms(state, GROUP_PUBLICATION_BUDGET_SECONDS * 1000) <= 0:
            clicked = bool(state.get("click_attempted"))
            raise PublishError(
                "group_budget_exceeded",
                (
                    "O tempo de 120 s terminou depois do clique; a publicação fica incerta e nenhum novo clique será feito."
                    if clicked else
                    "O tempo de 120 s terminou antes do clique; nenhum envio foi acionado."
                ),
                status="incerto" if clicked else "falha",
            )

    def _group_wait(self, page, state: dict[str, Any], milliseconds: int) -> int:
        """Wait no longer than the remaining group budget and return the wait."""
        wait_ms = min(max(0, int(milliseconds)), self._group_remaining_ms(state, milliseconds))
        if wait_ms:
            self._wait(page, wait_ms)
        return wait_ms

    def _group_operation_timeout(self, state: dict[str, Any] | None, default_ms: int) -> int:
        if state is None or state.get("group_deadline") is None:
            return max(0, int(default_ms))
        self._group_ensure_budget(state)
        remaining = self._group_remaining_ms(state, default_ms)
        if remaining <= 0:
            self._group_ensure_budget(state)
        return remaining

    @staticmethod
    def _media_deadline(state: dict[str, Any] | None, seconds: int) -> float:
        deadline = time.monotonic() + seconds
        if state is not None and state.get("group_deadline") is not None:
            deadline = min(deadline, float(state["group_deadline"]))
        return deadline

    @staticmethod
    def _media_iterations(deadline: float, interval_ms: int = 400) -> int:
        remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
        return max(1, remaining_ms // max(1, interval_ms) + 2)

    def _modal_diagnostics(self, page) -> dict[str, Any]:
        """Read only safe, rendered modal metadata for failure diagnostics."""
        if page is None:
            return {"modal_count": None, "dialog_labels": [], "composer_found": False, "post_btn_enabled": False}
        try:
            value = page.evaluate("() => window.MacroDiv.modalDiagnostics()")
            if isinstance(value, dict):
                return value
        except Exception:
            pass
        # Do not substitute the old dialog snapshot: it cannot distinguish an
        # empty overlay from the active composer and must fail closed.
        return {"modal_count": None, "dialog_labels": [], "composer_found": False, "post_btn_enabled": False}

    def _capture_debug_modal(self, page, state: dict[str, Any]) -> dict[str, Any]:
        diagnostics = self._modal_diagnostics(page)
        diagnostics["url"] = getattr(page, "url", None) or state.get("url")
        state["debug_modal"] = diagnostics
        return diagnostics

    def _write_debug_modal(self, item: dict[str, Any], state: dict[str, Any], result: dict[str, Any]) -> None:
        reason = result.get("reason")
        if not self.log or reason not in DEBUG_MODAL_REASONS:
            return
        if result.get("ok") is True or result.get("status") == "sucesso":
            return
        diagnostics = state.get("debug_modal") if isinstance(state.get("debug_modal"), dict) else {}
        modal = result.get("modal") if isinstance(result.get("modal"), dict) else {}
        modal_count = diagnostics.get("modal_count")
        if modal_count is None:
            modal_count = modal.get("count")
        payload = {
            "url": result.get("url") or item.get("group_url"),
            "modal_count": modal_count,
            "dialog_labels": diagnostics.get("dialog_labels") or modal.get("dialog_labels") or [],
            "composer_found": diagnostics.get("composer_found") is True,
            "post_btn_enabled": diagnostics.get("post_btn_enabled") is True,
            "error": result.get("error") or result.get("motivo") or "",
            "reason": reason,
        }
        try:
            writer = getattr(self.log, "write_debug_modal", None)
            if writer is not None:
                writer(payload)
        except Exception as exc:
            # Diagnostic I/O must not change a known publication outcome.
            state["debug_error"] = str(exc)

    def _wait_before_opener(self, page, item: dict[str, Any], state: dict[str, Any]) -> None:
        """Stabilize the group before opening a modal, never reload a draft."""
        if state.get("group_budget_started"):
            raise PublishError(
                "reload_after_write_forbidden",
                "O reload só é permitido antes da escrita no modal; nenhum novo reload foi feito.",
            )
        try:
            existing = self._composer(page)
            dialog_open = self._dialog_state(page).get("open")
        except Exception as exc:
            if not is_page_timeout(exc):
                raise
            # A timed-out read is precisely when the bounded readiness/reload
            # barrier must run; do not authorize an opener from a stale DOM.
            existing = None
            dialog_open = False
        if existing or dialog_open:
            return
        budget = state.setdefault("reload_budget", [0])
        timeout_ms = max(1000, int(item.get("page_ready_timeout_ms", self.page_ready_timeout_ms)))
        reload_attempts = max(0, int(item.get("reload_attempts", self.reload_attempts)))
        before = budget[0]
        wait_for_page_ready(
            page, "composer", timeout_ms=timeout_ms, reload_attempts=reload_attempts,
            reload_budget=budget, allow_reload=state.get("allow_reload", True), network_idle=True,
        )
        if budget[0] != before:
            # A reload creates a new document and removes every injected helper.
            self._inject(page)
        state["url"] = page.url

    def _scroll_and_recheck_opener(self, page, opener, reason: str, message: str):
        """Re-check a failed opener after scrolling; retry only without a dialog."""
        try:
            opener.evaluate("el => el.scrollIntoView({block: 'center', inline: 'nearest'})")
        except Exception:
            try:
                opener.scroll_into_view_if_needed(timeout=2000)
            except Exception:
                pass
        self._wait(page, 750)
        composer = self._wait_composer(page, 12)
        if composer:
            return composer
        # If the first click opened any dialog, do not click behind it or
        # create a second composer while React is still mounting.
        if self._dialog_state(page).get("open"):
            return None
        fresh = self._element(page, "() => window.MacroDiv.findOpener()")
        if fresh is None:
            return None
        try:
            fresh.evaluate("el => el.scrollIntoView({block: 'center', inline: 'nearest'})")
        except Exception:
            pass
        self._wait(page, 500)
        composer = self._wait_composer(page, 8)
        if composer:
            return composer
        if self._dialog_state(page).get("open"):
            return None
        self._click_before_send(fresh, reason, message)
        return self._wait_composer(page, 40)

    def _capture_modal(self, page, state: dict[str, Any]) -> dict[str, Any]:
        """Keep the last real dialog snapshot available to error reporting."""
        try:
            state["modal"] = normalize_modal(self._dialog_state(page))
        except Exception as exc:
            state["modal_error"] = str(exc)
            if not isinstance(state.get("modal"), dict):
                state["modal"] = normalize_modal(None)
        return state["modal"]

    @staticmethod
    def _click_before_send(element, reason: str, message: str, timeout_ms: int = 15000) -> None:
        """Click an opener/review control, never the final Postar button."""
        try:
            element.click(force=False, timeout=timeout_ms)
        except Exception as exc:
            if is_page_timeout(exc):
                raise PublishError(reason, message + f" Timeout: {exc}") from exc
            raise PublishError(reason + "_error", message + f" Erro: {exc}") from exc

    def _root_handle(self, root, expression: str):
        """Resolve a control inside the already validated root.

        The fallback keeps lightweight DOM adapters usable; real Playwright
        elements always use evaluate_handle and therefore cannot escape to a
        different composer.
        """
        if hasattr(root, "evaluate_handle"):
            return root.evaluate_handle(expression).as_element()
        return self._element(None, expression)

    @staticmethod
    def _active_common_root(root) -> bool:
        try:
            return bool(root.evaluate("el => window.MacroDiv.isActiveComposerRoot(el)"))
        except Exception:
            return False

    @staticmethod
    def _active_common_editor(editor) -> bool:
        try:
            return bool(editor.evaluate("el => window.MacroDiv.isActiveComposerEditor(el)"))
        except Exception:
            return False

    def _require_common_root(self, root) -> Any:
        if root is None or not self._active_common_root(root):
            raise PublishError(
                "modal_missing",
                "O dialog ativo de Criar post não está disponível; nenhum clique ou envio foi acionado.",
            )
        return root

    def _require_common_composer(self, composer):
        if not composer:
            raise PublishError(
                "modal_missing",
                "O composer está fora do dialog ativo de Criar post; nenhum editor ou clique foi usado.",
            )
        root, editor = composer
        self._require_common_root(root)
        if not self._active_common_editor(editor):
            raise PublishError(
                "modal_missing",
                "O editor não pertence mais ao dialog ativo de Criar post; nenhum texto foi escrito.",
            )
        return composer

    def _require_common_click_target(self, context) -> None:
        root, editor, button = context
        self._require_common_composer((root, editor))
        try:
            inside_active_dialog = bool(button.evaluate("el => window.MacroDiv.isActiveComposerControl(el)"))
        except Exception:
            inside_active_dialog = False
        if not inside_active_dialog:
            raise PublishError(
                "modal_changed",
                "O botão de publicação não pertence mais ao dialog ativo; nenhum clique foi feito.",
            )

    def _cancelled(self, cancel_event, state: dict[str, Any]) -> None:
        if cancel_event is not None and cancel_event.is_set():
            status = "incerto" if state.get("click_attempted") else "falha"
            raise PublishError("cancelled", "A execução foi interrompida.Confira o Facebook antes de repetir.", status=status)

    def _error_result(self, item: dict[str, Any], state: dict[str, Any], error: BaseException) -> dict[str, Any]:
        if isinstance(error, PublishError):
            status = error.status
            reason = error.reason
            message = error.message
            restriction = error.restriction
        elif isinstance(error, PageLoadTimeout):
            status = "incerto" if state.get("click_attempted") else "falha"
            reason = "click_unknown" if state.get("click_attempted") else "page_load_timeout"
            message = str(error)
            restriction = False
        elif is_page_timeout(error):
            status = "incerto" if state.get("click_attempted") else "falha"
            reason = "click_unknown" if state.get("click_attempted") else "automation_timeout"
            message = ("O clique foi acionado, mas a resposta foi interrompida. " if state.get("click_attempted") else "Publicação não acionada: ") + str(error)
            restriction = False
        else:
            status = "incerto" if state.get("click_attempted") else "falha"
            reason = "click_unknown" if state.get("click_attempted") else "automation_error"
            message = ("O clique foi acionado, mas a confirmação foi interrompida. " if state.get("click_attempted") else "Publicação não acionada: ") + str(error)
            restriction = False
        clicked = bool(state.get("click_attempted"))
        result = {
            "status": status, "ok": status == "sucesso", "motivo": message,
            "reason": reason, "error": None if isinstance(error, PublishError) else str(error),
            "submission_id": item.get("submission_id"), "destination": item.get("group_url"),
            "url": state.get("url") or item.get("group_url"), "attempt": 1,
            "strategy_id": "playwright_native_click" if clicked else None,
            "strategy": {"strategyId": "t01_native_click", "activation": "native", "activated": bool(state.get("click_known"))} if clicked else None,
            "attempted": clicked, "click_attempted": clicked,
            "click_known": bool(state.get("click_known")), "keepTab": True,
            "baseline": state.get("baseline"), "verification": state.get("verification"),
            "modal": normalize_modal(state.get("modal")),
            "modal_error": state.get("modal_error"),
            "restriction": restriction, "evidence": {
                "kind": "observation", "stage": "após o clique" if clicked else "antes do envio",
                "text": message, "url": state.get("url") or item.get("group_url"), "observedAt": _now_ms(),
            },
        }
        return result

    def _log_start(self, item: dict[str, Any]) -> None:
        if self.log:
            self.log.record(
                item.get("submission_id") or uuid.uuid4().hex, "inicio",
                attempt=1, strategy=None, url=item.get("group_url"), grupo_url=item.get("group_url"),
                reason="preparando", modal={"open": None, "count": None},
            )

    def _log_result(self, item: dict[str, Any], result: dict[str, Any]) -> None:
        if self.log:
            self.log.record(
                item.get("submission_id") or uuid.uuid4().hex, "resultado",
                attempt=result.get("attempt", 1), strategy=result.get("strategy_id"),
                url=result.get("url"), grupo_url=result.get("destination"),
                error=result.get("error"), reason=result.get("reason"), modal=result.get("modal"),
                status=result.get("status"), click_attempted=result.get("click_attempted"),
                click_known=result.get("click_known"), baseline=result.get("baseline"),
            )

    def _finish_publication(self, item: dict[str, Any], state: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
        self._write_debug_modal(item, state, result)
        self._log_result(item, result)
        return result

    def publish(self, browser, item: dict[str, Any], cancel_event=None) -> dict[str, Any]:
        """Execute one queue item. This method never retries the item itself."""
        state = self._new_state(item)
        self._log_start(item)
        try:
            result = browser.call(lambda service: self._publish(service, item, state, cancel_event))
        except BaseException as exc:
            result = self._error_result(item, state, exc)
        return self._finish_publication(item, state, result)

    def publish_on_page(self, page, item: dict[str, Any], cancel_event=None, allow_reload: bool = True) -> dict[str, Any]:
        """Publish on an already selected page, with the same audit contract.

        ``allow_reload`` applies only to the pre-opener readiness barrier.  The
        group flow rejects any reload after the editor write.
        """
        state = self._new_state(item)
        state["allow_reload"] = bool(allow_reload)
        state["direct_page"] = True
        self._log_start(item)
        try:
            result = self._execute_page(page, item, state, cancel_event)
        except BaseException as exc:
            result = self._error_result(item, state, exc)
        return self._finish_publication(item, state, result)

    def _publish(self, service, item: dict[str, Any], state: dict[str, Any], cancel_event) -> dict[str, Any]:
        mode = normalize_mode(item.get("mode", "common"))
        destination = item.get("group_url") or ("https://www.facebook.com/marketplace/create/item/" if mode == "marketplace" else "")
        if mode == "marketplace":
            destination = "https://www.facebook.com/marketplace/create/item/"
        elif not group_base_url(destination):
            raise PublishError("destination_invalid", "O link do grupo é inválido.")
        variation = item.get("variation") if isinstance(item.get("variation"), dict) else {}
        state["prepared_message"] = self.prepare_message(
            item.get("message", variation.get("text", variation.get("message", "")))
        )
        readiness = "composer" if mode == "common" else "sale"
        page_options = {}
        if "reload_attempts" in item or self.reload_attempts != 1:
            page_options["reload_attempts"] = item.get("reload_attempts", self.reload_attempts)
        if "page_ready_timeout_ms" in item or self.page_ready_timeout_ms != 45000:
            page_options["page_ready_timeout_ms"] = item.get("page_ready_timeout_ms", self.page_ready_timeout_ms)
        page = service.page_for_destination(
            destination, create=True, key=item.get("submission_id") or destination,
            readiness=readiness, **page_options,
        )
        state["url"] = page.url
        try:
            budget = service.reload_budget_for(page)
            if isinstance(budget, list) and budget:
                state["reload_budget"] = budget
        except (AttributeError, TypeError):
            pass
        try:
            state["allow_reload"] = service.reload_allowed_for(page)
        except (AttributeError, TypeError):
            # Without an explicit policy, do not risk reloading a reused draft.
            state["allow_reload"] = False
        state["close_tab_after_result"] = True
        state["_current_service"] = service
        try:
            return self._execute_page(page, item, state, cancel_event)
        finally:
            # One tab per advertisement: after success or failure the last tab
            # opened for this group is closed and confirmed before the next
            # group is allowed to open its own tab.
            self._close_group_tab(service, page, item, state)

    def _execute_page(self, page, item: dict[str, Any], state: dict[str, Any], cancel_event) -> dict[str, Any]:
        """Run the already selected page through the active-dialog barrier."""
        if not state.get("close_tab_after_result"):
            # Direct pages (publish_on_page / standalone sale flows) keep their
            # own tab lifecycle; only the queue loop closes its tab here.
            return self._execute_page_body(page, item, state, cancel_event)
        try:
            return self._execute_page_body(page, item, state, cancel_event)
        finally:
            # ``page`` also plays the role of the tab container in fake/adapted
            # pages; the helper only needs an object with close()/is_closed().
            self._close_group_tab(page, state.get("_current_page") or page, item, state)

    def _execute_page_body(self, page, item: dict[str, Any], state: dict[str, Any], cancel_event) -> dict[str, Any]:
        """Open the composer/classifieds surface and publish on the page."""
        state["_current_page"] = page
        mode = normalize_mode(item.get("mode", "common"))
        destination = item.get("group_url") or ("https://www.facebook.com/marketplace/create/item/" if mode == "marketplace" else "")
        if mode == "marketplace":
            destination = "https://www.facebook.com/marketplace/create/item/"
        elif not group_base_url(destination):
            raise PublishError("destination_invalid", "O link do grupo é inválido.")
        message = state.get("prepared_message")
        if message is None:
            variation = item.get("variation") if isinstance(item.get("variation"), dict) else {}
            message = self.prepare_message(item.get("message", variation.get("text", variation.get("message", ""))))
        state["url"] = getattr(page, "url", None) or destination
        # The policy is consulted only by the pre-opener readiness barrier;
        # _wait_before_opener rejects reload after the editor write.
        state.setdefault("allow_reload", False)
        page.bring_to_front()
        if state.get("direct_page"):
            readiness = "composer" if mode == "common" else "sale"
            wait_for_page_ready(
                page, readiness, timeout_ms=self.page_ready_timeout_ms,
                reload_attempts=self.reload_attempts,
                reload_budget=state["reload_budget"], allow_reload=state["allow_reload"],
            )
            state["url"] = getattr(page, "url", None) or destination
        self._inject(page)
        self._capture_modal(page, state)
        self._cancelled(cancel_event, state)
        preflight = page.evaluate("window.MacroDiv.preflight()")
        if preflight.get("blocked"):
            reason = preflight.get("reason") or "preflight"
            # An already-open sale form is the requested input for sale modes;
            # it must not be mistaken for a secondary dialog in a common post.
            if not (reason == "sale_dialog" and mode in {"sale", "marketplace"}):
                messages = {
                    "login_or_verification": "O Facebook abriu login ou verificação. A fila foi interrompida.",
                    "sale_dialog": "Um formulário de venda ou janela secundária impede o envio comum.",
                }
                raise PublishError(reason, messages.get(reason, "A página não permite a publicação neste momento."), restriction=reason == "login_or_verification")
        try:
            if mode == "common":
                # Keep the public backend entry point explicit.  The six values
                # below are the contract used by group publication; the temporary
                # context only connects the existing queue/page state.
                token = _GROUP_PUBLICATION_CONTEXT.set({
                    "publisher": self, "item": item, "state": state,
                    "cancel_event": cancel_event,
                })
                try:
                    return publicar_grupo_com_retentativa(
                        page, destination, message,
                        {"photos": item.get("photos") or [], "video": item.get("video")},
                        str(self.log.directory) if self.log else item.get("log_dir"),
                        item.get("submission_id"),
                    )
                finally:
                    _GROUP_PUBLICATION_CONTEXT.reset(token)
            return self._publish_sale(page, item, state, message, destination, mode, cancel_event)
        except BaseException:
            self._capture_modal(page, state)
            self._capture_debug_modal(page, state)
            raise

    def _composer(self, page):
        # Read one composer snapshot.  Looking up root and editor in separate
        # page-wide expressions can pair elements from two different dialogs
        # when React replaces the composer between the calls.
        editor = self._element(page, "() => window.MacroDiv.findComposer()?.editor || null")
        if editor is None:
            return None
        root = editor.evaluate_handle("el => window.MacroDiv.composerRoot(el) || null").as_element()
        if root is None:
            return None
        return root, editor

    @staticmethod
    def _composer_ready(composer) -> bool:
        try:
            root, editor = composer
            return bool(
                root.evaluate("el => el.isConnected")
                and editor.evaluate("el => el.isConnected")
                and editor.is_visible()
                and editor.is_enabled()
            )
        except Exception:
            return False

    @staticmethod
    def _composer_token(composer) -> tuple[str, str]:
        root, editor = composer
        return (
            str(root.evaluate("el => el.__macroDivComposerToken || ''") or ""),
            str(editor.evaluate("el => el.__macroDivComposerToken || ''") or ""),
        )

    @staticmethod
    def _mark_composer(composer, token: str) -> tuple[str, str]:
        root, editor = composer
        for element in (root, editor):
            element.evaluate("(el, value) => { el.__macroDivComposerToken = value; }", token)
        return Publisher._composer_token(composer)

    def _wait_composer(self, page, attempts: int = 30):
        # Require two observations of the same connected elements.  A modal
        # that is still mounting, or a React remount, restarts this window.
        stable_token = None
        for _ in range(max(2, int(attempts))):
            composer = self._composer(page)
            if composer and self._composer_ready(composer):
                try:
                    current_token = self._composer_token(composer)
                    if stable_token is not None and current_token == stable_token and all(current_token):
                        return composer
                    stable_token = self._mark_composer(composer, uuid.uuid4().hex)
                except Exception:
                    stable_token = None
            else:
                stable_token = None
            self._wait(page, 250)
        return None

    def _close_group_tab(self, context: Any, page: Any, item: dict[str, Any], state: dict[str, Any]) -> bool:
        """Close and confirm the last tab opened for this group.

        Called from ``try/finally`` blocks so an exception can never leave an
        orphan tab behind.  The closed state is polled and the control map in
        ``BrowserService`` is cleared, so the next group starts from a clean
        slate instead of reusing or accumulating tabs.
        """
        if isinstance(state, dict) and state.get("_tab_closed"):
            # Already closed by the inner finally; never close twice.
            return True
        service = state.get("_current_service") if isinstance(state, dict) else None
        if page is None:
            page = state.get("_current_page") if isinstance(state, dict) else None
        if page is None:
            return False
        if isinstance(state, dict):
            state["_tab_closed"] = True
        closed = False
        try:
            checker = getattr(page, "is_closed", None)
            already = bool(checker()) if callable(checker) else False
        except Exception:
            already = False
        if already:
            closed = True
        else:
            try:
                page.close()
            except Exception as exc:
                if self.log:
                    try:
                        self.log.record(
                            item.get("submission_id"), "aba", reason="group_tab_close_failed",
                            grupo_url=item.get("group_url") or item.get("url"),
                            detail=str(exc)[:200],
                        )
                    except Exception:
                        pass
            deadline = time.monotonic() + 4.0
            while time.monotonic() < deadline:
                try:
                    checker = getattr(page, "is_closed", None)
                    if callable(checker) and checker():
                        closed = True
                        break
                except Exception:
                    closed = True
                    break
                try:
                    self._wait(page, 150)
                except Exception:
                    time.sleep(0.15)
            if not closed:
                try:
                    checker = getattr(page, "is_closed", None)
                    closed = bool(checker()) if callable(checker) else False
                except Exception:
                    closed = False
        # Forget the closed page in the browser service control map.
        try:
            controlled = getattr(service, "_controlled", None)
            if isinstance(controlled, dict):
                for key, value in list(controlled.items()):
                    if value is page:
                        controlled.pop(key, None)
        except Exception:
            pass
        if self.log:
            try:
                self.log.record(
                    item.get("submission_id"), "aba",
                    reason="group_tab_closed" if closed else "group_tab_close_unconfirmed",
                    grupo_url=item.get("group_url") or item.get("url"),
                )
            except Exception:
                pass
        return closed

    def _record_discussion_log(self, item: dict[str, Any], reason: str, **extra: Any) -> None:
        """Record a discussion-tab event without raising or dropping the flow."""
        if not self.log:
            return
        try:
            self.log.record(
                item.get("submission_id"), "discussao", reason=reason,
                grupo_url=item.get("group_url") or item.get("url"), **extra,
            )
        except Exception:
            pass

    def _discussion_tab_probe(self, page, destination: str = "") -> dict[str, Any]:
        """Read sale-mode markers and locate the Discussion tab (read-only)."""
        script = """(destination) => {
            const api = globalThis.MacroDiv || {};
            const finder = api.findDiscussionTab || api.findDiscussion;
            const tab = typeof finder === 'function' ? finder(destination) : null;
            const sale = typeof api.saleSurfaceVisible === 'function' ? !!api.saleSurfaceVisible() : false;
            const preflight = typeof api.preflight === 'function' ? api.preflight() : { blocked: false };
            const main = document.querySelector('[role="main"],main') || document;
            const norm = value => String(value || '').normalize('NFD')
                .replace(/[\u0300-\u036f]/g, '').replace(/\s+/g, ' ').trim().toLowerCase();
            const labels = element => [element.getAttribute && element.getAttribute('aria-label'),
                element.getAttribute && element.getAttribute('title'), element.innerText]
                .filter(Boolean).map(norm);
            const salePattern = /^(item para venda|itens para venda|vender algo|vender item|vender um item|sell something|sell an item|criar novo classificado|novo classificado|create listing|classificado|classificados)(?:\s*\d+)?(?:\s*(?:\.\.\.|…))?$/;
            const controls = [...main.querySelectorAll('button,[role="button"],[role="tab"],a[href],[role="radio"],[role="checkbox"],label')];
            const saleControl = controls.find(element => labels(element).some(label => salePattern.test(label)));
            const tabLabel = tab ? [tab.getAttribute && tab.getAttribute('aria-label'), tab.innerText]
                .filter(Boolean).map(value => String(value).replace(/\s+/g, ' ').trim())[0] || '' : '';
            return {
                hasTab: !!tab,
                tabLabel: tabLabel.slice(0, 120),
                saleMode: sale || !!saleControl || !!(preflight && preflight.reason === 'sale_dialog'),
                saleSignal: saleControl ? String(saleControl.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 120) : '',
                blocked: !!(preflight && preflight.blocked),
                blockReason: (preflight && preflight.reason) || null,
                url: location.href,
            };
        }"""
        try:
            probe = page.evaluate(script, destination)
        except Exception:
            probe = None
        if not isinstance(probe, dict):
            probe = {}
        # Fallback for lightweight adapters without the JS probe.
        if not probe.get("hasTab") and "hasTab" not in probe:
            try:
                tab = self._element(page, "() => (window.MacroDiv.findDiscussionTab || window.MacroDiv.findDiscussion)()")
            except Exception:
                tab = None
            probe = {"hasTab": tab is not None, "saleMode": False, "blocked": False, "blockReason": None}
        return probe

    def _ensure_discussion_tab(self, page, item: dict[str, Any], state: dict[str, Any] | None) -> bool:
        """Sale groups open on the classifieds surface: switch to Discussion first.

        Returns True when the Discussion tab was clicked and the real DOM
        transition is expected (the caller then waits for the composer).
        A group without a sale surface is left untouched.  A failed switch is
        only recorded in the log -- it never raises into the frozen flows.
        """
        destination = str(
            item.get("group_url") or item.get("url")
            or (state.get("url") if isinstance(state, dict) else "") or ""
        )
        try:
            probe = self._discussion_tab_probe(page, destination)
        except Exception as exc:
            self._record_discussion_log(item, "discussion_probe_error", detail=str(exc)[:200])
            return False
        if probe.get("blocked") and probe.get("blockReason") not in {"sale_dialog", None}:
            self._record_discussion_log(item, "discussion_blocked", block=probe.get("blockReason"))
            return False
        if not probe.get("hasTab"):
            if probe.get("saleMode"):
                self._record_discussion_log(
                    item, "discussion_tab_missing", sale_signal=str(probe.get("saleSignal") or "")[:120],
                )
            return False
        if not probe.get("saleMode"):
            return False
        before_url = str(probe.get("url") or getattr(page, "url", "") or "")
        try:
            tab = self._element(page, "() => (window.MacroDiv.findDiscussionTab || window.MacroDiv.findDiscussion)()")
            if tab is None:
                self._record_discussion_log(item, "discussion_tab_missing", sale_signal=str(probe.get("saleSignal") or "")[:120])
                return False
            self._click_before_send(
                tab, "discussion_tab_timeout",
                "A aba Discussão não ficou estável para abrir o composer; nenhum envio foi acionado.",
            )
        except PublishError as exc:
            self._record_discussion_log(item, "discussion_tab_click_failed", detail=exc.message[:200])
            return False
        except Exception as exc:
            self._record_discussion_log(item, "discussion_tab_click_failed", detail=str(exc)[:200])
            return False
        changed = False
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            self._wait(page, 350)
            try:
                after = self._discussion_tab_probe(page, destination)
            except Exception:
                after = {}
            url_now = str(after.get("url") or getattr(page, "url", "") or "")
            if not after.get("saleMode") or url_now != before_url:
                changed = True
                break
            try:
                if self._composer(page):
                    changed = True
                    break
            except Exception:
                pass
        if not changed:
            self._record_discussion_log(
                item, "discussion_mode_not_changed",
                sale_signal=str(probe.get("saleSignal") or "")[:120], url=before_url,
            )
        else:
            self._record_discussion_log(
                item, "discussion_tab_opened", tab=str(probe.get("tabLabel") or "")[:80],
                sale_signal=str(probe.get("saleSignal") or "")[:120],
            )
        return True

    def _click_composer_trigger(self, page, element, message: str):
        reason = "composer_open_timeout_error"
        try:
            self._click_before_send(element, "composer_open_timeout", message)
            composer = self._wait_composer(page, 40)
            if composer:
                return composer
            failure = PublishError(reason, "O gatilho foi acionado, mas o composer não apareceu; nenhum envio foi acionado.")
        except PublishError as exc:
            if exc.reason not in {"composer_open_timeout", "composer_open_timeout_error"}:
                raise
            failure = PublishError(reason, exc.message) if exc.reason != reason else exc
        except Exception as exc:
            if not is_page_timeout(exc):
                raise
            failure = PublishError(reason, f"O gatilho do composer expirou; nenhum envio foi acionado. {exc}")

        # Re-evaluate the trigger after scroll/wait. This is still preparation:
        # only an opener is eligible for the one recovery click, never Postar.
        try:
            recovered = self._scroll_and_recheck_opener(page, element, reason, message)
        except PublishError as exc:
            if exc.reason in {"composer_open_timeout", "composer_open_timeout_error", "composer_open_timeout_error_error"}:
                raise PublishError(reason, exc.message) from exc
            raise
        except Exception as exc:
            if is_page_timeout(exc):
                raise PublishError(reason, f"A reavaliação do gatilho expirou; nenhum envio foi acionado. {exc}") from exc
            raise
        if recovered:
            return recovered
        # A dialog may have opened while React was still mounting its editor.
        # Preserve editor_missing for that case instead of clicking behind it.
        try:
            dialog_open = self._dialog_state(page).get("open")
        except Exception as exc:
            if is_page_timeout(exc):
                raise PublishError(reason, f"A reavaliação do dialog expirou; nenhum envio foi acionado. {exc}") from exc
            raise
        if dialog_open:
            return None
        raise failure

    def _open_common_composer(self, page, mode: str, item: dict[str, Any] | None = None, state: dict[str, Any] | None = None):
        # Prefer an existing dialog before looking for an opener in the feed.
        # A timeout while reading the initial DOM is the slow-load case: run
        # the shared pre-opener readiness barrier, then re-read the fresh DOM.
        readiness_done = False
        try:
            composer = self._wait_composer(page, 4)
            dialog_open = False if composer else self._dialog_state(page).get("open")
        except Exception as exc:
            if state is None or not is_page_timeout(exc):
                raise
            self._wait_before_opener(page, item or {}, state)
            readiness_done = True
            composer = self._wait_composer(page, 4)
            dialog_open = False if composer else self._dialog_state(page).get("open")
        if composer:
            return composer
        # A visible but still mounting dialog must get the full composer wait.
        # In particular, never fall through to a feed opener behind it.
        if dialog_open:
            return self._wait_composer(page, 40)
        if state is not None and not readiness_done:
            self._wait_before_opener(page, item or {}, state)
            # A reload can change the DOM; re-check before finding a trigger.
            composer = self._wait_composer(page, 4)
            if composer:
                return composer
            if self._dialog_state(page).get("open"):
                return self._wait_composer(page, 40)
        if mode in {"discussion", "common"}:
            if self._ensure_discussion_tab(page, item or {}, state):
                composer = self._wait_composer(page, 30)
                if composer:
                    return composer
        opener = self._element(page, "() => window.MacroDiv.findOpener()")
        if opener is None:
            # The group page may still be mounting its controls.  Poll the
            # opener reactively (bounded) before reporting it as missing, so a
            # slow group is not skipped as "dialog ativo indisponível".
            opener = self._wait_opener(page, 2.5)
        if opener is None:
            return None
        # Opening a composer is preparation, not the final POST. The retry is
        # restricted to the opener and is never a second final Postar click.
        return self._click_composer_trigger(
            page, opener,
            "O gatilho do composer não ficou visível, habilitado e estável; nenhum envio foi acionado.",
        )

    def _wait_opener(self, page, seconds: float = 2.5):
        """Poll the group feed for the create-post trigger (early exit)."""
        deadline = time.monotonic() + max(0.0, float(seconds))
        while True:
            try:
                opener = self._element(page, "() => window.MacroDiv.findOpener()")
            except Exception as exc:
                if not is_page_timeout(exc):
                    return None
                opener = None
            if opener is not None:
                return opener
            if time.monotonic() >= deadline:
                return None
            self._wait(page, 250)

    def _write_common_message(self, page, message: str) -> None:
        """Write through Python, then confirm the *current* composer contents.

        Preparation and writing are delegated to ``EditorWriter``; this method
        only coordinates composer identity and the re-read barrier.  In
        particular, a successful DOM write is not treated as a confirmed post.
        """
        message = self.prepare_message(message)
        composer = self._require_common_composer(self._wait_composer(page, 1))
        _root, editor = composer
        current = self.editor_writer.read(editor)
        if not same_editor_text(current, message):
            if str(current or "").strip():
                raise PublishError("editor_not_empty", "O editor já contém outro texto. Revise-o antes de publicar.")
            # Re-check immediately before the write. A feed/comment editor or a
            # closed dialog must never become a fallback write target.
            self._require_common_composer(composer)
            try:
                self._write_editor(editor, message)
            except EditorWriteError as exc:
                raise PublishError(exc.reason, exc.message) from exc
            except Exception as exc:
                if is_page_timeout(exc):
                    raise PublishError("editor_write_timeout", "O Facebook não aceitou o texto no editor a tempo; nenhum clique de publicação foi feito.") from exc
                raise
        deadline = time.monotonic() + 5
        modal_missing = False
        while time.monotonic() < deadline:
            current_composer = self._composer(page)
            if not current_composer:
                modal_missing = True
                self._wait(page, 200)
                continue
            modal_missing = False
            # Re-acquire the editor on every iteration: React may have
            # replaced the original handle after the input event. Never confirm
            # text in a different dialog or in the feed behind it.
            current_composer = self._require_common_composer(current_composer)
            if self._confirm_editor(current_composer[1], message):
                return
            self._wait(page, 200)
        if modal_missing:
            raise PublishError("modal_missing", "O dialog de Criar post fechou antes de confirmar a mensagem; nenhum clique foi feito.")
        raise PublishError("message_not_confirmed", "O Facebook não manteve a mensagem completa no editor, incluindo parágrafos e links.")

    def _media_paths(self, item: dict[str, Any]) -> tuple[list[str], str | None]:
        if self.media is None:
            raise PublishError("media_unavailable", "O armazenamento de anexos não está disponível.")
        photos = item.get("photos") or []
        if not isinstance(photos, list) or len(photos) > 10:
            raise PublishError("media_invalid", "A lista de fotos é inválida.")
        paths = [str(self.media.resolve(photo)) for photo in photos]
        video_ref = item.get("video")
        video = str(self.media.resolve(video_ref)) if video_ref else None
        if video and paths:
            raise PublishError("media_invalid", "Use fotos ou um vídeo por publicação.")
        for path in paths:
            if Path(path).stat().st_size > MAX_IMAGE_BYTES:
                raise PublishError("media_invalid", "Cada imagem deve ter até 10 MB.")
        if video and Path(video).stat().st_size > MAX_VIDEO_BYTES:
            raise PublishError("media_invalid", "O vídeo deve ter até 200 MB.")
        return paths, video

    def _wait_existing_media(self, page, root, kind: str, expected: int, before: dict[str, Any], require_dialog: bool = False, state: dict[str, Any] | None = None) -> dict[str, Any]:
        """Reuse an exactly matching attachment set without uploading it again."""
        deadline = self._media_deadline(state, 180 if kind == "video" else 30)
        stable = 0
        counts = before
        for _ in range(self._media_iterations(deadline)):
            if time.monotonic() >= deadline:
                break
            if require_dialog:
                self._require_common_root(root)
            if not root.evaluate("el => el.isConnected"):
                raise PublishError("media_root_changed", "O formulário foi substituído durante a leitura da mídia.")
            counts = root.evaluate("(root, kind) => window.MacroDiv.mediaCounts(root, kind)", kind) or {}
            busy = root.evaluate("root => window.MacroDiv.busy(root)")
            attachments = int(counts.get("attachments", 0) or 0)
            visual = int(counts.get("visual", 0) or 0)
            if not busy and attachments != expected:
                raise PublishError("media_conflict", "O composer já contém uma quantidade diferente de mídia; revise os anexos antes de publicar.")
            ready = not busy and attachments == expected and visual >= expected
            stable = stable + 1 if ready else 0
            if stable >= 3:
                return {
                    "kind": kind, "expected": expected,
                    "photos": 0 if kind == "video" else expected,
                    "video": 1 if kind == "video" else 0,
                    "preview_required": True, "counts": counts, "reused_existing": True,
                }
            if state is not None:
                self._group_ensure_budget(state)
                self._group_wait(page, state, 400)
            else:
                self._wait(page, 400)
        raise PublishError("media_preview", "A mídia já anexada não apresentou todas as pré-visualizações; nenhum clique de publicação foi feito.")

    def _attach_media(self, page, item: dict[str, Any], root, supplied: dict[str, Any] | None = None, require_dialog: bool = False, state: dict[str, Any] | None = None) -> dict[str, Any]:
        if supplied is not None:
            return supplied
        paths, video = self._media_paths(item)
        if not paths and not video:
            # media === "none": there is deliberately no visual-preview gate.
            # In particular, a stale preview error must not block a text-only POST.
            return {"kind": "none", "expected": 0, "photos": 0, "video": 0, "preview_required": False}
        if require_dialog:
            self._require_common_root(root)
        kind = "video" if video else "image"
        files = [video] if video else paths
        expected = len(files)
        if root is None or not root.evaluate("el => el.isConnected"):
            raise PublishError("media_root_missing", "O formulário desapareceu antes do upload.")
        before = root.evaluate("(root, kind) => window.MacroDiv.mediaCounts(root, kind)", kind) or {}
        existing = int(before.get("attachments", 0) or 0) + int(before.get("visual", 0) or 0)
        if existing:
            # A composer reopened with the requested attachment set must not be
            # uploaded a second time. Any count mismatch is left for review.
            return self._wait_existing_media(page, root, kind, expected, before, require_dialog=require_dialog, state=state)
        input_expression = "(root, options) => window.MacroDiv.fileInputs(options.kind, root, options.requireDialog)[0]?.input || null"
        input_handle = root.evaluate_handle(input_expression, {"kind": kind, "requireDialog": require_dialog})
        file_input = input_handle.as_element()
        chooser_used = False
        upload_error = None
        if file_input is None:
            add = root.evaluate_handle("root => window.MacroDiv.addMediaButton(root)")
            add_button = add.as_element()
            if add_button is not None:
                if require_dialog:
                    self._require_common_root(root)
                    try:
                        add_button_in_active_dialog = bool(add_button.evaluate("el => window.MacroDiv.isActiveComposerControl(el)"))
                    except Exception:
                        add_button_in_active_dialog = False
                    if not add_button_in_active_dialog:
                        raise PublishError("media_root_changed", "O controle de anexo saiu do dialog ativo; nenhum arquivo foi enviado.")
                # Some Facebook composers expose only a dropzone.  A native
                # file chooser is a real upload path too; do not substitute a
                # synthetic image or claim success without a visual preview.
                try:
                    with page.expect_file_chooser(timeout=self._group_operation_timeout(state, 5000)) as chooser_info:
                        add_button.click(force=False, timeout=self._group_operation_timeout(state, 5000))
                    if require_dialog:
                        self._require_common_root(root)
                        try:
                            add_button_in_active_dialog = bool(add_button.evaluate("el => window.MacroDiv.isActiveComposerControl(el)"))
                        except Exception:
                            add_button_in_active_dialog = False
                        if not add_button_in_active_dialog:
                            raise PublishError("media_root_changed", "O dialog de anexo mudou antes da seleção; nenhum arquivo foi enviado.")
                    chooser_info.value.set_files(files, timeout=self._group_operation_timeout(state, 10000))
                    chooser_used = True
                except PublishError:
                    raise
                except Exception as exc:
                    upload_error = exc
                input_handle = root.evaluate_handle(input_expression, {"kind": kind, "requireDialog": require_dialog})
                file_input = input_handle.as_element()
        if file_input is not None:
            if require_dialog:
                self._require_common_root(root)
                try:
                    input_in_active_dialog = bool(file_input.evaluate("el => window.MacroDiv.isActiveComposerControl(el)"))
                except Exception:
                    input_in_active_dialog = False
                if not input_in_active_dialog:
                    raise PublishError("media_root_changed", "O campo de anexo saiu do dialog ativo; nenhum arquivo foi enviado.")
            if len(files) > 1 and not file_input.evaluate("el => el.multiple"):
                raise PublishError("media_multiple", "Este formulário aceita uma foto por seleção; os anexos não foram concluídos.")
            if not chooser_used:
                try:
                    file_input.set_input_files(files, timeout=self._group_operation_timeout(state, 10000))
                except Exception as exc:
                    raise PublishError("media_upload", f"O Facebook recusou os anexos: {exc}") from exc
        elif not chooser_used:
            detail = f": {upload_error}" if upload_error is not None else ""
            raise PublishError("media_input_missing", "Nenhum campo de mídia ou dropzone reconhecível foi encontrado no modal ativo; a publicação não foi acionada." + detail)
        deadline = self._media_deadline(state, 180 if video else 75)
        stable = 0
        last_reason = "O Facebook não confirmou a pré-visualização visual de todos os anexos."
        for _ in range(self._media_iterations(deadline)):
            if time.monotonic() >= deadline:
                break
            current_root = root if root.evaluate("el => el.isConnected") else None
            if current_root is None:
                raise PublishError("media_root_changed", "O formulário foi substituído durante o upload da mídia.")
            if require_dialog:
                self._require_common_root(current_root)
            counts = current_root.evaluate("(root, kind) => window.MacroDiv.mediaCounts(root, kind)", kind) or {}
            busy = current_root.evaluate("root => window.MacroDiv.busy(root)")
            ready = not busy and counts.get("attachments", 0) >= before.get("attachments", 0) + expected and counts.get("visual", 0) >= before.get("visual", 0) + expected
            stable = stable + 1 if ready else 0
            if stable >= 3:
                return {"kind": kind, "expected": expected, "photos": 0 if video else expected, "video": 1 if video else 0, "preview_required": True, "counts": counts}
            if state is not None:
                self._group_ensure_budget(state)
                self._group_wait(page, state, 400)
            else:
                self._wait(page, 400)
        raise PublishError("media_preview", last_reason + (f" Detalhe: {upload_error}" if upload_error is not None else ""))

    def _active_dialog_root(self, page):
        return self._element(page, """() => {
          const api = window.MacroDiv;
          return typeof api?.activeComposerDialog === 'function' ? api.activeComposerDialog() : null;
        }""")

    def _identity(self, root) -> dict[str, Any]:
        # The reader is never allowed to borrow an author from the feed or from
        # another dialog. The root must still be the active Criar post dialog.
        self._require_common_root(root)
        # Keep the original adapter call as the fast path. The scoped fallback
        # runs only when the first rendered snapshot does not identify an author
        # inside that same active dialog.
        identity = root.evaluate("root => globalThis.IIFeedReader.identity(root)")
        ready = root.evaluate("identity => globalThis.IIFeedReader.identityReady(identity)", identity)
        fallback_error = None
        if not ready:
            try:
                identity = root.evaluate("""(root, direct) => {
                  const reader = globalThis.IIFeedReader;
                  if (reader.identityReady(direct)) return direct;
                  // Re-read the exact active dialog if React mounted or moved its
                  // author header after the first read. Never borrow identity from
                  // an unrelated dialog or from the feed behind the composer.
                  const api = globalThis.MacroDiv;
                  const active = api && typeof api.activeComposerDialog === 'function' ? api.activeComposerDialog() : null;
                  const dialog = root.closest?.('[role="dialog"]') || (root.matches?.('[role="dialog"]') ? root : null);
                  if (active && (active === root || active === dialog)) {
                    const fallback = reader.identity(active);
                    if (reader.identityReady(fallback)) return fallback;
                  }
                  return direct;
                }""", identity)
                ready = root.evaluate("identity => globalThis.IIFeedReader.identityReady(identity)", identity)
            except Exception as exc:
                fallback_error = exc
                ready = False
        if not ready:
            detail = f" Detalhe: {fallback_error}" if fallback_error is not None else ""
            raise PublishError("identity_missing", "Não foi possível identificar com segurança o autor no dialog ativo; nenhum clique foi feito." + detail)
        return identity

    def _wait_identity(self, page, root, attempts: int = 40, state: dict[str, Any] | None = None) -> dict[str, Any]:
        """Wait for identity only in the exact active Criar post dialog."""
        last_error = None
        for attempt in range(max(1, int(attempts))):
            if state is not None:
                self._group_ensure_budget(state)
            try:
                active_root = self._active_dialog_root(page)
                if active_root is None:
                    raise PublishError("modal_missing", "O dialog de Criar post fechou antes da leitura da identidade; nenhum clique foi feito.")
                # Do not replace a stale root with a different dialog. If the
                # original root is no longer active, stop instead of borrowing
                # identity from the new modal or from the feed behind it.
                if root is not None:
                    self._require_common_root(root)
                return self._identity(active_root)
            except PublishError as exc:
                if exc.reason in {"modal_missing", "modal_changed", "group_budget_exceeded"}:
                    raise
                last_error = exc
            except Exception as exc:
                last_error = exc
            if attempt + 1 < max(1, int(attempts)):
                if state is not None:
                    self._group_wait(page, state, 250)
                else:
                    self._wait(page, 250)
        if state is not None:
            self._group_ensure_budget(state)
        detail = f" Detalhe: {last_error}" if last_error is not None else ""
        raise PublishError("identity_missing", "Não foi possível identificar com segurança o autor no dialog ativo; nenhum clique foi feito." + detail)

    def _same_identity(self, page, before: dict[str, Any], after: dict[str, Any]) -> bool:
        return bool(page.evaluate("""(before, after) => {
          const profile = globalThis.IIFeedReader.profile;
          const left = before.authorUrl ? (profile(before.authorUrl) || before.authorUrl) : null;
          const right = after.authorUrl ? (profile(after.authorUrl) || after.authorUrl) : null;
          if (left && right) return left === right;
          const norm = globalThis.MacroDiv.norm;
          return !!before.authorName && !!after.authorName && norm(before.authorName) === norm(after.authorName) && before.authorAvatar === after.authorAvatar;
        }""", before, after))

    def _arm_baseline(self, page, item: dict[str, Any], message: str, destination: str, media: dict[str, Any], identity: dict[str, Any] | None, kind: str) -> dict[str, Any]:
        options = {
            "message": message, "destination": destination, "kind": kind,
            "identity": identity or {}, "expectedPhotos": media.get("photos", 0),
            "expectedVideos": media.get("video", 0),
        }
        try:
            context = page.evaluate("""options => {
              const identity = options.identity || {};
              const monitor = globalThis.IIEvidence.createMonitor({
                message: options.message, destination: options.destination, kind: options.kind,
                authorUrl: identity.authorUrl, authorName: identity.authorName,
                authorAvatar: identity.authorAvatar, authorAvatars: identity.authorAvatars || [],
                source: identity.source, diagnostic: identity.diagnostic,
                requireIdentity: options.kind === 'common',
                composerOpen: () => options.kind === 'sale' ? !!globalThis.MacroDiv.findSaleRoot?.() : !!globalThis.MacroDiv.findComposer(),
                expectedPhotos: options.expectedPhotos, expectedVideos: options.expectedVideos,
              });
              globalThis.__macroDivMonitor = monitor;
              globalThis.__macroDivIdentity = identity;
              monitor.arm();
              return monitor.context();
            }""", options)
        except Exception as exc:
            raise PublishError("baseline_failed", f"Não foi possível registrar a baseline antes do envio: {exc}") from exc
        if not isinstance(context, dict) or not isinstance(context.get("baseline"), dict):
            raise PublishError("baseline_missing", "A baseline anterior ao envio não foi registrada; nenhum clique foi feito.")
        return context

    def _arm_modal_baseline(self, page, item: dict[str, Any], message: str, destination: str, media: dict[str, Any], identity: dict[str, Any] | None) -> dict[str, Any]:
        """Create the baseline for the modal-close confirmation contract.

        This is deliberately not a feed claim.  ``complete`` describes the
        modal observation baseline, while ``identity_ok`` records whether the
        optional author was actually read in the active Criar post dialog.
        """
        captured_at = _now_ms()
        baseline = {
            "complete": True,
            "identity_ok": identity is not None,
            "kind": "modal_close",
            "destination": destination,
            "message": message,
            "expectedPhotos": media.get("photos", 0),
            "expectedVideos": media.get("video", 0),
            "capturedAt": captured_at,
        }
        return {
            "schema": 1, "submittedAt": captured_at, "kind": "common",
            "requireIdentity": False, "identity": identity or {},
            "baseline": baseline,
        }

    def _dialog_state(self, page) -> dict[str, Any]:
        return page.evaluate("() => window.MacroDiv.dialogState()")

    def _validate_common(self, page, item, message: str, destination: str, identity: dict[str, Any] | None, media: dict[str, Any], allow_next: bool = False, review_state: dict[str, int] | None = None, require_identity: bool = True):
        if not same_group(page.url, destination):
            raise PublishError("destination_changed", "A página mudou para outro grupo; nenhum clique foi feito.")
        preflight = page.evaluate("() => window.MacroDiv.preflight()")
        if preflight.get("blocked"):
            raise PublishError(str(preflight.get("reason") or "preflight"), "Uma tela de login, verificação ou formulário de venda impede o envio.")
        composer = self._require_common_composer(self._composer(page))
        root, editor = composer
        actual = self.editor_writer.read(editor)
        if not same_editor_text(actual, message):
            raise PublishError("message_changed", "A mensagem mudou antes do envio; nenhum clique foi feito.")
        # Group publication may continue when Facebook does not expose an
        # author.  The editor and the active Postar/Publicar control remain
        # mandatory; identity is recorded as baseline.identity_ok instead of
        # becoming a hidden feed/comment fallback.
        if identity is None:
            if require_identity:
                raise PublishError("identity_missing", "A identidade do autor não foi confirmada no dialog ativo; nenhum clique foi feito.")
        else:
            try:
                current_identity = self._identity(root)
            except PublishError as exc:
                if require_identity or exc.reason != "identity_missing":
                    raise
                current_identity = None
            if current_identity is not None and not self._same_identity(page, identity, current_identity):
                raise PublishError("identity_changed", "A identidade do autor mudou; nenhum clique foi feito.")
        dialogs = self._dialog_state(page)
        root_in_dialog = root.evaluate("el => !!el.closest('[role=\"dialog\"]')")
        dialog_count = int(dialogs.get("count", 0) or 0)
        active_composer = dialogs.get("activeComposer")
        composer_count = dialogs.get("composerCount")
        if root_in_dialog:
            if active_composer is None:
                raise PublishError("secondary_dialog" if dialog_count > 1 else "modal_missing", "O snapshot scoped do composer está indisponível; nenhum clique foi feito.")
            if not active_composer:
                reason = "secondary_dialog" if int(composer_count or 0) > 1 else "modal_missing"
                raise PublishError(reason, "Não há um dialog de composer ativo e inequivoco para autorizar o clique.")
            # The root and editor returned by _composer must belong to the
            # same active dialog, not merely to any visible dialog.
            root_is_active = root.evaluate("""el => {
              const dialog = el.closest('[role="dialog"]');
              return !!dialog && window.MacroDiv.activeComposerDialog() === dialog;
            }""")
            if not root_is_active:
                raise PublishError("modal_changed", "O composer foi trocado de dialog; a validação será refeita.")
            blocking_count = dialogs.get("blockingComposerCount")
            if blocking_count is not None and int(blocking_count) > 1:
                raise PublishError("secondary_dialog", "Há mais de um composer com Postar visível; feche o dialog irrelevante antes de continuar.")
        elif dialog_count > 0:
            # Never click an inline composer behind a visible modal, including
            # an empty overlay. The modal path must have an active composer.
            raise PublishError("secondary_dialog", "Há um dialog visível impedindo o composer inline.")
        if root.evaluate("root => window.MacroDiv.busy(root)"):
            raise PublishError("busy", "O Facebook ainda está processando o composer.")
        if media.get("preview_required"):
            counts = root.evaluate("(root, kind) => window.MacroDiv.mediaCounts(root, kind)", "video" if media.get("video") else "image")
            expected = int(media.get("expected") or 0)
            if counts.get("attachments", 0) < expected or counts.get("visual", 0) < expected:
                raise PublishError("media_changed", "A mídia ou sua prévia visual mudou antes do envio.")
        # With media.kind === 'none', no media preview is requested or required.
        # Include a visible disabled Postar button so the stability wait can
        # distinguish 'not mounted' from 'Facebook has not enabled it yet'.
        button = self._root_handle(root, "root => window.MacroDiv.findPublish(root, false)")
        if button is None:
            if allow_next:
                next_button = self._root_handle(root, "root => window.MacroDiv.findNext(root)")
                if next_button is not None and (review_state is None or review_state.get("count", 0) < 2):
                    self._require_common_click_target((root, editor, next_button))
                    if review_state is not None:
                        review_state["count"] = review_state.get("count", 0) + 1
                    self._click_before_send(
                        next_button, "button_timeout",
                        "O botão de revisão não ficou estável; o envio final não foi acionado.",
                    )
                    self._wait(page, 900)
                    return self._validate_common(page, item, message, destination, identity, media, allow_next=False, review_state=review_state, require_identity=require_identity)
            raise PublishError("button_missing", "Postar/Publicar não está habilitado ou exige uma etapa de revisão.")
        try:
            button_in_active_dialog = bool(button.evaluate("el => window.MacroDiv.isActiveComposerControl(el)"))
        except Exception:
            button_in_active_dialog = False
        if not button_in_active_dialog:
            raise PublishError("modal_changed", "O botão de publicação está fora do dialog ativo; nenhum clique foi feito.")
        aria_disabled = button.evaluate("el => !!el.closest('[aria-disabled=\"true\"]')")
        if not button.is_visible() or not button.is_enabled() or button.get_attribute("aria-disabled") == "true" or aria_disabled:
            raise PublishError("button_disabled", "Postar/Publicar está desabilitado.")
        return root, editor, button

    def _stabilize(self, page, validator: Callable[[], tuple], timeout_ms: int = 30000, stable_ms: int = 1600, state: dict[str, Any] | None = None):
        deadline = time.monotonic() + timeout_ms / 1000
        stable_since = None
        previous_box = None
        last_error = None
        token = uuid.uuid4().hex
        max_iterations = max(1, max(0, int(timeout_ms)) // 250 + 2)
        for _ in range(max_iterations):
            if time.monotonic() >= deadline:
                break
            if state is not None:
                self._group_ensure_budget(state)
            try:
                context = validator()
                button = context[-1]
                box = button.bounding_box()
                if not box:
                    raise PublishError("geometry_unavailable", "A geometria do botão não está disponível.")
                current_token = button.evaluate("el => el.__macroDivPublishToken || ''")
                if current_token != token:
                    button.evaluate("(el, value) => { el.__macroDivPublishToken = value; }", token)
                    stable_since = time.monotonic()
                    previous_box = box
                elif previous_box is None or not same_geometry(box, previous_box):
                    stable_since = time.monotonic()
                    previous_box = box
                elif stable_since is not None and time.monotonic() - stable_since >= stable_ms / 1000:
                    # Re-read after the complete stability window. A remount or
                    # geometry change restarts it instead of authorizing a click.
                    fresh_context = validator()
                    fresh = fresh_context[-1]
                    fresh_box = fresh.bounding_box()
                    fresh_token = fresh.evaluate("el => el.__macroDivPublishToken || ''")
                    if fresh_token == token and same_geometry(box, fresh_box):
                        return fresh_context, fresh_box, token
                    stable_since = time.monotonic()
                    previous_box = fresh_box
            except PublishError as exc:
                if exc.reason not in TRANSIENT_REASONS:
                    raise
                last_error = exc
                stable_since = None
                previous_box = None
            except Exception as exc:
                if not is_page_timeout(exc):
                    raise
                # Playwright can time out while waiting for a moving/disabled
                # control. This is a preparation retry, never a second click.
                stable_since = None
                previous_box = None
            if state is not None:
                self._group_ensure_budget(state)
                self._group_wait(page, state, 250)
            else:
                self._wait(page, 250)
        if last_error is not None and last_error.reason == "identity_missing":
            raise last_error
        if state is not None:
            self._group_ensure_budget(state)
        raise PublishError("postar_not_stable", "Postar não ficou habilitado e estável a tempo; nenhum clique foi feito.")

    def _click_and_observe(self, page, item: dict[str, Any], state: dict[str, Any], validator: Callable[[], tuple], baseline: dict[str, Any], media: dict[str, Any], destination: str, timeout_ms: int = 30000, final_validator: Callable[[], tuple] | None = None, require_common_dialog: bool = False, group_modal_close: bool = False) -> dict[str, Any]:
        if group_modal_close:
            state["group_modal_close"] = True
            self._group_ensure_budget(state)
            timeout_ms = self._group_remaining_ms(state, timeout_ms)
        self._capture_modal(page, state)
        result = None
        try:
            try:
                (context, stable_box, token) = self._stabilize(
                    page, validator, timeout_ms=timeout_ms,
                    state=state if group_modal_close else None,
                )
                # Final revalidation is intentionally separate from the stability
                # wait. It never advances another review step after authorization.
                try:
                    context = (final_validator or validator)()
                except PublishError:
                    raise
                except Exception as exc:
                    if is_page_timeout(exc):
                        raise PublishError("button_timeout", "Postar não respondeu a tempo antes do clique; nenhum envio foi acionado.") from exc
                    raise PublishError("button_not_ready", f"A validação final do botão falhou antes do clique: {exc}") from exc
            except PublishError:
                raise
            except Exception as exc:
                if is_page_timeout(exc):
                    raise PublishError("postar_not_stable", "Postar não ficou habilitado e estável a tempo; nenhum clique foi feito.") from exc
                raise
            if group_modal_close:
                self._group_ensure_budget(state)
            button = context[-1]
            final_box = button.bounding_box()
            final_token = button.evaluate("el => el.__macroDivPublishToken || ''")
            if final_token != token or not same_geometry(stable_box, final_box):
                raise PublishError("target_changed", "O controle de envio mudou antes do clique; nenhum clique foi feito.")
            state["url"] = page.url
            if group_modal_close:
                # Keep the exact dialog handle.  A different empty overlay must
                # not be mistaken for the closure of the composer we clicked.
                state["modal_root"] = context[0]
            self._capture_modal(page, state)
            if self.log:
                self.log.record(item.get("submission_id"), "tentativa", attempt=state.get("attempt", 1), strategy="playwright_native_click", url=page.url, grupo_url=destination, reason="native_click_enviado", modal=state.get("modal"))
            # The common-post gate runs after all logging and geometry checks,
            # immediately before the only final API call. If the dialog closed
            # or changed, fail before marking or attempting the click.
            if require_common_dialog:
                self._require_common_click_target(context)
            click_timeout_ms = 15000
            if group_modal_close:
                # Logging and the final dialog gate can be slow too.  Recheck
                # the shared deadline immediately before the only final click.
                self._group_ensure_budget(state)
                click_timeout_ms = self._group_remaining_ms(state, click_timeout_ms)
                if click_timeout_ms <= 0:
                    self._group_ensure_budget(state)
            # Set immediately before the only final API call: loss of its
            # response is uncertain, while a logging/validation failure is not.
            state["click_attempted"] = True
            click_error = None
            try:
                button.click(force=False, timeout=click_timeout_ms)
                state["click_known"] = True
            except Exception as exc:
                state["click_known"] = False
                click_error = exc
                state["click_error"] = str(exc)
                if not group_modal_close:
                    raise PublishError("click_error", f"O clique foi acionado, mas a resposta foi interrompida: {exc}", status="incerto") from exc
            if group_modal_close:
                self._group_wait(page, state, 1200)
                result = self._observe(
                    page, item, state, baseline, media, destination,
                    self._group_remaining_ms(state, timeout_ms),
                )
                if click_error is not None and result.get("status") != "sucesso":
                    result["error"] = str(click_error)
                    result["click_known"] = False
            else:
                self._wait(page, 1200)
                result = self._observe(page, item, state, baseline, media, destination, timeout_ms)
            return result
        finally:
            # Preserve the latest real dialog state for logs and error results,
            # including a failed click or an interrupted observation channel.
            self._capture_modal(page, state)
            if isinstance(result, dict) and isinstance(state.get("modal"), dict) and not group_modal_close:
                result["modal"] = state["modal"]

    def _group_modal_result(self, page, item: dict[str, Any], state: dict[str, Any], baseline: dict[str, Any], destination: str, status: str, reason: str, message: str, modal: dict[str, Any], evidence: dict[str, Any], restriction: bool = False) -> dict[str, Any]:
        baseline = dict(baseline or state.get("baseline") or {})
        baseline.setdefault("identity_ok", False)
        clicked = bool(state.get("click_attempted"))
        known_click = bool(state.get("click_known"))
        return {
            "status": status, "ok": status == "sucesso", "motivo": message,
            "reason": reason, "error": state.get("click_error"),
            "submission_id": item.get("submission_id"), "destination": destination,
            "url": getattr(page, "url", None) or destination, "attempt": state.get("attempt", 1),
            "strategy_id": "playwright_native_click" if clicked else None,
            "strategy": {
                "strategyId": "t01_native_click", "activation": "native",
                "activated": clicked, "responseKnown": known_click,
            } if clicked else None,
            "attempted": clicked, "click_attempted": clicked, "click_known": known_click,
            "keepTab": True, "baseline": baseline, "verification": state.get("verification"),
            "modal": normalize_modal(modal), "modal_error": state.get("modal_error"),
            "catalogConfirmation": {
                "confirmed": status == "sucesso", "submissionId": item.get("submission_id"),
                "strategyId": "t01_native_click", "signal": "modal_closed_after_click",
                "dialogStillOpen": False, "observedAt": _now_ms(),
            } if status == "sucesso" else None,
            "restriction": restriction, "evidence": evidence,
        }

    def _group_dialog_closed(self, page, state: dict[str, Any]) -> tuple[bool | None, BaseException | None]:
        """Return closure of the exact pre-click dialog, never a lookalike."""
        root = state.get("modal_root")
        if root is None:
            return None, PublishError(
                "modal_root_missing", "O handle do dialog clicado não está disponível para confirmar o fechamento."
            )
        root_missing = False
        try:
            present = root.evaluate("el => el.isConnected && !!el.getClientRects().length && !el.closest('[hidden], [aria-hidden=\"true\"]')")
            if present is True:
                return False, None
            if present is False:
                root_missing = True
        except Exception as exc:
            # Never use a page-wide closed snapshot to override a failed read
            # of the exact dialog handle.
            return None, exc
        try:
            raw_dialogs = self._dialog_state(page)
            dialogs = normalize_modal(raw_dialogs)
        except Exception as exc:
            # A detached handle alone is not proof of a clean close: React can
            # remount the composer.  Without a fresh DOM snapshot stay unsure.
            return None, exc
        if dialogs.get("open") is True:
            if root_missing:
                # A new active composer means a remount, not a closed dialog.
                # Only an inert/empty overlay beside the closed composer is
                # ignored for this confirmation.
                composer_count = raw_dialogs.get("composerCount", 0) if isinstance(raw_dialogs, dict) else 0
                try:
                    has_composer = bool(raw_dialogs.get("activeComposer")) or int(composer_count or 0) > 0
                except (TypeError, ValueError):
                    has_composer = True
                if has_composer:
                    return False, None
                return True, None
            return False, None
        if dialogs.get("closed") is True:
            return True, None
        return None, None

    def _observe_group_modal(self, page, item: dict[str, Any], state: dict[str, Any], baseline: dict[str, Any], destination: str, timeout_ms: int) -> dict[str, Any]:
        """Confirm success only when the clicked Criar post dialog closes."""
        timeout_ms = max(0, int(timeout_ms))
        if not state.get("click_attempted"):
            return self._group_modal_result(
                page, item, state, baseline, destination, "incerto",
                "click_not_attempted", "Não há clique registrado; a publicação não pode ser marcada como sucesso.",
                normalize_modal(state.get("modal")),
                {"kind": "observation", "stage": "antes do clique", "text": "Nenhum clique registrado.", "url": getattr(page, "url", None) or destination, "observedAt": _now_ms(), "dialogClosed": False},
            )
        deadline = time.monotonic() + timeout_ms / 1000
        # The iteration cap also protects lightweight adapters whose clock or
        # wait method is a test double and does not advance monotonic time.
        max_reads = max(1, timeout_ms // GROUP_PUBLICATION_POLL_MS + 2)
        last_error = None
        for _ in range(max_reads):
            if not same_group(getattr(page, "url", "") or "", destination):
                return self._group_modal_result(
                    page, item, state, baseline, destination, "incerto",
                    "destination_changed_after_click",
                    "O clique foi acionado, mas a aba mudou de grupo; confirme manualmente antes de repetir.",
                    normalize_modal(state.get("modal")),
                    {"kind": "observation", "stage": "após o clique", "text": "O destino mudou após o clique", "url": getattr(page, "url", None), "observedAt": _now_ms(), "dialogClosed": False},
                )
            closed, error = self._group_dialog_closed(page, state)
            if error is not None:
                last_error = error
            if closed is True and (
                state.get("group_deadline") is None
                or time.monotonic() < float(state["group_deadline"])
            ):
                modal = normalize_modal({"open": False, "closed": True, "count": 0, "reason": "dialog_closed"})
                state["modal"] = modal
                evidence = {
                    "kind": "modal_confirmation", "stage": "após o clique",
                    "text": "O dialog ativo de Criar post fechou após o clique.",
                    "url": getattr(page, "url", None) or destination,
                    "observedAt": _now_ms(), "dialogClosed": True,
                }
                return self._group_modal_result(
                    page, item, state, baseline, destination, "sucesso",
                    "modal_closed_after_click", "O dialog de Criar post fechou após o clique.",
                    modal, evidence,
                )
            if state.get("group_deadline") is not None and time.monotonic() >= float(state["group_deadline"]):
                break
            remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
            if remaining_ms <= 0:
                break
            self._group_wait(page, state, min(GROUP_PUBLICATION_POLL_MS, remaining_ms))
        modal = normalize_modal(state.get("modal"))
        detail = f" Detalhe: {last_error}" if last_error is not None else ""
        return self._group_modal_result(
            page, item, state, baseline, destination, "incerto",
            "modal_close_timeout",
            "O clique foi acionado, mas o dialog não fechou no prazo restante do orçamento de 120 s. Confira o Facebook antes de repetir." + detail,
            modal,
            {"kind": "observation", "stage": "após o clique", "text": "O dialog não confirmou fechamento dentro do prazo.", "url": getattr(page, "url", None) or destination, "observedAt": _now_ms(), "dialogClosed": False},
        )

    def _observe(self, page, item: dict[str, Any], state: dict[str, Any], baseline: dict[str, Any], media: dict[str, Any], destination: str, timeout_ms: int) -> dict[str, Any]:
        if state.get("group_modal_close"):
            return self._observe_group_modal(page, item, state, baseline, destination, timeout_ms)
        try:
            monitored = page.evaluate("milliseconds => globalThis.__macroDivMonitor.wait(milliseconds)", max(0, int(timeout_ms)))
        except Exception as exc:
            # If even the observation channel fails after input, never turn that
            # into a successful post or retry the click.
            return self._error_result(item, state, PublishError("observation_failed", f"O envio foi acionado, mas a observação falhou: {exc}", status="incerto"))
        try:
            modal = normalize_modal(self._dialog_state(page))
            state["modal"] = modal
            state["url"] = page.url
            verification = page.evaluate("() => globalThis.__macroDivMonitor.context()")
            state["verification"] = verification
        except Exception as exc:
            modal = normalize_modal(state.get("modal"))
            if modal.get("reason") == "not_observed":
                modal["reason"] = "modal_unavailable"
            state["modal"] = modal
            state["modal_error"] = str(exc)
            verification = state.get("verification")
        status = str(monitored.get("status") or "incerto") if isinstance(monitored, dict) else "incerto"
        evidence = monitored.get("evidence") if isinstance(monitored, dict) else None
        reason = str(monitored.get("reason") or monitored.get("motivo") or "observation") if isinstance(monitored, dict) else "observation"
        if reason == "observation" and modal.get("reason") not in {"not_observed", "dialog_unknown"}:
            reason = str(modal["reason"])
        message = str(monitored.get("motivo") or monitored.get("reason") or "O Facebook não confirmou a publicação.") if isinstance(monitored, dict) else "O Facebook não confirmou a publicação."
        restriction = status in {"restrito", "suspenso"}
        explicit_failure = (
            isinstance(evidence, dict)
            and evidence.get("kind") == "facebook_message"
            and evidence.get("stage") == "resultado"
        )
        if status in {"falha", "restrito", "suspenso", "indisponivel"}:
            if explicit_failure:
                final_status = "falha"
            else:
                # A native click may already have reached Facebook.  A generic
                # observation is not independent proof that nothing was posted.
                final_status = "incerto"
                reason = "click_outcome_unconfirmed"
                message = "O clique foi acionado, mas a resposta não confirma o resultado. Confira o Facebook antes de repetir."
        elif status in {"pendente", "analise"}:
            final_status = "incerto"
            reason = "pending_approval"
            message = "O Facebook informou pendência de aprovação; a publicação ainda não foi confirmada como publicada."
        elif status == "sucesso" and isinstance(evidence, dict) and evidence.get("kind") in {"own_post", "facebook_message"}:
            final_status = "sucesso"
            reason = "own_post" if evidence.get("kind") == "own_post" else "facebook_notice"
        elif modal.get("closed") is True and status == "incerto":
            # Closing a dialog is not proof that a post exists.  It can also be
            # a cancel, a validation error or a React remount.  Keep the known
            # click uncertain and require independent Facebook evidence.
            final_status = "incerto"
            reason = "modal_closed_unconfirmed"
            message = "O modal fechou, mas o Facebook não confirmou uma publicação nova. Confira o grupo antes de repetir."
        else:
            final_status = "incerto"
            reason = reason or "confirmation_missing"
            message = "O clique foi acionado, mas o Facebook não forneceu confirmação suficiente. Confira o grupo antes de repetir."
        if final_status == "sucesso" and not same_destination(page.url, destination):
            final_status = "incerto"
            reason = "destination_changed_after_click"
            message = "O clique foi acionado, mas a aba mudou de destino; confirme manualmente antes de repetir."
        if final_status == "sucesso" and (not isinstance(baseline, dict) or baseline.get("complete") is not True):
            final_status = "incerto"
            reason = "incomplete_baseline"
            message = "O Facebook indicou uma resposta, mas a baseline anterior está incompleta; confirme manualmente antes de repetir."
        if final_status == "sucesso":
            confirmation = {
                "confirmed": True, "submissionId": item.get("submission_id"),
                "strategyId": "t01_native_click", "signal": reason,
                "dialogStillOpen": modal.get("open"), "observedAt": _now_ms(),
            }
        else:
            confirmation = None
        return {
            "status": final_status, "ok": final_status == "sucesso", "motivo": message,
            "reason": reason, "error": None, "submission_id": item.get("submission_id"),
            "destination": destination, "url": page.url, "attempt": 1,
            "strategy_id": "playwright_native_click",
            "strategy": {"strategyId": "t01_native_click", "activation": "native", "activated": True},
            "attempted": True, "click_attempted": True, "click_known": bool(state.get("click_known")),
            "keepTab": True, "baseline": baseline, "verification": verification,
            "modal": modal, "modal_error": state.get("modal_error"),
            "catalogConfirmation": confirmation, "restriction": restriction,
            "evidence": evidence or {"kind": "observation", "stage": "após o clique", "text": message, "url": page.url, "observedAt": _now_ms()},
        }

    def _publish_common(self, page, item: dict[str, Any], state: dict[str, Any], message: str, destination: str, cancel_event) -> dict[str, Any]:
        # A sale group opens on its classifieds surface; move to the Discussion
        # tab (and wait for the real transition) before touching the composer.
        if not self._composer(page):
            self._ensure_discussion_tab(page, item, state)
        composer = self._open_common_composer(
            page, "discussion", item, state,
        )
        if not composer:
            self._capture_modal(page, state)
            raise PublishError("modal_missing", "Não foi possível abrir o dialog ativo de Criar post; nenhuma publicação foi acionada.")
        self._capture_modal(page, state)
        self._cancelled(cancel_event, state)
        self._write_common_message(page, message)
        # The user-facing budget starts after the editor write is confirmed,
        # not while the group page is loading or while text is being entered.
        self._start_group_budget(state)
        self._group_ensure_budget(state)
        composer = self._require_common_composer(self._wait_composer(page, 10))
        root, _ = composer
        media = self._attach_media(page, item, root, require_dialog=True, state=state)
        self._group_ensure_budget(state)
        # Identity is optional for group publication, but it is still read only
        # in the active dialog.  A missing author is recorded in the baseline;
        # modal/editor/button failures continue to block the final click.
        identity = None
        try:
            identity = self._wait_identity(page, root, attempts=40, state=state)
        except PublishError as exc:
            if exc.reason != "identity_missing":
                raise
        self._capture_modal(page, state)
        baseline_context = self._arm_modal_baseline(page, item, message, destination, media, identity)
        state["baseline"] = baseline_context["baseline"]
        state["verification"] = baseline_context
        state["group_modal_close"] = True

        review_state = state.setdefault("review", {"count": 0})

        def validator():
            self._cancelled(cancel_event, state)
            self._group_ensure_budget(state)
            return self._validate_common(
                page, item, message, destination, identity, media,
                allow_next=True, review_state=review_state, require_identity=False,
            )

        def final_validator():
            self._cancelled(cancel_event, state)
            self._group_ensure_budget(state)
            return self._validate_common(
                page, item, message, destination, identity, media,
                allow_next=False, review_state=review_state, require_identity=False,
            )

        return self._click_and_observe(
            page, item, state, validator, baseline_context["baseline"], media, destination,
            int(item.get("confirmation_timeout_ms", 30000)), final_validator=final_validator,
            require_common_dialog=True, group_modal_close=True,
        )

    # Sale/marketplace uses the same final click barrier, but its own form
    # fields and destination. It is implemented below without treating a sale
    # form as a fallback for a common post.
    def _publish_sale(self, page, item: dict[str, Any], state: dict[str, Any], message: str, destination: str, mode: str, cancel_event) -> dict[str, Any]:
        listing = validate_listing(item.get("listing") or {}, mode)
        if listing.get("kind") != "item":
            # Open only the requested form and leave a clear manual handoff. No
            # content is sent and no automatic success is claimed.
            root = self._open_sale_form(page, destination)
            if root is None:
                raise PublishError("sale_form_missing", "O formulário específico não foi identificado; nenhuma publicação foi acionada.")
            raise PublishError("manual_listing_required", "O formulário específico foi aberto. Complete os campos e publique manualmente no Facebook.")
        root = self._open_sale_form(page, destination)
        if root is None:
            raise PublishError("sale_form_missing", "O formulário de item não foi identificado; nenhuma publicação foi acionada.")
        self._capture_modal(page, state)
        root = self._fill_sale_fields(page, root, listing, message) or root
        media = self._attach_media(page, item, root)
        if mode == "marketplace" and not media.get("photos"):
            raise PublishError("marketplace_photo_required", "Marketplace exige ao menos uma foto.")
        baseline_context = self._arm_baseline(page, item, message, destination, media, None, "sale")
        state["baseline"] = baseline_context["baseline"]
        state["verification"] = baseline_context

        def validator():
            self._cancelled(cancel_event, state)
            return self._validate_sale(page, root, listing, message, media, destination)

        return self._click_and_observe(page, item, state, validator, baseline_context["baseline"], media, destination, int(item.get("confirmation_timeout_ms", 30000)))

    def _open_sale_form(self, page, destination: str):
        # Marketplace normally opens the item form directly. Group sales need
        # one explicit native click on the visible sell control.
        root = self._element(page, "() => window.MacroDiv.findSaleRoot?.() || null")
        if root is not None:
            return root
        if group_base_url(destination):
            opener = self._element(page, """() => {
              const pattern = /^(vender algo|vender item|vender um item|sell something|sell an item|criar anuncio|create listing)$/;
              return [...document.querySelectorAll('button,[role="button"],a[href]')].find(element => {
                if (!window.MacroDiv.enabled(element) || element.closest('[role="article"],[role="comment"],nav')) return false;
                return window.MacroDiv.labels(element).some(label => pattern.test(label));
              }) || null;
            }""")
            if opener is None:
                return None
            self._click_before_send(
                opener, "sale_form_timeout",
                "O gatilho do formulário de venda não ficou estável; nenhuma publicação foi acionada.",
            )
            for _ in range(30):
                root = self._element(page, "() => window.MacroDiv.findSaleRoot?.() || null")
                if root is not None:
                    return root
                self._wait(page, 250)
        return None

    def _fill_sale_fields(self, page, root, listing: dict[str, Any], message: str):
        # Expand details before looking for fields: Facebook commonly hides
        # description and location behind this preparation step.
        if not root.evaluate("root => !!window.MacroDiv.field(root, 'description') && !!window.MacroDiv.field(root, 'location')"):
            details = root.evaluate_handle("root => [...root.querySelectorAll('button,[role=\"button\"],summary')].find(e => window.MacroDiv.enabled(e) && /^(mais detalhes|more details)$/.test(window.MacroDiv.norm(window.MacroDiv.textOf(e))))").as_element()
            if details is not None:
                self._click_before_send(
                    details, "sale_field_timeout",
                    "A seção de detalhes do anúncio não ficou estável; nenhuma publicação foi acionada.",
                )
                self._wait(page, 600)
                root = self._element(page, "() => window.MacroDiv.findSaleRoot?.() || null") or root
        values = {
            "title": listing.get("title", ""), "price": listing.get("price", ""),
            "description": message, "location": listing.get("location", ""),
        }
        if listing.get("category"):
            values["category"] = listing["category"]
        condition_labels = {
            "new": ["Novo", "New"],
            "like_new": ["Usado - estado de novo", "Usado - como novo", "Used - Like New"],
            "good": ["Usado - em boas condições", "Usado - em bom estado", "Used - Good"],
            "fair": ["Usado - em condições razoáveis", "Used - Fair"],
        }
        if root.evaluate("root => !!window.MacroDiv.field(root, 'condition')"):
            values["condition"] = condition_labels[listing["condition"]][0]
        for name, value in values.items():
            field = root.evaluate_handle("(root, name) => window.MacroDiv.field(root, name)", name).as_element()
            if field is None:
                if name in {"category", "condition"}:
                    continue
                raise PublishError("sale_field_missing", f"O campo {name} não foi encontrado no formulário de venda.")
            self._fill_field(page, field, str(value), name)
        return root

    def _fill_field(self, page, field, value: str, name: str) -> None:
        tag = field.evaluate("el => el.tagName")
        if tag == "SELECT":
            field.select_option(label=value, timeout=5000)
        else:
            self._write_editor(field, value)
        self._wait(page, 350)
        if name == "location":
            # A typed city is not confirmation. If Facebook presents suggestions,
            # exactly one matching suggestion must be selected.
            option = self._element(page, """(wanted) => {
              const norm = window.MacroDiv.norm;
              const city = norm(String(wanted).split(',')[0]);
              return [...document.querySelectorAll('[role="option"],[role="listbox"] [role="button"],[role="dialog"] [role="button"]')].find(element => {
                if (!window.MacroDiv.enabled(element)) return false;
                const text = norm(window.MacroDiv.textOf(element));
                return text === city + ' cidade' || text === city + ' city' || text === norm(wanted) || text.startsWith(norm(wanted) + ', ');
              }) || null;
            }""", value)
            visible_options = page.evaluate("""() => [...document.querySelectorAll('[role="option"],[role="listbox"] [role="button"]')].filter(window.MacroDiv.visible).length""")
            if option is not None:
                option.click(force=False, timeout=5000)
                self._wait(page, 500)
            elif visible_options:
                raise PublishError("location_not_confirmed", "A localização não foi confirmada nas sugestões do Facebook.")
        actual = field.evaluate("el => el.matches('input,textarea,select') ? el.value : (typeof el.innerText === 'string' ? el.innerText : el.textContent || '')")
        if name == "price":
            from .urls import parse_price
            if parse_price(actual) != parse_price(value):
                raise PublishError("sale_value_changed", "O campo Preço não confirmou o valor informado.")
        elif name != "location" and not same_editor_text(actual, value):
            raise PublishError("sale_value_changed", f"O campo {name} não confirmou o valor informado.")

    def _validate_sale(self, page, original_root, listing: dict[str, Any], message: str, media: dict[str, Any], destination: str):
        if destination == "https://www.facebook.com/marketplace/create/item/":
            if not same_destination(page.url, destination):
                raise PublishError("destination_changed", "A página Marketplace mudou antes do envio.")
        elif not same_group(page.url, destination):
            raise PublishError("destination_changed", "A página do grupo mudou antes do envio.")
        root = self._element(page, "() => window.MacroDiv.findSaleRoot?.() || null")
        if root is None or not root.evaluate("el => el.isConnected"):
            raise PublishError("modal_missing", "O formulário de venda não está mais aberto.")
        dialogs = self._dialog_state(page)
        root_in_dialog = root.evaluate("el => !!el.closest('[role=\"dialog\"]')")
        dialog_count = dialogs.get("count", 0)
        if dialog_count > 1 or (root_in_dialog and dialog_count != 1) or (not root_in_dialog and dialog_count > 0):
            raise PublishError("secondary_dialog" if dialog_count > 1 or not root_in_dialog else "modal_missing", "É necessário um único modal para autorizar o envio, ou o formulário inline sem outro modal.")
        if root.evaluate("root => window.MacroDiv.busy(root)"):
            raise PublishError("busy", "O Facebook ainda está processando o formulário.")
        expected_values = {"title": listing.get("title"), "price": listing.get("price"), "description": message, "location": listing.get("location")}
        for name, expected in expected_values.items():
            field = root.evaluate_handle("(root, name) => window.MacroDiv.field(root, name)", name).as_element()
            if field is None:
                raise PublishError("sale_field_missing", f"O campo {name} desapareceu antes do envio.")
            actual = field.evaluate("el => el.matches('input,textarea,select') ? el.value : (typeof el.innerText === 'string' ? el.innerText : el.textContent || '')")
            if name == "price":
                from .urls import parse_price
                valid = parse_price(actual) == parse_price(expected)
            elif name == "location":
                valid = window_location_match(actual, expected)
            else:
                valid = same_editor_text(actual, expected)
            if not valid:
                raise PublishError("sale_value_changed", f"O campo {name} foi alterado antes do envio.")
        if media.get("preview_required"):
            counts = root.evaluate("(root, kind) => window.MacroDiv.mediaCounts(root, kind)", "video" if media.get("video") else "image")
            expected = int(media.get("expected") or 0)
            if counts.get("attachments", 0) < expected or counts.get("visual", 0) < expected:
                raise PublishError("media_changed", "A mídia ou sua prévia visual mudou antes do envio.")
        button = root.evaluate_handle("root => window.MacroDiv.findPublish(root, true)").as_element()
        if button is None or not button.is_visible() or not button.is_enabled() or button.get_attribute("aria-disabled") == "true":
            raise PublishError("button_missing", "Postar/Publicar não está habilitado no formulário de venda.")
        return root, root, button


def publicar_grupo_com_retentativa(
    page,
    url: str,
    texto: str,
    anexos: Any,
    log_dir: str | Path | None,
    submission_id: str,
) -> dict[str, Any]:
    """Publish one group with bounded preparation retries and one final click.

    The six positional values are the complete public backend contract.
    ``anexos`` accepts a list of paths/references or
    ``{"photos": ..., "video": ...}``.  The 120-second deadline is initialized
    by ``Publisher`` immediately after the editor write is confirmed.
    Preparation retries never reload a draft and never repeat the final
    Postar/Publicar click.
    """
    photos, video = _attachment_fields(anexos)
    submission_id = str(submission_id or uuid.uuid4().hex)
    context = _GROUP_PUBLICATION_CONTEXT.get()
    if context is not None:
        publisher = context["publisher"]
        item = context["item"]
        state = context["state"]
        cancel_event = context["cancel_event"]
        if publisher.log is None and log_dir:
            publisher.log = LogManager(log_dir)
        return publisher._publish_common(page, item, state, texto, url, cancel_event)

    publisher = Publisher(
        log_manager=LogManager(log_dir) if log_dir else None,
        media_manager=_AttachmentResolver(),
    )
    item = {
        "submission_id": submission_id, "group_url": url, "mode": "common",
        "message": texto, "photos": photos, "video": video,
    }
    return publisher.publish_on_page(page, item)


def window_location_match(actual: str, expected: str) -> bool:
    from .urls import normalize_text
    left = normalize_text(actual).replace(" ,", ",")
    right = normalize_text(expected)
    city = right.split(",")[0].strip()
    return left == right or left.startswith(right + ", ") or left in {city, city + " cidade", city + " city"}
