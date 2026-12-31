/* DOM helpers injected into the controlled Facebook page by Playwright.
   This file never submits a post. The final activation is performed by Python
   with ElementHandle.click(), after all guards have passed. */
(() => {
  'use strict';
  const norm = value => String(value ?? '').normalize('NFD').replace(/[\u0300-\u036f\u200B-\u200D\uFEFF]/g, '').replace(/\s+/g, ' ').trim().toLowerCase();
  const exactText = value => String(value ?? '').replace(/\r\n?/g, '\n');
  const textOf = element => String(element?.innerText || element?.textContent || '');
  const visible = element => {
    if (!element?.isConnected || !element.getClientRects().length || element.closest('[hidden]')) return false;
    const style = getComputedStyle(element);
    return style.display !== 'none' && !['hidden', 'collapse'].includes(style.visibility) && style.opacity !== '0';
  };
  const disabled = element => !!element && (element.disabled === true || element.getAttribute('aria-disabled') === 'true' || !!element.closest('[aria-disabled="true"]'));
  const enabled = element => visible(element) && !disabled(element);
  // An editor is the element we are looking for, never an ancestor that
  // disqualifies it.  Keep the contenteditable exclusion for interactive
  // controls, but use a separate ancestor selector while scanning editors.
  const editorExcluded = '[role="article"],[role="comment"],[data-testid*="comment" i],nav,[role="navigation"],[data-ad-preview],[data-ad-comet-preview]';
  const excluded = `${editorExcluded},[contenteditable="true"]`;
  const interactive = 'button,a[href],[role="button"],[role="link"],[tabindex="0"]';
  const publishPattern = /^(publicar|postar|post|publish|publicar agora|post now)(?:\s*\d+)?$/;
  const openerPattern = /^(escreva algo|write something|crie(?: uma)? publicacao|criar (?:uma )?(?:publicacao|post)|nova publicacao|novo post|create post|no que voce esta pensando|what's on your mind|adicionar publicacao|add post)(?:\s*\d+)?(?:\s*(?:\.\.\.|…))?$/;
  const discussionPattern = /^(discussao|discussion)(?:\s*\d+)?(?:\s*(?:\.\.\.|…))?$/;
  const fieldPatterns = {
    title: /^(titulo|title|o que voce esta vendendo\??|what are you selling\??)$/,
    price: /^(preco|price)(?:\s*\([^)]*\)|\s*[a-z$]+)?$/,
    description: /^(descricao|description)(?:\s*\((opcional|optional)\))?$/,
    category: /^(categoria|category)$/,
    condition: /^(condicao|estado|estado do item|condition)$/,
    location: /^(localizacao|local|location|cidade|city|cidade ou codigo postal|city or zip code)$/,
  };
  function labels(element) {
    if (!element) return [];
    const labelled = (element.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean).map(id => document.getElementById(id)?.textContent || '').join(' ');
    const nested = element.closest('label');
    const nestedAria = [...element.querySelectorAll('[aria-label]')].filter(node => node.closest(interactive) === element).map(node => node.getAttribute('aria-label'));
    return [element.getAttribute('aria-label'), element.getAttribute('title'), element.getAttribute('placeholder'), labelled, nested?.textContent || '', ...nestedAria, textOf(element)].filter(Boolean).map(norm);
  }
  function resolveInteractive(node, root) {
    const target = node?.closest?.(interactive) || (node?.matches?.(interactive) ? node : null);
    if (!target || target === root || (root && !root.contains(target))) return null;
    if (target.closest('[role="article"],[role="comment"],nav,[role="navigation"],[contenteditable="true"],textarea')) return null;
    return target;
  }
  function hasSaleFields(root) {
    if (!root?.querySelectorAll) return false;
    const controls = [...root.querySelectorAll('input:not([type="file"]):not([type="hidden"]),textarea,select')].filter(visible);
    const has = pattern => controls.some(element => labels(element).some(label => pattern.test(label)));
    return has(fieldPatterns.title) && has(fieldPatterns.price);
  }
  function rootForEditor(editor) {
    const dialog = editor.closest('[role="dialog"]');
    if (dialog) return dialog;
    let node = editor.parentElement;
    let fallback = editor.parentElement || editor;
    for (let depth = 0; node && depth < 16; depth++, node = node.parentElement) {
      if (node.querySelector?.('input[type="file"]') || findPublish(node, false)) return node;
      const hasOpener = [...(node.querySelectorAll?.('button,[role="button"],a[href],[role="link"]') || [])].some(element => {
        if (element.closest('[role="article"],[role="comment"],nav,[contenteditable="true"]')) return false;
        return labels(element).some(label => openerPattern.test(label));
      });
      if (hasOpener) return node;
      if (node.matches?.('form,[role="group"],[data-testid*="composer" i]')) fallback = node;
      if (node.matches?.('main,[role="main"]')) return node;
    }
    return fallback;
  }
  function editorCandidates() {
    const editors = [...document.querySelectorAll('[contenteditable="true"],textarea,input[type="text"]')];
    return editors.filter(editor => {
      // closest() includes the element itself.  Using `excluded` here would
      // therefore discard every contenteditable editor before it could be
      // focused or filled.  Only unrelated ancestor regions are excluded.
      if (!visible(editor) || disabled(editor) || editor.closest(editorExcluded)) return false;
      const root = rootForEditor(editor);
      if (!root || root === document.body || hasSaleFields(root)) return false;
      const described = labels(editor).some(label => /^(escreva algo|write something|crie(?: uma)? publicacao|criar publicacao|nova publicacao|novo post|create post|no que voce esta pensando|what's on your mind|mensagem|descricao|description)(?:\s*\d+)?(?:\s*(?:\.\.\.|…))?$/.test(label));
      const textbox = editor.matches('[contenteditable="true"][role="textbox"]');
      const dialog = editor.closest('[role="dialog"]');
      const composerEditor = editor.matches('[contenteditable="true"],textarea');
      // An already-open or already-filled dialog can have no editor label,
      // publish button, or file input mounted yet. Require composer context in
      // that dialog, rather than accepting any contenteditable in any modal.
      const dialogComposer = !!dialog && composerEditor && (
        textbox || described || labels(dialog).some(label => openerPattern.test(label)) ||
        !!findPublish(dialog, false) || !!findOpener(dialog, false) || !!dialog.querySelector('input[type="file"]')
      );
      const context = dialogComposer || described || textbox || !!findPublish(root, false) || !!findOpener(root, false) || !!root.querySelector('input[type="file"]');
      if (!context) return false;
      const siblings = editors.filter(other => root.contains(other) && visible(other) && !other.closest(editorExcluded));
      return !root.matches('main,[role="main"]') || siblings.length === 1;
    });
  }
  function findComposer() {
    const candidates = editorCandidates().map((editor, index) => {
      const root = rootForEditor(editor);
      let score = index;
      if (root.matches('[role="dialog"]')) score -= 8;
      if (findPublish(root, false)) score -= 5;
      if (editor.matches('[contenteditable="true"][role="textbox"]')) score -= 2;
      return { editor, root, score };
    });
    candidates.sort((left, right) => {
      const leftDialog = !!left.editor.closest('[role="dialog"]');
      const rightDialog = !!right.editor.closest('[role="dialog"]');
      if (leftDialog !== rightDialog) return leftDialog ? -1 : 1;
      return left.score - right.score;
    });
    return candidates[0] || null;
  }
  function composerRoot(editor) {
    // Derive the root from this exact editor handle. Re-running findComposer()
    // here can pair a new dialog with an old editor during a React remount.
    if (!editor?.isConnected) return null;
    const root = rootForEditor(editor);
    return root && root !== document.body ? root : null;
  }
  function findOpener(root = document, requireEnabled = true) {
    const candidates = [];
    for (const node of root.querySelectorAll('button,[role="button"],a[href],[role="link"]')) {
      const target = resolveInteractive(node, root);
      if (!target || (requireEnabled ? !enabled(target) : !visible(target)) || target.closest(excluded)) continue;
      if (hasSaleFields(target.closest('[role="dialog"]') || rootForEditor(target))) continue;
      if (labels(target).some(label => openerPattern.test(label))) candidates.push(target);
    }
    return candidates[0] || null;
  }
  function findDiscussion(destination = '') {
    const root = document.querySelector('[role="main"],main') || document;
    const expected = destination ? globalThis.II?.groupBaseUrl?.(destination) : null;
    return [...root.querySelectorAll('a[href],button,[role="tab"],[role="button"]')].find(element => {
      if (!enabled(element) || element.closest(excluded) || !labels(element).some(label => discussionPattern.test(label))) return false;
      if (element.tagName === 'A' && element.getAttribute('href')) {
        try {
          const href = new URL(element.href, location.href);
          if (expected && globalThis.II?.groupBaseUrl?.(href.href) !== expected) return false;
        } catch { return false; }
      }
      return true;
    }) || null;
  }
  function findPublish(root, requireEnabled = true) {
    if (!root?.querySelectorAll) return null;
    const candidates = [], seen = new Set();
    for (const node of root.querySelectorAll('button,[role="button"],[role="link"],a[href],[tabindex="0"],span,[aria-label]')) {
      const target = resolveInteractive(node, root);
      if (!target || seen.has(target) || (requireEnabled ? !enabled(target) : !visible(target))) continue;
      const dialog = target.closest('[role="dialog"]');
      if (dialog && root.matches('[role="dialog"]') && dialog !== root) continue;
      if (!labels(target).some(label => publishPattern.test(label))) continue;
      seen.add(target);
      candidates.push(target);
    }
    candidates.sort((left, right) => Number(!labels(left).some(label => /^(postar|post|post now)$/.test(label))) - Number(!labels(right).some(label => /^(postar|post|post now)$/.test(label))));
    return candidates[0] || null;
  }
  function findNext(root) {
    for (const node of root.querySelectorAll('button,[role="button"],[role="link"]')) {
      const target = resolveInteractive(node, root);
      if (target && enabled(target) && labels(target).some(label => /^(avancar|proximo|next)$/.test(label))) return target;
    }
    return null;
  }
  function editorValue(editor) {
    if (!editor) return '';
    if (editor.matches('input,textarea')) return editor.value;
    return typeof editor.innerText === 'string' ? editor.innerText : (editor.textContent || '');
  }
  function writeEditor(editor, value) {
    if (!editor) throw Error('O editor não está disponível.');
    const text = exactText(value);
    if (editor.matches('input,textarea')) {
      editor.focus();
      editor.value = text;
      editor.dispatchEvent(new Event('input', { bubbles: true }));
    } else {
      editor.focus();
      editor.style?.setProperty('white-space', 'pre-wrap', 'important');
      editor.textContent = text;
      let event;
      try { event = new InputEvent('input', { bubbles: true, data: text, inputType: 'insertText' }); }
      catch { event = new Event('input', { bubbles: true }); }
      editor.dispatchEvent(event);
    }
    editor.blur();
  }
  function dialogState() {
    const dialogs = [...document.querySelectorAll('[role="dialog"]')].filter(visible);
    const busy = dialogs.some(dialog => dialog.getAttribute('aria-busy') === 'true' || [...dialog.querySelectorAll('[role="progressbar"],[aria-busy="true"],[data-testid*="skeleton" i],[data-testid*="spinner" i],[class*="skeleton" i],[class*="spinner" i]')].some(visible));
    const composer = dialogs.some(dialog => !!dialog.querySelector('[contenteditable="true"],textarea'));
    const reason = busy ? 'dialog_busy' : dialogs.length ? 'dialog_open' : 'dialog_closed';
    return { count: dialogs.length, open: dialogs.length > 0, closed: dialogs.length === 0, busy, composer, reason, urls: dialogs.map(dialog => dialog.getAttribute('aria-label') || '') };
  }
  function saleDialog() {
    const dialogs = [...document.querySelectorAll('[role="dialog"]')].filter(dialog => visible(dialog) && hasSaleFields(dialog));
    return dialogs.length === 1 ? dialogs[0] : null;
  }
  function findSaleRoot() {
    // A sale form can be a dialog or an inline form. Never guess when more
    // than one independent sale form is visible; the safety barrier requires
    // an unambiguous destination and a single active form.
    const candidates = [...document.querySelectorAll('[role="dialog"],form')].filter(root => visible(root) && hasSaleFields(root) && !root.closest(excluded));
    if (candidates.length === 1) return candidates[0];
    if (candidates.length > 1) return null;
    const main = document.querySelector('[role="main"],main');
    if (main && visible(main) && hasSaleFields(main)) return main;
    return null;
  }
  function mediaCounts(root, kind) {
    if (!root) return { attachments: 0, visual: 0 };
    const selector = kind === 'video'
      ? '[aria-label*="Remover vídeo" i],[aria-label*="Remover video" i],[aria-label*="Remove video" i],video'
      : '[aria-label*="Remover foto" i],[aria-label*="Remover imagem" i],[aria-label*="Remove photo" i],[aria-label*="Remove image" i]';
    const controls = [...root.querySelectorAll(selector)].filter(visible);
    const removals = controls.filter(element => !controls.some(other => other !== element && other.contains(element))).length;
    const visual = [...root.querySelectorAll(kind === 'video' ? 'video' : 'img')].filter(element => {
      if (!visible(element) || element.closest('[contenteditable="true"],[role="article"],[role="comment"]')) return false;
      const rect = element.getBoundingClientRect();
      if (rect.width < 48 || rect.height < 48) return false;
      if (kind === 'video') return element.readyState >= 2 || element.videoWidth > 0;
      if (!element.complete || !element.naturalWidth || !element.naturalHeight) return false;
      return !/perfil|profile|avatar|emoji|smiley/.test(norm([element.alt, element.getAttribute('aria-label'), element.src].join(' ')));
    }).length;
    let attachments = removals;
    if (kind === 'video') attachments = Math.max(attachments, visual);
    if (kind === 'image') {
      const counters = [...root.querySelectorAll('span,p,div')].filter(element => visible(element) && !element.closest('[contenteditable="true"],[role="article"],[role="comment"]') && !element.querySelector('input,textarea,[contenteditable="true"]') && textOf(element).length < 120).map(element => textOf(element).match(/^(?:fotos|photos)\s*[·>•]?\s*(\d+)\s*\/\s*\d+/i)).filter(Boolean);
      attachments = Math.max(attachments, visual, 0, ...counters.map(match => Number(match[1])));
    }
    return { attachments, visual };
  }
  function busy(root) {
    const blocking = '[role="progressbar"],[aria-busy="true"],[data-testid*="skeleton" i],[data-testid*="spinner" i],[class*="skeleton" i],[class*="spinner" i]';
    return !!root && (root.getAttribute('aria-busy') === 'true' || [...root.querySelectorAll(blocking)].some(visible));
  }
  function fileInputs(kind, root = null) {
    const pattern = kind === 'video' ? /video|\.(?:mp4|mov|m4v|webm)/i : /image|\.(?:jpe?g|png|webp|heic|avif)/i;
    const rootDialog = root?.closest?.('[role="dialog"]') || null;
    return [...document.querySelectorAll('input[type="file"]')].filter(input => {
      if (input.disabled || /perfil|profile|avatar/i.test(input.getAttribute('aria-label') || '')) return false;
      if (!input.accept || !pattern.test(input.accept)) return false;
      if (root) {
        // Facebook can portal an input beside the composer.  Accept it only
        // when it belongs to the same dialog; never upload into another open
        // modal or into an unrelated page input.
        const inputDialog = input.closest('[role="dialog"]');
        const local = !!root.contains(input) || (!!rootDialog && inputDialog === rootDialog);
        if (!local) return false;
      } else {
        const dialogs = [...document.querySelectorAll('[role="dialog"]')].filter(visible);
        if (dialogs.length && !dialogs.some(dialog => dialog.contains(input))) return false;
      }
      return visible(input) || input.type === 'file';
    }).map(input => ({ input, local: !!root?.contains(input) })).sort((left, right) => Number(right.local) - Number(left.local));
  }
  function addMediaButton(root) {
    for (const node of root?.querySelectorAll('button,[role="button"],[data-testid*="media" i],[data-testid*="photo" i]') || []) {
      const target = resolveInteractive(node, root) || (node.matches?.('button,[role="button"]') ? node : null);
      if (!target || !root.contains(target) || !enabled(target)) continue;
      const label = labels(target).some(label => /^(foto\/video|foto ou video|adicion(?:ar|e) foto(?:s)?(?:\/videos)?|adicion(?:ar|e) video|photo\/video|add photos?|add videos?|arraste.*(?:foto|video|imagem)|drop.*(?:photo|video|image))(?:\s|$|.*)/i.test(label));
      if (label) return target;
    }
    return null;
  }
  function field(root, name) {
    const pattern = fieldPatterns[name];
    if (!pattern) return null;
    return [...root.querySelectorAll('input:not([type="file"]):not([type="hidden"]),textarea,select,button,[role="combobox"],[contenteditable="true"],[role="button"]')].find(element => visible(element) && labels(element).some(label => pattern.test(label))) || null;
  }
  function noticeTexts() {
    return [...document.querySelectorAll('[role="alert"],[role="status"],[aria-live="polite"],[aria-live="assertive"],[data-testid*="toast" i]')].filter(visible).map(textOf).map(value => value.replace(/\s+/g, ' ').trim()).filter(value => value && value.length < 1000);
  }
  function preflight() {
    if (/\/(login|checkpoint|two_step_verification)(?:\/|$)/.test(location.pathname) || document.querySelector('input[type="password"]')) return { blocked: true, reason: 'login_or_verification' };
    const sale = saleDialog();
    if (sale) return { blocked: true, reason: 'sale_dialog' };
    return { blocked: false, reason: null };
  }
  globalThis.MacroDiv = {
    norm, exactText, textOf, visible, enabled, disabled, labels, findComposer, composerRoot, findOpener,
    findDiscussion, findPublish, findNext, editorValue, writeEditor, dialogState, saleDialog, findSaleRoot,
    mediaCounts, busy, fileInputs, addMediaButton, field, noticeTexts, preflight, hasSaleFields,
  };
})();
