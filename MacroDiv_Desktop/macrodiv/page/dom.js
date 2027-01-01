/* DOM helpers injected into the controlled Facebook page by Playwright.
   This file never submits a post. The final activation is performed by Python
   with ElementHandle.click(), after all guards have passed. */
(() => {
  'use strict';
  const runtimeVersion = 'active-dialog-v2';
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
  const editorExcluded = '[role="article"],[role="comment"],[data-testid*="comment" i],[aria-label^="Comentário de" i],[aria-label^="Comment by" i],nav,[role="navigation"],[data-ad-preview],[data-ad-comet-preview]';
  const excluded = `${editorExcluded},[contenteditable="true"]`;
  const interactive = 'button,a[href],[role="button"],[role="link"],[tabindex="0"]';
  const publishPattern = /^(publicar|postar|post|publish|publicar agora|post now)(?:\s*\d+)?$/;
  const sanitizeLabel = value => String(value ?? '').replace(/[\u200B-\u200D\uFEFF]/g, '').replace(/\s+/g, ' ').trim().toLowerCase();
  // Group surfaces vary: a feed composer, a classificado surface ("Vender
  // algo"), a "Criar post" button, a "Publicar no grupo" CTA or the tab.  The
  // patterns accept the known variations instead of failing on an unknown one,
  // while still excluding sale/dialog controls (never a final "Publicar").
  const openerPattern = /^(escreva algo|write something|crie(?: uma)? publicacao|criar (?:uma )?(?:publicacao|post)|nova publicacao|novo post|create post|no que voce esta pensando|what's on your mind|adicionar publicacao|add post|fazer (?:uma )?publicacao|fazer publicacao|publicar no grupo|publicar algo|vender algo|sell something|create a post|add a post|publicacao|postar no grupo)(?:\s*\d+)?(?:\s*(?:\.\.\.|…))?$/;
  const discussionPattern = /^(discussao|discussion|discussao geral|general discussion|debate|conversa|conversas|publicacoes|publicacoes do grupo|posts)(?:\s*\d+)?(?:\s*(?:\.\.\.|…))?$/;
  const openerContains = /^(criar (?:uma )?(?:publicacao|post)|nova publicacao|novo post|create (?:a )?post|adicionar publicacao|add post|escreva algo|write something|no que voce esta pensando|what's on your mind|publicar no grupo|postar no grupo|vender algo|sell something|fazer publicacao|fazer uma publicacao)(?:\s*\d+)?(?:\s*(?:\.\.\.|…))?$/;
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
    if (target.closest(`${editorExcluded},[contenteditable="true"],textarea`)) return null;
    return target;
  }
  function hasSaleFields(root) {
    if (!root?.querySelectorAll) return false;
    const controls = [...root.querySelectorAll('input:not([type="file"]):not([type="hidden"]),textarea,select')].filter(visible);
    const has = pattern => controls.some(element => labels(element).some(label => pattern.test(label)));
    return has(fieldPatterns.title) && has(fieldPatterns.price);
  }
  function dialogForElement(element) {
    if (!element) return null;
    if (element.matches?.('[role="dialog"]')) return element;
    return element.closest?.('[role="dialog"]') || null;
  }
  function editorDescribed(editor) {
    return labels(editor).some(label => /^(escreva algo|write something|crie(?: uma)? publicacao|criar publicacao|nova publicacao|novo post|create post|no que voce esta pensando|what's on your mind|mensagem|descricao|description)(?:\s*\d+)?(?:\s*(?:\.\.\.|…))?$/.test(label));
  }
  function dialogEditors(dialog) {
    if (!dialog?.querySelectorAll) return [];
    const editors = [...dialog.querySelectorAll('[contenteditable="true"],textarea')];
    editors.push(...dialog.querySelectorAll('input[type="text"]'));
    return [...new Set(editors)].filter(editor =>
      visible(editor) && !disabled(editor) && !editor.closest(editorExcluded) &&
      (editor.matches('[contenteditable="true"],textarea') || editorDescribed(editor))
    );
  }
  function editorInDialog(editor, dialog) {
    return !!dialog && dialogEditors(dialog).includes(editor);
  }
  function dialogLabels(dialog) {
    const nodes = [dialog];
    if (dialog?.querySelectorAll) {
      nodes.push(...dialog.querySelectorAll('[aria-label],[role="heading"],h1,h2,h3'));
    }
    const result = [];
    for (const node of new Set(nodes)) {
      if (node === dialog) {
        const labelled = (dialog.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean)
          .map(id => document.getElementById(id)?.textContent || '').join(' ');
        const rootLabels = [dialog.getAttribute('aria-label'), dialog.getAttribute('title'), dialog.getAttribute('placeholder'), labelled]
          .filter(Boolean).map(norm);
        result.push(...rootLabels);
      } else {
        result.push(...labels(node));
      }
    }
    return result;
  }
  function dialogHasCreatePost(dialog) {
    const pattern = /^(criar post|create post|nova publicacao|novo post|criar publicacao|criar uma publicacao)(?:\s*\d+)?(?:\s*(?:\.\.\.|…))?$/;
    if (dialogLabels(dialog).some(label => pattern.test(label))) return true;
    // Some Facebook versions render the title as a plain div/span. Restrict
    // the fallback to short, non-interactive text nodes so message content
    // cannot be mistaken for the dialog title.
    const nodes = dialog.querySelectorAll?.('div,span,p,h1,h2,h3,[role="heading"]') || [];
    return [...nodes].some(node => {
      if (!visible(node) || textOf(node).length > 100) return false;
      if (node.querySelector('input,textarea,[contenteditable="true"],button,[role="button"],a[href]')) return false;
      return labels(node).some(label => pattern.test(label));
    });
  }
  function dialogHasOpener(dialog) {
    if (!dialog?.querySelectorAll) return false;
    return [...dialog.querySelectorAll('button,[role="button"],a[href],[role="link"]')].some(node => {
      const target = resolveInteractive(node, dialog);
      return !!target && visible(target) && !target.closest(excluded) && labels(target).some(label => openerPattern.test(label));
    });
  }
  function composerDialogCandidate(dialog, allowBareTextbox = false) {
    if (!visible(dialog) || hasSaleFields(dialog)) return null;
    const editors = dialogEditors(dialog);
    if (!editors.length) return null;
    const publish = findPublish(dialog, false);
    const publishEnabled = !!publish && enabled(publish);
    const titled = dialogHasCreatePost(dialog);
    const described = editors.some(editorDescribed);
    const opener = dialogHasOpener(dialog);
    const bareTextbox = editors.some(editor => editor.matches('[contenteditable="true"],textarea'));
    const editorFilled = editors.some(editor => String(editorValue(editor) || editor.textContent || '').trim().length > 0);
    // A second, empty dialog must not capture the composer scope. In a
    // multi-dialog page require a composer signal (title, opener, description
    // or Postar); a bare textbox is accepted only for a single-dialog DOM.
    if (!publish && !titled && !described && !opener && !(allowBareTextbox && bareTextbox)) return null;
    return { dialog, editors, publish, publishEnabled, titled, described, opener, bareTextbox, editorFilled };
  }
  function composerDialogCandidates(dialogs = null) {
    const visibleDialogs = dialogs || [...document.querySelectorAll('[role="dialog"]')].filter(visible);
    const candidates = visibleDialogs.map(dialog => composerDialogCandidate(dialog)).filter(Boolean);
    if (!candidates.length && visibleDialogs.length === 1) {
      const candidate = composerDialogCandidate(visibleDialogs[0], true);
      if (candidate) candidates.push(candidate);
    }
    return candidates;
  }
  function activeComposerDialog() {
    // A common post is authorized only by the explicitly titled Criar post
    // dialog. Other dialogs remain visible in diagnostics, but cannot supply
    // an editor, attachment field, identity or final button.
    const candidates = composerDialogCandidates().filter(candidate => candidate.titled);
    if (!candidates.length) return null;
    const active = document.activeElement;
    // A filled editor with an enabled Postar button is the strongest signal
    // when Facebook leaves an empty dialog/overlay beside the real composer.
    // Two equally ready composers remain ambiguous and are not guessed.
    const ready = candidates.filter(candidate => candidate.editorFilled && candidate.publishEnabled);
    if (ready.length === 1) return ready[0].dialog;
    if (ready.length > 1) return null;
    // An empty overlay must not win just because it has a title, an opener or
    // focus. Prefer a uniquely filled composer even while Postar is mounting.
    const filled = candidates.filter(candidate => candidate.editorFilled);
    if (filled.length === 1) return filled[0].dialog;
    if (filled.length > 1) return null;
    // Never let focus in an empty overlay capture the composer scope. A
    // candidate needs a real composer signal before focus is considered.
    const strong = candidates.filter(candidate => candidate.publishEnabled || candidate.titled || candidate.opener || candidate.described);
    const focused = strong.filter(candidate => candidate.editors.some(editor =>
      active && (editor === active || editor.contains(active))
    ));
    if (focused.length === 1) return focused[0].dialog;
    if (focused.length > 1) return null;
    const publishCandidates = candidates.filter(candidate => candidate.publishEnabled);
    const titledCandidates = candidates.filter(candidate => candidate.titled);
    if (titledCandidates.length === 1 && publishCandidates.length === 0) return titledCandidates[0].dialog;
    if (publishCandidates.length === 1 && titledCandidates.length === 0) return publishCandidates[0].dialog;
    if (titledCandidates.length === 1 && publishCandidates.length === 1 && titledCandidates[0] === publishCandidates[0]) return titledCandidates[0].dialog;
    return candidates.length === 1 ? candidates[0].dialog : null;
  }
  function isActiveComposerRoot(root) {
    const dialog = dialogForElement(root);
    return !!dialog && root === dialog && visible(dialog) && activeComposerDialog() === dialog;
  }
  function isActiveComposerEditor(editor) {
    const dialog = dialogForElement(editor);
    if (!dialog || !visible(dialog) || activeComposerDialog() !== dialog) return false;
    // Do not accept a stale handle merely because it is still in the dialog:
    // it must be the editor selected by the same active-composer snapshot.
    const composer = findComposer();
    return !!composer && composer.root === dialog && composer.editor === editor;
  }
  function isActiveComposerControl(element) {
    const dialog = dialogForElement(element);
    return !!dialog && visible(dialog) && activeComposerDialog() === dialog && dialog.contains(element) &&
      !element.closest(`${editorExcluded},[contenteditable="true"],textarea`);
  }
  function findComposer() {
    const activeDialog = activeComposerDialog();
    if (!activeDialog) return null;
    const editors = dialogEditors(activeDialog);
    const active = document.activeElement;
    const focused = editors.find(editor => active && (editor === active || editor.contains(active)));
    const editor = focused || editors.find(editorDescribed) ||
      editors.find(element => element.matches('[contenteditable="true"][role="textbox"]')) || editors[0];
    // There is deliberately no feed, comment, inline-contenteditable or
    // outside-dialog fallback. If the active dialog is not readable, fail closed.
    return editor && editorInDialog(editor, activeDialog) ? { editor, root: activeDialog } : null;
  }
  function composerRoot(editor) {
    // Bind the root to this exact editor and to the dialog that is active now.
    // A stale handle from a feed or a previous dialog is never promoted.
    if (!editor?.isConnected || !isActiveComposerEditor(editor)) return null;
    return dialogForElement(editor);
  }
  function findOpener(root = document, requireEnabled = true) {
    // Never click a feed opener behind an open dialog: that could create a
    // second composer while the first one is still mounting.
    if (root === document && [...document.querySelectorAll('[role="dialog"]')].some(visible)) return null;
    const candidates = [];
    const matches = (target, test) => labels(target).concat([sanitizeLabel(textOf(target))]).some(label => label && test.test(label));
    for (const node of root.querySelectorAll('button,[role="button"],a[href],[role="link"]')) {
      const target = resolveInteractive(node, root);
      if (!target || (requireEnabled ? !enabled(target) : !visible(target)) || target.closest(excluded)) continue;
      const formRoot = target.closest('[role="dialog"],form,[role="group"],main,[role="main"]');
      if (hasSaleFields(formRoot)) continue;
      if (matches(target, openerPattern)) candidates.push(target);
    }
    if (!candidates.length) {
      // Structural variation: a clickable container (div/span with role=button
      // or a click handler) whose text holds a known opener phrase.  Still a
      // single, enabled and visible control, never a final "Publicar".
      for (const node of root.querySelectorAll('[role="button"],[tabindex="0"],span')) {
        const target = resolveInteractive(node, root);
        if (!target || (requireEnabled ? !enabled(target) : !visible(target)) || target.closest(excluded)) continue;
        const formRoot = target.closest('[role="dialog"],form,[role="group"],main,[role="main"]');
        if (hasSaleFields(formRoot)) continue;
        if (matches(target, openerContains)) {
          candidates.push(target);
          if (candidates.length >= 3) break;
        }
      }
    }
    return candidates[0] || null;
  }
  // Sale groups open on their buy/sell tab (Item para venda / classificado).
  // These markers identify that surface before the composer is touched.
  const saleSurfacePattern = /^(item para venda|itens para venda|vender algo|vender item|vender um item|sell something|sell an item|criar novo classificado|novo classificado|create listing|create a listing|classificado|classificados)(?:\s*\d+)?(?:\s*(?:\.\.\.|…))?$/;
  function findDiscussionTab(destination = '') {
    return findDiscussion(destination);
  }
  function saleSurfaceVisible() {
    const root = document.querySelector('[role="main"],main') || document;
    const controls = [...root.querySelectorAll('button,[role="button"],[role="tab"],a[href],[role="radio"],[role="checkbox"],label')].filter(enabled);
    if (controls.some(element => !element.closest(excluded) && labels(element).concat([sanitizeLabel(textOf(element))]).some(label => label && saleSurfacePattern.test(label)))) return true;
    if (hasSaleFields(root)) return true;
    return /\/(buy_sell|buy_sell_discussion)(?:\/|$)/.test(location.pathname);
  }
  function findDiscussion(destination = '') {
    const root = document.querySelector('[role="main"],main') || document;
    const expected = destination ? globalThis.II?.groupBaseUrl?.(destination) : null;
    return [...root.querySelectorAll('a[href],button,[role="tab"],[role="button"]')].find(element => {
      if (!enabled(element) || element.closest(excluded)) return false;
      const names = labels(element).concat([sanitizeLabel(textOf(element))]);
      if (!names.some(label => label && (discussionPattern.test(label) || openerPattern.test(label)))) return false;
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
    const candidates = composerDialogCandidates(dialogs);
    const activeDialog = activeComposerDialog();
    const busyRoot = activeDialog || (dialogs.length === 1 ? dialogs[0] : null);
    const busy = !!busyRoot && (busyRoot.getAttribute('aria-busy') === 'true' || [...busyRoot.querySelectorAll('[role="progressbar"],[aria-busy="true"],[data-testid*="skeleton" i],[data-testid*="spinner" i],[class*="skeleton" i],[class*="spinner" i]')].some(visible));
    const composer = !!activeDialog;
    const reason = busy ? 'dialog_busy' : dialogs.length ? 'dialog_open' : 'dialog_closed';
    return {
      count: dialogs.length, open: dialogs.length > 0, closed: dialogs.length === 0,
      busy, composer, reason, urls: dialogs.map(dialog => dialog.getAttribute('aria-label') || ''),
      // Keep the total visible count for diagnostics, but expose the scoped
      // composer separately so an inert second dialog cannot authorize/block
      // the wrong click.
      composerCount: candidates.length,
      blockingComposerCount: (() => {
        const filled = candidates.filter(candidate => candidate.editorFilled);
        // Empty titled overlays are diagnostics, not a second publication
        // target. Once any editor has content, all filled composers count so
        // two different drafts can never be guessed between.
        const blocking = filled.length ? filled : candidates.filter(candidate =>
          candidate.publishEnabled && (candidate.titled || candidate.described || candidate.opener)
        );
        return blocking.length;
      })(),
      activeComposer: composer,
      activeDialog: activeDialog ? dialogLabels(activeDialog)[0] || activeDialog.getAttribute('aria-label') || '' : null,
    };
  }
  function modalDiagnostics() {
    const dialogs = [...document.querySelectorAll('[role="dialog"]')].filter(visible);
    let composer = null, activeDialog = null;
    try {
      composer = findComposer();
      const selectedDialog = activeComposerDialog();
      const rootDialog = composer?.root?.closest?.('[role="dialog"]') ||
        (composer?.root && composer.root === selectedDialog ? composer.root : null);
      activeDialog = composer ? rootDialog : selectedDialog;
    } catch {
      // Diagnostics must never replace the real publication error.
    }
    const button = activeDialog ? findPublish(activeDialog, false) : null;
    const cleanLabel = value => String(value ?? '').replace(/\s+/g, ' ').trim().slice(0, 180);
    const labels = dialogs.flatMap(dialog => dialogLabels(dialog)).map(cleanLabel).filter(Boolean);
    return {
      modal_count: dialogs.length,
      dialog_labels: labels.slice(0, 40),
      composer_found: !!composer,
      post_btn_enabled: !!button && enabled(button),
      editor_filled: !!composer && String(editorValue(composer.editor) || composer.editor.textContent || '').trim().length > 0,
      active_composer: !!activeDialog,
      create_post_dialog: !!activeDialog && dialogHasCreatePost(activeDialog),
      dialog_open: dialogs.length > 0,
    };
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
  function fileInputs(kind, root = null, requireDialog = false) {
    const pattern = kind === 'video' ? /video|\.(?:mp4|mov|m4v|webm)/i : /image|\.(?:jpe?g|png|webp|heic|avif)/i;
    const rootDialog = dialogForElement(root);
    if (requireDialog && (!rootDialog || root !== rootDialog || activeComposerDialog() !== rootDialog)) return [];
    return [...document.querySelectorAll('input[type="file"]')].filter(input => {
      if (input.disabled || input.closest(editorExcluded) || /perfil|profile|avatar/i.test(input.getAttribute('aria-label') || '')) return false;
      if (!input.accept || !pattern.test(input.accept)) return false;
      if (root) {
        // Facebook can portal an input beside the composer. Accept it only
        // when it belongs to the same dialog; the common post path requires
        // that dialog to be the active Criar post dialog.
        const inputDialog = dialogForElement(input);
        const local = !!root.contains(input) || (!!rootDialog && inputDialog === rootDialog);
        if (!local || (requireDialog && inputDialog !== rootDialog)) return false;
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
    runtimeVersion,
    norm, exactText, textOf, visible, enabled, disabled, labels, findComposer, composerRoot, findOpener,
    activeComposerDialog, isActiveComposerRoot, isActiveComposerEditor, isActiveComposerControl, findDiscussion, findDiscussionTab, saleSurfaceVisible, findPublish, findNext, editorValue, writeEditor, dialogState, modalDiagnostics, saleDialog, findSaleRoot,
    mediaCounts, busy, fileInputs, addMediaButton, field, noticeTexts, preflight, hasSaleFields,
  };
})();
