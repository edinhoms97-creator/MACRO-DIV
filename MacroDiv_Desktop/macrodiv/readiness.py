"""Browser loading barriers shared by publishing and group inspection."""
from __future__ import annotations

from typing import Any


class PageLoadTimeout(RuntimeError):
    """The destination did not reach a usable, stable DOM in time."""


PAGE_READY_MODES = {"composer", "sale", "group", "collection"}
PAGE_READY_SCRIPT = r"""
(options) => {
  const mode = options?.mode || 'group';
  const visible = element => {
    if (!element?.isConnected || !element.getClientRects().length || element.closest('[hidden],[aria-hidden="true"]')) return false;
    const style = getComputedStyle(element);
    return style.display !== 'none' && !['hidden', 'collapse'].includes(style.visibility) && style.opacity !== '0';
  };
  const norm = value => String(value || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/\s+/g, ' ').trim().toLowerCase();
  const main = document.querySelector('[role="main"],main');
  const dialogs = [...document.querySelectorAll('[role="dialog"]')].filter(visible);
  if ((!main && !dialogs.length) || !['interactive', 'complete'].includes(document.readyState)) return false;
  const blockingSelector = '[role="progressbar"],[aria-busy="true"],[data-testid*="skeleton" i],[data-testid*="spinner" i],[class*="skeleton" i],[class*="spinner" i]';
  const busy = [main, ...dialogs].filter(Boolean).some(root =>
    root.getAttribute('aria-busy') === 'true' || [...root.querySelectorAll(blockingSelector)].some(visible)
  );
  if (busy) return false;
  const controls = [...document.querySelectorAll('button,a[href],[role="button"],[role="link"],[role="tab"]')].filter(visible);
  const labels = element => [element.getAttribute('aria-label'), element.getAttribute('title'), element.innerText, element.textContent].filter(Boolean).map(norm);
  const hasControl = pattern => controls.some(element => labels(element).some(label => pattern.test(label)));
  // Same tolerances as dom.js: group surfaces vary (feed composer, "Criar
  // post", "Publicar no grupo", "Vender algo", discussion tab), so a group
  // still loading is not skipped on a label variation.
  const opener = hasControl(/^(escreva algo|write something|crie(?: uma)? publicacao|criar (?:uma )?(?:publicacao|post)|nova publicacao|novo post|create post|no que voce esta pensando|what's on your mind|adicionar publicacao|add post|fazer (?:uma )?publicacao|fazer publicacao|publicar no grupo|publicar algo|vender algo|sell something|create a post|add a post|postar no grupo)(?:\s*\d+)?(?:\s*(?:\.\.\.|…))?$/);
  const discussion = hasControl(/^(discussao|discussion|discussao geral|general discussion)(?:\s*\d+)?(?:\s*(?:\.\.\.|…))?$/);
  const openerLoose = /^(criar (?:uma )?(?:publicacao|post)|nova publicacao|novo post|create (?:a )?post|adicionar publicacao|add post|escreva algo|write something|no que voce esta pensando|what's on your mind|publicar no grupo|postar no grupo|vender algo|sell something|fazer publicacao|fazer uma publicacao)(?:\s*\d+)?(?:\s*(?:\.\.\.|…))?$/;
  const looseOpener = controls.some(element => [element.innerText, element.textContent]
    .map(value => norm(value)).some(text => !!text && openerLoose.test(text)));
  const composerSurface = opener || looseOpener;
  const sale = hasControl(/^(vender algo|vender item|vender um item|sell something|sell an item|criar anuncio|create listing)$/);
  const editorExcluded = '[role="article"],[role="comment"],[data-testid*="comment" i],[aria-label^="Comentário de" i],[aria-label^="Comment by" i],nav,[role="navigation"]';
  const createPostTitle = /^(?:criar post|create post|nova publicacao|novo post|criar publicacao|criar uma publicacao)(?:\s*\d+)?(?:\s*(?:\.\.\.|…))?$/;
  const createPostDialog = dialog => {
    const nodes = [dialog, ...[...(dialog.querySelectorAll?.('div,span,p,h1,h2,h3,[role="heading"],[aria-label]') || [])]];
    return nodes.some(node => {
      if (!visible(node)) return false;
      if (node !== dialog && (node.matches?.('[contenteditable="true"],textarea,input') || node.querySelector?.('input,textarea,[contenteditable="true"],button,[role="button"],a[href]'))) return false;
      if ([node.getAttribute?.('aria-label'), node.getAttribute?.('title')].some(value => createPostTitle.test(norm(value)))) return true;
      if (String(node.textContent || '').length > 150) return false;
      return [node.innerText, node.textContent].some(value => createPostTitle.test(norm(value)));
    });
  };
  const editor = [...document.querySelectorAll('[contenteditable="true"],textarea')].filter(visible).some(element => {
    if (element.closest(editorExcluded)) return false;
    // A feed/comment editor is never a composer-ready signal. The opener above
    // may still open the dialog; only its active Criar post dialog can supply
    // the editor used by the publisher.
    const dialog = element.closest('[role="dialog"]');
    return !!dialog && createPostDialog(dialog);
  });
  const composer = editor || composerSurface;
  const saleEditor = dialogs.some(dialog => dialog.querySelector('input[type="file"],textarea,input[type="text"]'));
  const header = main?.querySelector('h1,[role="heading"][aria-level="1"]');
  const groupMetadata = !!main?.querySelector('[role="listitem"],a[href*="/groups/"]') || /grupo (privado|publico|fechado|aberto)|private group|public group|[\d.,]+\s*(membros|members)/.test(norm(main?.innerText || ''));
  const groupSignal = !!header || groupMetadata;
  let ready = false;
  if (mode === 'composer') ready = composer || discussion;
  else if (mode === 'sale') ready = sale || saleEditor || !!main?.querySelector('input[type="file"],textarea,input[type="text"]');
  else if (mode === 'collection') ready = !!main && (!!main.querySelector('input,[role="listitem"],a[href*="/groups/"]') || !!header);
  else ready = !!main && groupSignal && (composer || sale || discussion || groupMetadata);
  if (!ready) return false;
  // Require the same relevant snapshot for half a second while React mounts.
  const signature = JSON.stringify([
    location.href, document.readyState, header?.textContent || '', dialogs.length,
    controls.map(element => labels(element)[0] || '').sort(), main?.querySelectorAll('[role="listitem"]').length || 0,
  ]);
  const previous = globalThis.__macroDivPageReadiness;
  if (previous?.mode === mode && previous.signature === signature) {
    if (Date.now() - previous.since >= 500) return true;
  } else {
    globalThis.__macroDivPageReadiness = { mode, signature, since: Date.now() };
  }
  return false;
}
"""


