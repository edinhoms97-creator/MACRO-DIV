"""Text preparation and editor I/O for the Desktop Publisher.

This module deliberately has no UI or extension dependency.  It owns the
content contract: CR/LF representation is normalized, but spaces, paragraph
breaks and URLs are content and are never rewritten.  Playwright elements are
passed in by :mod:`macrodiv.automation`; no browser is created here.
"""
from __future__ import annotations

from typing import Any

from .urls import exact_text, valid_message


# Keep this operation in Python's editor adapter, rather than using the message
# clipboard.  A literal text node plus pre-wrap avoids turning paragraphs into
# unrelated divs and keeps a URL as the same text before Facebook linkifies it.
WRITE_CONTENTEDITABLE = r"""(el, value) => {
  const text = String(value ?? '').replace(/\r\n?/g, '\n');
  el.focus();
  el.style?.setProperty('white-space', 'pre-wrap', 'important');
  el.textContent = text;
  let event;
  try {
    event = new InputEvent('input', {
      bubbles: true, data: text, inputType: 'insertText',
    });
  } catch {
    event = new Event('input', { bubbles: true });
  }
  el.dispatchEvent(event);
  el.blur();
}"""

READ_EDITOR = "el => window.MacroDiv.editorValue(el)"
IS_TEXT_FIELD = "el => el.matches('input,textarea')"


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
    caller still has to re-read the *current* composer after a possible React
    remount; a successful write alone never authorizes the final click.
    """

    def read(self, editor) -> str:
        return str(editor.evaluate(READ_EDITOR) or "")

    def write(self, editor, value: Any, timeout: int = 5000) -> str:
        text = normalize_editor_text(value)
        if editor.evaluate(IS_TEXT_FIELD):
            # Playwright.fill uses the native value setter and emits the input
            # event expected by React.  It does not use the clipboard.
            editor.fill(text, timeout=max(0, int(timeout)))
        else:
            editor.evaluate(WRITE_CONTENTEDITABLE, text)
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
    "EditorWriter", "WRITE_CONTENTEDITABLE", "READ_EDITOR", "IS_TEXT_FIELD",
    "prepare_message", "normalize_editor_text", "same_editor_text",
    "write_editor", "confirm_editor",
]
