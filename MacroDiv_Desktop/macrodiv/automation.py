"""Safe Facebook publishing through Playwright/CDP.

The important safety invariant is at the bottom of this module: once the final
native click is attempted, there is no DOM fallback and no second click. An
unknown outcome remains uncertain and the controlled tab is left for review.
"""
from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import Any, Callable

from .logs import DEBUG_MODAL_REASONS, normalize_modal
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

    def publish(self, browser, item: dict[str, Any], cancel_event=None) -> dict[str, Any]:
        """Execute one queue item. This method never retries the item itself."""
        state: dict[str, Any] = {"click_attempted": False, "click_known": False, "url": item.get("group_url"), "reload_budget": [0]}
        if self.log:
            self.log.record(
                item.get("submission_id") or uuid.uuid4().hex, "inicio",
                attempt=1, strategy=None, url=item.get("group_url"), grupo_url=item.get("group_url"),
                reason="preparando", modal={"open": None, "count": None},
            )
        try:
            result = browser.call(lambda service: self._publish(service, item, state, cancel_event))
        except BaseException as exc:
            result = self._error_result(item, state, exc)
        self._write_debug_modal(item, state, result)
        if self.log:
            self.log.record(
                item.get("submission_id") or uuid.uuid4().hex, "resultado",
                attempt=result.get("attempt", 1), strategy=result.get("strategy_id"),
                url=result.get("url"), grupo_url=result.get("destination"),
                error=result.get("error"), reason=result.get("reason"), modal=result.get("modal"),
                status=result.get("status"), click_attempted=result.get("click_attempted"),
                click_known=result.get("click_known"), baseline=result.get("baseline"),
            )
        return result

    def _publish(self, service, item: dict[str, Any], state: dict[str, Any], cancel_event) -> dict[str, Any]:
        mode = normalize_mode(item.get("mode", "common"))
        destination = item.get("group_url") or ("https://www.facebook.com/marketplace/create/item/" if mode == "marketplace" else "")
        if mode == "marketplace":
            destination = "https://www.facebook.com/marketplace/create/item/"
        elif not group_base_url(destination):
            raise PublishError("destination_invalid", "O link do grupo é inválido.")
        variation = item.get("variation") if isinstance(item.get("variation"), dict) else {}
        message = self.prepare_message(item.get("message", variation.get("text", variation.get("message", ""))))
        state["url"] = destination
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
        page.bring_to_front()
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
            if mode in {"common"}:
                return self._publish_common(page, item, state, message, destination, cancel_event)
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
        composer = self._wait_composer(page, 4)
        if composer:
            return composer
        # A visible but still mounting dialog must get the full composer wait.
        # In particular, never fall through to a feed opener behind it.
        if self._dialog_state(page).get("open"):
            return self._wait_composer(page, 40)
        if state is not None:
            self._wait_before_opener(page, item or {}, state)
            # A reload can change the DOM; re-check before finding a trigger.
            composer = self._wait_composer(page, 4)
            if composer:
                return composer
            if self._dialog_state(page).get("open"):
                return self._wait_composer(page, 40)
        if mode == "discussion":
            discussion = self._element(page, "() => window.MacroDiv.findDiscussion()")
            if discussion is not None:
                self._click_before_send(
                    discussion, "composer_open_timeout",
                    "A aba Discussão não ficou estável para abrir o composer; nenhum envio foi acionado.",
                )
                composer = self._wait_composer(page, 30)
                if composer:
                    return composer
        opener = self._element(page, "() => window.MacroDiv.findOpener()")
        if opener is None:
            return None
        # Opening a composer is preparation, not the final POST. The retry is
        # restricted to the opener and is never a second final Postar click.
        return self._click_composer_trigger(
            page, opener,
            "O gatilho do composer não ficou visível, habilitado e estável; nenhum envio foi acionado.",
        )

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

    def _wait_existing_media(self, page, root, kind: str, expected: int, before: dict[str, Any], require_dialog: bool = False) -> dict[str, Any]:
        """Reuse an exactly matching attachment set without uploading it again."""
        deadline = time.monotonic() + (180 if kind == "video" else 30)
        stable = 0
        counts = before
        while time.monotonic() < deadline:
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
            self._wait(page, 400)
        raise PublishError("media_preview", "A mídia já anexada não apresentou todas as pré-visualizações; nenhum clique de publicação foi feito.")

    def _attach_media(self, page, item: dict[str, Any], root, supplied: dict[str, Any] | None = None, require_dialog: bool = False) -> dict[str, Any]:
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
            return self._wait_existing_media(page, root, kind, expected, before, require_dialog=require_dialog)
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
                    with page.expect_file_chooser(timeout=5000) as chooser_info:
                        add_button.click(force=False, timeout=5000)
                    if require_dialog:
                        self._require_common_root(root)
                        try:
                            add_button_in_active_dialog = bool(add_button.evaluate("el => window.MacroDiv.isActiveComposerControl(el)"))
                        except Exception:
                            add_button_in_active_dialog = False
                        if not add_button_in_active_dialog:
                            raise PublishError("media_root_changed", "O dialog de anexo mudou antes da seleção; nenhum arquivo foi enviado.")
                    chooser_info.value.set_files(files, timeout=10000)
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
                    file_input.set_input_files(files, timeout=10000)
                except Exception as exc:
                    raise PublishError("media_upload", f"O Facebook recusou os anexos: {exc}") from exc
        elif not chooser_used:
            detail = f": {upload_error}" if upload_error is not None else ""
            raise PublishError("media_input_missing", "Nenhum campo de mídia ou dropzone reconhecível foi encontrado no modal ativo; a publicação não foi acionada." + detail)
        deadline = time.monotonic() + (180 if video else 75)
        stable = 0
        last_reason = "O Facebook não confirmou a pré-visualização visual de todos os anexos."
        while time.monotonic() < deadline:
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

    def _wait_identity(self, page, root, attempts: int = 40) -> dict[str, Any]:
        """Wait for identity only in the exact active Criar post dialog."""
        last_error = None
        for attempt in range(max(1, int(attempts))):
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
                if exc.reason in {"modal_missing", "modal_changed"}:
                    raise
                last_error = exc
            except Exception as exc:
                last_error = exc
            if attempt + 1 < max(1, int(attempts)):
                self._wait(page, 250)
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

    def _dialog_state(self, page) -> dict[str, Any]:
        return page.evaluate("() => window.MacroDiv.dialogState()")

    def _validate_common(self, page, item, message: str, destination: str, identity: dict[str, Any], media: dict[str, Any], allow_next: bool = False, review_state: dict[str, int] | None = None):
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
        if identity is None:
            raise PublishError("identity_missing", "A identidade do autor não foi confirmada no dialog ativo; nenhum clique foi feito.")
        current_identity = self._identity(root)
        if not self._same_identity(page, identity, current_identity):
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
                    return self._validate_common(page, item, message, destination, identity, media, allow_next=False, review_state=review_state)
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

    def _stabilize(self, page, validator: Callable[[], tuple], timeout_ms: int = 30000, stable_ms: int = 1600):
        deadline = time.monotonic() + timeout_ms / 1000
        stable_since = None
        previous_box = None
        last_error = None
        token = uuid.uuid4().hex
        while time.monotonic() < deadline:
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
            self._wait(page, 250)
        if last_error is not None and last_error.reason == "identity_missing":
            raise last_error
        raise PublishError("postar_not_stable", "Postar não ficou habilitado e estável a tempo; nenhum clique foi feito.")

    def _click_and_observe(self, page, item: dict[str, Any], state: dict[str, Any], validator: Callable[[], tuple], baseline: dict[str, Any], media: dict[str, Any], destination: str, timeout_ms: int = 30000, final_validator: Callable[[], tuple] | None = None, require_common_dialog: bool = False) -> dict[str, Any]:
        self._capture_modal(page, state)
        result = None
        try:
            try:
                (context, stable_box, token) = self._stabilize(page, validator)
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
            button = context[-1]
            final_box = button.bounding_box()
            final_token = button.evaluate("el => el.__macroDivPublishToken || ''")
            if final_token != token or not same_geometry(stable_box, final_box):
                raise PublishError("target_changed", "O controle de envio mudou antes do clique; nenhum clique foi feito.")
            state["url"] = page.url
            self._capture_modal(page, state)
            if self.log:
                self.log.record(item.get("submission_id"), "tentativa", attempt=1, strategy="playwright_native_click", url=page.url, grupo_url=destination, reason="native_click_enviado", modal=state.get("modal"))
            # The common-post gate runs after all logging and geometry checks,
            # immediately before the only final API call. If the dialog closed
            # or changed, fail before marking or attempting the click.
            if require_common_dialog:
                self._require_common_click_target(context)
            # Set immediately before the only final API call: loss of its
            # response is uncertain, while a logging/validation failure is not.
            state["click_attempted"] = True
            try:
                button.click(force=False, timeout=15000)
                state["click_known"] = True
            except Exception as exc:
                state["click_known"] = False
                raise PublishError("click_error", f"O clique foi acionado, mas a resposta foi interrompida: {exc}", status="incerto") from exc
            self._wait(page, 1200)
            result = self._observe(page, item, state, baseline, media, destination, timeout_ms)
            return result
        finally:
            # Preserve the latest real dialog state for logs and error results,
            # including a failed click or an interrupted observation channel.
            self._capture_modal(page, state)
            if isinstance(result, dict) and isinstance(state.get("modal"), dict):
                result["modal"] = state["modal"]

    def _observe(self, page, item: dict[str, Any], state: dict[str, Any], baseline: dict[str, Any], media: dict[str, Any], destination: str, timeout_ms: int) -> dict[str, Any]:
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
        composer = self._open_common_composer(
            page, str(item.get("original_mode") or item.get("mode") or "common"), item, state,
        )
        if not composer:
            self._capture_modal(page, state)
            raise PublishError("modal_missing", "Não foi possível abrir o dialog ativo de Criar post; nenhuma publicação foi acionada.")
        self._capture_modal(page, state)
        self._cancelled(cancel_event, state)
        self._write_common_message(page, message)
        composer = self._require_common_composer(self._wait_composer(page, 10))
        root, _ = composer
        media = self._attach_media(page, item, root, require_dialog=True)
        # Identity is mandatory and is read only from the same active dialog.
        # There is no missing-identity or feed fallback for a common post.
        identity = self._wait_identity(page, root, attempts=40)
        self._capture_modal(page, state)
        baseline_context = self._arm_baseline(page, item, message, destination, media, identity, "common")
        state["baseline"] = baseline_context["baseline"]
        state["verification"] = baseline_context

        review_state = state.setdefault("review", {"count": 0})

        def validator():
            self._cancelled(cancel_event, state)
            return self._validate_common(
                page, item, message, destination, identity, media,
                allow_next=True, review_state=review_state,
            )

        def final_validator():
            self._cancelled(cancel_event, state)
            return self._validate_common(
                page, item, message, destination, identity, media,
                allow_next=False, review_state=review_state,
            )

        return self._click_and_observe(
            page, item, state, validator, baseline_context["baseline"], media, destination,
            int(item.get("confirmation_timeout_ms", 30000)), final_validator=final_validator,
            require_common_dialog=True,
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


def window_location_match(actual: str, expected: str) -> bool:
    from .urls import normalize_text
    left = normalize_text(actual).replace(" ,", ",")
    right = normalize_text(expected)
    city = right.split(",")[0].strip()
    return left == right or left.startswith(right + ", ") or left in {city, city + " cidade", city + " city"}