def is_page_timeout(error: BaseException) -> bool:
    """Recognize Playwright timeouts without importing Playwright."""
    if any("Timeout" in cls.__name__ for cls in type(error).__mro__):
        return True
    message = str(error).lower()
    return "timeout" in message and ("exceeded" in message or "timed out" in message or "ms" in message)


def _reload_budget(reload_budget: list[int] | None) -> list[int]:
    return reload_budget if reload_budget is not None else [0]


def goto_with_reload(page: Any, url: str, reload_budget: list[int] | None = None, allow_reload: bool = True):
    """Navigate once, reloading only a timed-out initial navigation."""
    budget = _reload_budget(reload_budget)
    try:
        return page.goto(url, wait_until="domcontentloaded", timeout=60000)
    except Exception as exc:
        if not is_page_timeout(exc) or not allow_reload or budget[0] >= 1:
            raise
        budget[0] += 1
        try:
            return page.reload(wait_until="domcontentloaded", timeout=60000)
        except Exception as reload_error:
            raise PageLoadTimeout(f"O reload da navegação inicial falhou; nenhum envio foi autorizado. {reload_error}") from reload_error


def wait_for_page_ready(
    page: Any, mode: str = "group", timeout_ms: int = 45000,
    reload_attempts: int = 1, *, reload_budget: list[int] | None = None,
    allow_reload: bool = True, network_idle: bool = False,
) -> Any:
    """Wait for stable DOM (and optionally network), with bounded reloads."""
    if mode not in PAGE_READY_MODES:
        raise ValueError(f"Modo de carregamento inválido: {mode}")
    budget = _reload_budget(reload_budget)
    # The budget is shared with navigation. A navigation reload counts toward
    # this same configured total; zero disables further reloads.
    allowed_reloads = max(0, int(reload_attempts))
    composer_retry = False
    while True:
        wait_timeout_ms = max(1000, int(timeout_ms))
        if mode == "composer":
            # The composer preparation has one bounded recovery cycle:
            # 12 seconds before the reload and 8 seconds after it.
            wait_timeout_ms = 8000 if composer_retry else 12000
        try:
            page.wait_for_function(
                PAGE_READY_SCRIPT, arg={"mode": mode}, timeout=wait_timeout_ms,
                polling=100,
            )
            # networkidle can time out after the composer DOM is already
            # ready.  The composer barrier is DOM-based; other modes keep
            # their existing network-idle behavior.
            if network_idle and mode != "composer":
                wait_for_load = getattr(page, "wait_for_load_state", None)
                if wait_for_load is not None:
                    wait_for_load("networkidle", timeout=min(10000, max(1000, int(timeout_ms))))
            return page
        except Exception as exc:
            if not is_page_timeout(exc):
                raise
            can_reload = allow_reload and budget[0] < allowed_reloads
            if not can_reload:
                raise PageLoadTimeout(
                    f"A página não ficou pronto para {mode}; nenhum envio foi autorizado. {exc}"
                ) from exc
            budget[0] += 1
            try:
                page.reload(wait_until="domcontentloaded", timeout=60000)
            except Exception as reload_error:
                raise PageLoadTimeout(
                    f"O reload da página para {mode} falhou; nenhum envio foi autorizado. {reload_error}"
                ) from reload_error
            if mode == "composer":
                composer_retry = True
