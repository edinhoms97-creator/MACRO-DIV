"""Text preparation and editor I/O for the Desktop Publisher.

This module deliberately has no UI or extension dependency.  It owns the
content contract: CR/LF representation is normalized, but spaces, paragraph
breaks and URLs are content and are never rewritten.  Playwright elements are
passed in by :mod:`macrodiv.automation`; no browser is created here.
"""
from __future__ import annotations

from typing import Any

from .urls import exact_text, valid_message


# Playwright's fill() is the preferred path for both native fields and
# contenteditable elements.  It focuses the element, replaces its contents and
# emits the input event expected by React.  The DOM expression remains as a
# fallback for lightweight adapters which do not implement fill().  In
# particular, do not blur here: Facebook may reconcile the editor on blur.
WRITE_CONTENTEDITABLE = r"""(el, value) => {
  const text = String(value ?? '').replace(/\r\n?/g, '\n');
  el.focus();
  el.style?.setProperty('white-space', 'pre-wrap', 'important');
  // Keep the textContent assignment as an explicit clear operation.  The
  // native insertText path below creates real editor input events; the manual
  // fragment is only used when execCommand is unavailable.
  el.textContent = '';
  let inserted = false;
  try {
    inserted = document.execCommand('insertText', false, text);
  } catch (_) {
    inserted = false;
  }
  if (!inserted || !el.textContent) {
    const fragment = document.createDocumentFragment();
    text.split('\n').forEach((line, index) => {
      if (index) fragment.appendChild(document.createElement('br'));
      fragment.appendChild(document.createTextNode(line));
    });
    el.appendChild(fragment);
  }
  let event;
  try {
    event = new InputEvent('input', {
      bubbles: true, data: text, inputType: 'insertText',
    });
  } catch {
    event = new Event('input', { bubbles: true });
  }
  el.dispatchEvent(event);
}"""

READ_EDITOR = "el => window.MacroDiv.editorValue(el)"
IS_TEXT_FIELD = "el => el.matches('input,textarea')"
IS_CONTENTEDITABLE = "el => el.matches('[contenteditable]') && el.isContentEditable"
IS_FOCUSED = "el => document.activeElement === el"


class EditorWriteError(RuntimeError):
    """A focus/write/read barrier failed before publication was authorized."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason
        self.message = message


def prepare_message(value: Any, max_length: int = 10000) -> str:
    """Validate a message without flattening its paragraphs or its links."""
    return valid_message(value, max_length=max_length)


def normalize_editor_text(value: Any) -> str:
    """Return the only permitted representation change: CRLF/CR -> LF."""
    return exact_text(value)


def same_editor_text(actual: Any, expected: Any) -> bool:
    """Compare complete content, including newlines and URL spelling."""
    return normalize_editor_text(actual) == normalize_editor_text(expected)


class EditorWriter:
    """Small Playwright adapter used by ``Publisher``.

    The adapter is intentionally synchronous, like Playwright's sync API.  A
    successful DOM write is not enough: focus and the complete current value
    are checked before the caller can continue to media and final validation.
    """

    def read(self, editor) -> str:
        return str(editor.evaluate(READ_EDITOR) or "")

    @staticmethod
    def _focus(editor, timeout: int) -> None:
        # Some test/adaptor elements only implement evaluate().  Real
        # Playwright ElementHandle objects implement focus(), so they always
        # go through the explicit focus barrier.
        if not hasattr(editor, "focus"):
            return
        try:
            editor.focus(timeout=max(0, int(timeout)))
        except TypeError:
            editor.focus()
        if not editor.evaluate(IS_FOCUSED):
            editor.evaluate("el => { el.focus(); return document.activeElement === el; }")
        if not editor.evaluate(IS_FOCUSED):
            raise EditorWriteError(
                "editor_focus",
                "O editor foi localizado, mas o Facebook não permitiu focá-lo; nenhum clique foi feito.",
            )

    def write(self, editor, value: Any, timeout: int = 5000) -> str:
        text = normalize_editor_text(value)
        self._focus(editor, timeout)
        is_text = bool(editor.evaluate(IS_TEXT_FIELD))
        # The second capability check is intentionally explicit.  Besides
        # documenting the preferred path, it keeps non-standard adapters on
        # the DOM fallback instead of assuming every element supports fill().
        is_editable = False if is_text else bool(editor.evaluate(IS_CONTENTEDITABLE))
        if is_text or is_editable:
            editor.fill(text, timeout=max(0, int(timeout)))
            # fill() normally focuses already; focus once more after React's
            # input handling in case it replaced the editable node.
            self._focus(editor, timeout)
        else:
            editor.evaluate(WRITE_CONTENTEDITABLE, text)
        actual = self.read(editor)
        if not same_editor_text(actual, text):
            raise EditorWriteError(
                "message_not_confirmed",
                "O Facebook não manteve a mensagem completa no editor, incluindo parágrafos e links.",
            )
        return text

    def confirmed(self, editor, expected: Any) -> bool:
        return same_editor_text(self.read(editor), expected)


# Functional aliases make the content contract convenient for Python tests and
# for callers that do not need to instantiate an adapter.
def write_editor(editor, value: Any, timeout: int = 5000) -> str:
    return EditorWriter().write(editor, value, timeout=timeout)


def confirm_editor(editor, expected: Any) -> bool:
    return EditorWriter().confirmed(editor, expected)


__all__ = [
    "EditorWriteError", "EditorWriter", "WRITE_CONTENTEDITABLE", "READ_EDITOR",
    "IS_TEXT_FIELD", "IS_CONTENTEDITABLE", "prepare_message",
    "normalize_editor_text", "same_editor_text", "write_editor", "confirm_editor",
]
