/* Composer, draft, media and queue screen. Publishing rules stay in Python. */
(() => {
  'use strict';
  const UI = window.MacroDivUI;
  const { state, timers, $, invoke, unwrap, escapeHtml, canonicalGroupUrl, toast, status, statusLabel } = UI;
  const refresh = (...args) => UI.refresh(...args);
  const saveSettings = (...args) => UI.screens.settings.saveSettings(...args);
  const exportReport = (...args) => UI.screens.logs.exportReport(...args);
  const on = (id, event, fn) => { const element = $(id); if (element) element.addEventListener(event, fn); };
  const activeIndex = () => Math.max(0, Math.min(5, Number(state.activeMessage || 0)));
  let previewRequest = 0;
  let previewTimer = null;
  let previewSignature = '';

  function ensureExtra(index) {
    while (state.extraVariations.length < index) state.extraVariations.push({ id: `variation-${Date.now()}-${Math.random().toString(16).slice(2)}`, text: '', photos: [], video: null });
    return state.extraVariations[index - 1];
  }
  function syncActiveMessage() {
    const index = activeIndex(), text = $('pub-message-text').value;
    if (index === 0) state.firstMessageText = text;
    else if (state.extraVariations[index - 1] || text) ensureExtra(index).text = text;
  }
  function currentMedia() {
    const index = activeIndex();
    return index === 0 ? state.draftMedia : (state.extraVariations[index - 1] || { photos: [], video: null });
  }
  function setCurrentMedia(media) {
    const index = activeIndex();
    if (index === 0) state.draftMedia = media;
    else { const item = ensureExtra(index); item.photos = media.photos || []; item.video = media.video || null; }
  }
  function syncIntervalLabels() {
    const min = $('range-min-interval'), max = $('range-max-interval');
    if (min) $('val-min-interval').textContent = `${min.value}s`;
    if (max) $('val-max-interval').textContent = `${max.value}s`;
    if ($('pref-min-val')) $('pref-min-val').textContent = `${min?.value || 45}s`;
    if ($('pref-max-val')) $('pref-max-val').textContent = `${max?.value || 105}s`;
  }
  function syncMessageTabs() {
    document.querySelectorAll('#msg-tabs [data-msg-index]').forEach(button => {
      const index = Number(button.dataset.msgIndex), active = index === activeIndex();
      button.classList.toggle('is-active', active);
      button.setAttribute('aria-selected', active ? 'true' : 'false');
      const item = index === 0
        ? { text: state.firstMessageText || '', photos: state.draftMedia.photos || [], video: state.draftMedia.video }
        : state.extraVariations[index - 1];
      const filled = !!(item && (String(item.text || '').trim() || (item.photos || []).length || item.video));
      let star = button.querySelector('.tab-star');
      if (filled && !star) { star = document.createElement('span'); star.className = 'tab-star'; star.textContent = '★'; button.append(star); }
      if (!filled && star) star.remove();
    });
  }
  function showMessage(index, synchronize = true) {
    index = Math.max(0, Math.min(5, Number(index || 0)));
    if (synchronize) syncActiveMessage();
    state.activeMessage = index;
    const item = index === 0 ? { text: state.firstMessageText || '' } : state.extraVariations[index - 1];
    $('pub-message-text').value = item?.text || '';
    renderMediaPreview(); updatePreview(); syncIntervalLabels();
  }

  function populateDraft() {
    const draft = state.draft || {};
    const variations = Array.isArray(draft.variations) ? draft.variations : [];
    const firstIndex = variations.findIndex(item => item.id === 'draft');
    const selectedFirst = firstIndex >= 0 ? firstIndex : 0;
    const first = variations[selectedFirst] || null;
    state.firstMessageText = first?.text ?? draft.message ?? '';
    state.draftMedia = { photos: first?.photos || [], video: first?.video || null };
    state.extraVariations = variations.filter((_, index) => index !== selectedFirst).slice(0, 5).map(item => ({ id: item.id, text: item.text || '', photos: item.photos || [], video: item.video || null }));
    state.activeMessage = 0;
    state.selected = new Set((draft.selected_group_urls || []).map(canonicalGroupUrl).filter(Boolean));
    $('pub-message-text').value = state.firstMessageText;
    // Publicações sempre edita o rascunho comum de grupos. O modo de venda
    // fica no Marketplace e nunca força uma mudança de aba.
    state.legacySaleDraft = false;
    $('pub-post-mode').value = 'common';
    $('toggle-include-attachments').checked = state.settings ? state.settings.include_media !== false : true;
    $('pref-include-media').checked = $('toggle-include-attachments').checked;
    $('pref-run-background').checked = state.settings?.background === true;
    $('range-min-interval').value = state.settings?.delay_min ?? 45;
    $('range-max-interval').value = state.settings?.delay_max ?? 105;
    $('conn-cdp-url').value = state.settings?.cdp_url || 'http://127.0.0.1:9222';
    $('conn-cdp-port').value = state.settings?.cdp_port ?? 9222;
    $('conn-profile-dir').value = state.settings?.profile_dir || '';
    $('conn-chrome-exe').value = state.settings?.chrome_path || '';
    $('textarea-manual-links').value = '';
    const listing = draft.listing || {};
    $('saleTitle').value = listing.title || '';
    $('salePrice').value = listing.price || '';
    $('saleCategory').value = listing.category || '';
    $('saleCondition').value = listing.condition || 'good';
    $('saleLocation').value = listing.location || '';
    const meetingPreferences = listing.preferences || {};
    ['public', 'pickup', 'delivery'].forEach((key, index) => {
      $(['salePublic', 'salePickup', 'saleDelivery'][index]).checked = meetingPreferences[key] === true;
    });
    toggleConnectionFields(); toggleMode(); updateCdpCommand(); showMessage(0, false); syncMessageTabs();
  }

  function toggleConnectionFields() {
    const mode = $('conn-mode').value, launch = mode !== 'attach';
    $('cdpUrlField').classList.toggle('hidden', launch);
    $('cdpPortField').classList.toggle('hidden', !launch);
    $('profileField').classList.toggle('hidden', !launch);
    $('chromePathField').classList.toggle('hidden', !launch);
    $('connectionHelp').textContent = mode === 'attach'
      ? 'Use o Chrome já aberto com depuração remota. Nenhum servidor HTTP será criado pelo Desktop.'
      : mode === 'cookies'
        ? 'Salve os cookies na tela Cookies. O Desktop inicia um perfil local controlado e aplica a sessão salva.'
        : 'O Desktop inicia o Chrome com o perfil e o executável informados.';
    updateCdpCommand();
  }
  function toggleMode() {
    const mode = $('pub-post-mode').value, legacySale = mode === 'sale' || mode === 'marketplace';
    $('listingCard').classList.toggle('hidden', mode === 'common' || legacySale);
    $('modeHint').textContent = legacySale
      ? 'Este é um rascunho de venda legado. Revise ou edite os itens na aba Marketplace; não use esta tela como publicação comum.'
      : 'Postagens comuns usam somente grupos e discussão. Para lotes e validação de grupos de vendas, use a aba Marketplace.';
    updateSelectedSummary();
  }
  function updateCdpCommand() {
    const block = $('cdp-command-block'); if (!block) return;
    const executable = $('conn-chrome-exe').value.trim();
    const profile = $('conn-profile-dir').value.trim();
    const port = $('conn-cdp-port').value || '9222';
    block.textContent = executable && profile
      ? `${executable} --remote-debugging-port=${port}\n--user-data-dir="${profile}"`
      : 'Informe o executável e a pasta do perfil para gerar o comando.';
  }

  function scheduleSave() {
    state.dirty = true;
    clearTimeout(timers.save);
    timers.save = setTimeout(persistDraft, 450);
  }
  function cancelScheduledSave() {
    clearTimeout(timers.save);
    timers.save = null;
    state.dirty = false;
  }
  function validateManualUrls() {
    const lines = $('textarea-manual-links').value.split('\n').map(value => value.trim()).filter(Boolean);
    if (lines.some(value => !canonicalGroupUrl(value))) throw new Error('Há um link de grupo inválido. Use apenas URLs HTTPS diretas do Facebook.');
  }
  function validateVariations() {
    const all = [{ text: state.firstMessageText ?? $('pub-message-text').value, photos: state.draftMedia.photos || [], video: state.draftMedia.video }, ...state.extraVariations];
    if (all.some(item => (String(item.text || '').trim() || (item.photos || []).length || item.video) && !String(item.text || '').trim())) {
      throw new Error('Toda mensagem com anexo também precisa de texto.');
    }
  }
  async function persistDraft() {
    if (!state.draft && !state.settings) return null;
    try {
      syncActiveMessage(); validateManualUrls(); validateVariations();
      const payload = {
        mode: $('pub-post-mode').value, message: state.firstMessageText || '', variations: variationsForSave(), listing: listingForSave(),
        selected_group_urls: selectedUrls(),
      };
      const result = unwrap(await invoke('save_draft', payload));
      state.draft = result.draft;
      state.selected = new Set((result.draft.selected_group_urls || []).map(canonicalGroupUrl).filter(Boolean));
      state.dirty = false;
      return result;
    } catch (error) { status('browserOperation', error.message, 'error'); return null; }
  }
  function scheduleSettingsSave() {
    clearTimeout(timers.settingsSave);
    timers.settingsSave = setTimeout(saveSettings, 500);
  }

  function variationsForSave() {
    const first = { id: 'draft', text: state.firstMessageText ?? $('pub-message-text').value, photos: state.draftMedia.photos || [], video: state.draftMedia.video || null };
    return [first, ...state.extraVariations].filter(item => String(item.text || '').trim() || (item.photos || []).length || item.video);
  }
  function listingForSave() {
    return {
      kind: 'item', title: $('saleTitle').value, price: $('salePrice').value,
      category: $('saleCategory').value, condition: $('saleCondition').value,
      location: $('saleLocation').value,
      preferences: { public: $('salePublic').checked, pickup: $('salePickup').checked, delivery: $('saleDelivery').checked },
    };
  }
  function selectedUrls() {
    // ONLY groups the user marked by hand or pasted as a link can ever be
    // destinations. The scanned library/search results are never auto-added.
    const manual = $('textarea-manual-links').value.split('\n').map(value => value.trim()).filter(Boolean);
    const urls = [...state.selected, ...manual];
    return [...new Set(urls.map(canonicalGroupUrl).filter(Boolean))];
  }
  function updateSelectedSummary() {
    UI.screens.marketplace?.renderGroupSummary?.();
    const count = selectedUrls().length, mode = $('pub-post-mode').value, legacySale = mode === 'sale' || mode === 'marketplace';
    if (legacySale) {
      $('selectedSummary').textContent = 'Rascunho de venda legado: use a aba Marketplace para revisar os destinos.';
      $('previewDestination').textContent = 'Marketplace / grupo de vendas · aba dedicada';
      return;
    }
    $('selectedSummary').textContent = count ? `${count} destino(s) selecionado(s)` : 'Nenhum grupo selecionado';
    $('previewDestination').textContent = count ? `${count} destino(s) na fila` : 'Selecione um grupo';
  }

  function clearSelectedGroups() {
    // Clear the live selection and the persisted draft lists; message text,
    // variations, listing fields and the group library stay untouched.
    void clearPendingQueueRows();
    state.selected = new Set();
    $('textarea-manual-links').value = '';
    if ($('dest-group-list')) $('dest-group-list').value = 'selected';
    if (state.draft) state.draft.selected_group_urls = [];
    if (state.marketplaceDraft) {
      state.marketplaceDraft = { ...state.marketplaceDraft, group_urls: [] };
    }
    state.groupSelectionTouched = false;
    UI.screens.groups?.render?.();
    updateSelectedSummary();
    scheduleSave();
    return true;
  }

  async function persistClearedSelection() {
    // Persist "no destinations" without re-validating the message text: the
    // queue reset must never fail because of an unrelated draft warning.
    try {
      const current = state.draft || {};
      const payload = {
        mode: 'common',
        message: current.message || state.firstMessageText || '',
        variations: Array.isArray(current.variations) ? current.variations : variationsForSave(),
        listing: current.listing || listingForSave(),
        selected_group_urls: [],
      };
      const result = unwrap(await invoke('save_draft', payload));
      state.draft = result.draft;
      state.selected = new Set();
      state.dirty = false;
      return result;
    } catch (_) { return null; }
  }

  async function clearPendingQueueRows() {
    // No selection means no pending destination: rows from the previous
    // execution must not survive a selection reset.
    try { unwrap(await invoke('discard_stale_queue', [])); } catch (_) { /* nothing pending */ }
  }

  function addVariation() {
    let index = -1;
    for (let candidate = 1; candidate <= 5; candidate += 1) {
      const item = state.extraVariations[candidate - 1];
      if (!item || (!String(item.text || '').trim() && !(item.photos || []).length && !item.video)) { index = candidate; break; }
    }
    if (index < 0) return toast('Use no máximo 6 mensagens no total.', 'error');
    showMessage(index); $('pub-message-text').focus?.();
  }
  function clearAllMessages() {
    // Wipe every message slot (1 to 6) and all attachments of the publication.
    cancelScheduledSave();
    state.firstMessageText = '';
    state.draftMedia = { photos: [], video: null };
    state.extraVariations = [];
    state.activeMessage = 0;
    $('pub-message-text').value = '';
    $('pub-file-input').value = '';
    if ($('messageBundleStatus')) $('messageBundleStatus').textContent = '';
    renderMediaPreview();
    syncMessageTabs();
    updatePreview();
    state.dirty = true;
    void persistDraft();
    toast('Mensagens e anexos foram limpos.', 'success');
    return true;
  }
  function renderVariations() { syncMessageTabs(); }
  function mediaLabel(media) {
    if (typeof media === 'string') return media.split(/[\\/]/).pop() || media;
    return media?.name || media?.id || 'Anexo';
  }
  function mediaNames(variation) {
    return [...(variation?.photos || []).map(mediaLabel), variation?.video ? mediaLabel(variation.video) : null].filter(Boolean).join(' · ');
  }
  function renderMediaPreview() {
    const media = currentMedia(), preview = $('draftMediaPreview');
    const photos = media?.photos || [], video = media?.video || null;
    const hasMedia = photos.length > 0 || !!video, names = mediaNames(media);
    preview.classList.toggle('hidden', !hasMedia);
    const chips = [
      ...photos.map((photo, index) => `<span class="media-chip">${escapeHtml(mediaLabel(photo))}<button type="button" class="btn btn--danger-subtle btn--sm" data-remove-media="photo" data-index="${index}" aria-label="Remover ${escapeHtml(mediaLabel(photo))}">Remover</button></span>`),
      ...(video ? [`<span class="media-chip">${escapeHtml(mediaLabel(video))}<button type="button" class="btn btn--danger-subtle btn--sm" data-remove-media="video" data-index="0" aria-label="Remover ${escapeHtml(mediaLabel(video))}">Remover</button></span>`] : []),
    ];
    preview.innerHTML = chips.join('');
    $('btn-remove-attachment')?.classList.toggle('hidden', !hasMedia);
    if ($('attachmentRemoveStatus')) $('attachmentRemoveStatus').textContent = hasMedia
      ? 'Remova uma mídia individual ou todo o anexo; os outros rascunhos serão preservados.'
      : 'Nenhum anexo selecionado. Você pode adicionar fotos ou vídeos quando quiser.';
    $('dropzone-text').textContent = names ? 'Clique ou arraste para substituir os anexos' : 'Arraste fotos ou vídeos aqui ou clique para selecionar';
  }
  function removeMedia(type, index) {
    const media = currentMedia(), photos = [...(media?.photos || [])];
    if (type === 'video') setCurrentMedia({ photos, video: null });
    else {
      const photoIndex = Number(index);
      if (!Number.isInteger(photoIndex) || photoIndex < 0 || photoIndex >= photos.length) return;
      photos.splice(photoIndex, 1); setCurrentMedia({ photos, video: media?.video || null });
    }
    state.dirty = true; renderMediaPreview(); updatePreview(); scheduleSave();
    toast('Anexo removido do rascunho. O arquivo da biblioteca foi preservado.', 'success');
  }
  function removeCurrentMedia() {
    setCurrentMedia({ photos: [], video: null });
    state.dirty = true; renderMediaPreview(); updatePreview(); scheduleSave();
    toast('Todos os anexos foram removidos deste rascunho.', 'success');
  }
  function readDataUrl(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result); reader.onerror = () => reject(reader.error || new Error('Falha ao ler o arquivo.'));
      reader.onabort = () => reject(new Error('Leitura cancelada.')); reader.readAsDataURL(file);
    });
  }
  async function saveFile(file) {
    const data = await readDataUrl(file), encoded = data.split(',', 2)[1] || '';
    const normalized = `data:${mediaMime(file)};base64,${encoded}`;
    const result = unwrap(await invoke('save_media', normalized, file.name));
    return result.media;
  }
  const MIME_BY_EXTENSION = { png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', webp: 'image/webp', mp4: 'video/mp4', mov: 'video/quicktime', m4v: 'video/x-m4v' };
  function mediaMime(file) {
    const extension = String(file.name || '').split('.').pop().toLowerCase(), reported = String(file.type || '').toLowerCase();
    const allowed = ['image/png', 'image/jpeg', 'image/webp', 'video/mp4', 'video/quicktime', 'video/x-m4v'];
    return allowed.includes(reported) ? reported : (MIME_BY_EXTENSION[extension] || reported);
  }
  function validFile(file) {
    const mime = mediaMime(file), image = ['image/png', 'image/jpeg', 'image/webp'].includes(mime), video = ['video/mp4', 'video/quicktime', 'video/x-m4v'].includes(mime);
    if (!image && !video) throw new Error(`Formato não aceito: ${file.name}`);
    if (image && file.size > 10 * 1024 * 1024) throw new Error('Cada imagem deve ter até 10 MB.');
    if (video && file.size > 200 * 1024 * 1024) throw new Error('O vídeo deve ter até 200 MB.');
    return image ? 'image' : 'video';
  }
  async function handleDraftMedia(files) {
    if (!files.length) return;
    try {
      const kinds = files.map(validFile);
      if (kinds.includes('video') && files.length > 1) throw new Error('Selecione várias fotos ou apenas um vídeo.');
      if (kinds.filter(kind => kind === 'image').length > 10) throw new Error('Use até 10 fotos por mensagem.');
      if (kinds.filter(kind => kind === 'image').reduce((sum, _, index) => sum + files[index].size, 0) > 30 * 1024 * 1024) throw new Error('As fotos devem totalizar no máximo 30 MB.');
      const saved = [];
      for (const file of files) saved.push({ kind: validFile(file), media: await saveFile(file) });
      if (saved[0].kind === 'video') setCurrentMedia({ photos: [], video: saved[0].media });
      else setCurrentMedia({ photos: saved.map(item => item.media), video: null });
      $('pub-file-input').value = ''; state.dirty = true; renderMediaPreview(); updatePreview(); scheduleSave();
      toast('Anexo salvo localmente.', 'success');
    } catch (error) { toast(error.message, 'error'); }
  }

  async function exportMessages() {
    try {
      const result = unwrap(await invoke('download_messages', $('toggle-include-attachments').checked));
      $('messageBundleStatus').textContent = `${result.messages} mensagem(ns) e anexos salvos em ${result.path}`;
      toast('Preset JSON salvo localmente.', 'success');
    } catch (error) { $('messageBundleStatus').textContent = error.message; toast(error.message, 'error'); }
  }
  async function importMessages(event) {
    const input = event.target, file = input.files && input.files[0]; if (!file) return;
    try {
      if (file.size > 600 * 1024 * 1024) throw new Error('O arquivo é grande demais. Divida os anexos e tente novamente.');
      const payload = JSON.parse(await file.text()), result = unwrap(await invoke('import_messages', payload, true, true));
      state.draft = result.draft;
      state.dirty = false;
      populateDraft();
      // O JSON de grupos pertence a Publicações; limpa somente a flag legada
      // local, sem trocar de aba nem apagar o rascunho dedicado do Marketplace.
      state.legacySaleDraft = false;
      toggleMode();
      updateSelectedSummary();
      $('messageBundleStatus').textContent = `${result.imported} mensagem(ns) carregadas. Revise o conteúdo antes de publicar.`;
      toast('Mensagens e anexos carregados localmente.', 'success');
    } catch (error) { $('messageBundleStatus').textContent = `Não foi possível carregar o arquivo: ${error.message}`; toast(error.message, 'error'); }
    finally { input.value = ''; }
  }

  function previewLink(text) {
    const match = String(text || '').match(/https?:\/\/[^\s<>"']+/i);
    if (!match) return '';
    const candidate = match[0].replace(/[.,;:!?\]\)}]+$/g, '');
    try {
      const url = new URL(candidate);
      return url.protocol === 'http:' || url.protocol === 'https:' ? url.href : '';
    } catch (_) { return ''; }
  }

  function previewFallback(container, message) {
    container.innerHTML = `<div class="fb-preview-fallback">${escapeHtml(message)}</div>`;
  }

  function renderPreviewMedia(container, preview, request) {
    const name = preview?.name || 'Mídia da mensagem';
    if (!preview?.src) {
      previewFallback(container, preview?.kind === 'video' ? `Vídeo anexado: ${name}` : 'Não foi possível carregar a imagem.');
      return;
    }
    if (preview.kind === 'video') {
      container.innerHTML = `<video class="fb-preview-video" src="${escapeHtml(preview.src)}" controls preload="metadata" aria-label="${escapeHtml(name)}"></video>`;
    } else {
      container.innerHTML = `<img class="fb-preview-image" src="${escapeHtml(preview.src)}" alt="${escapeHtml(name)}" />`;
    }
    const element = container.querySelector(preview.kind === 'video' ? 'video' : 'img');
    if (element) element.addEventListener('error', () => {
      if (request === previewRequest) previewFallback(container, 'Não foi possível carregar a mídia.');
    });
  }

  async function loadAttachmentPreview(reference, request, label) {
    try {
      const result = unwrap(await invoke('get_preview_media', reference));
      if (request !== previewRequest) return;
      const preview = result.preview;
      if (preview?.src) renderPreviewMedia($('fb-preview-media'), preview, request);
      else previewFallback($('fb-preview-media'), preview?.kind === 'video' ? `Vídeo anexado: ${preview.name || label}` : label);
    } catch (_) {
      if (request === previewRequest) previewFallback($('fb-preview-media'), 'Não foi possível carregar o anexo.');
    }
  }

  async function loadLinkPreview(link, request) {
    try {
      const result = unwrap(await invoke('get_link_thumbnail', link));
      if (request !== previewRequest) return;
      if (result.thumbnail?.src) renderPreviewMedia($('fb-preview-media'), result.thumbnail, request);
      else previewFallback($('fb-preview-media'), 'Prévia do link indisponível.');
    } catch (_) {
      if (request === previewRequest) previewFallback($('fb-preview-media'), 'Prévia do link indisponível.');
    }
  }

  function updateFacebookMedia(text, media) {
    const container = $('fb-preview-media');
    const photos = media?.photos || [], attachment = photos[0] || media?.video || null;
    const link = attachment ? '' : previewLink(text);
    if (!attachment && !link) {
      previewSignature = '';
      previewRequest += 1;
      clearTimeout(previewTimer);
      container.classList.add('hidden');
      container.innerHTML = '';
      return;
    }
    const signature = attachment
      ? `attachment:${attachment.id || `${attachment.kind || 'media'}:${attachment.name || ''}`}`
      : `link:${link}`;
    if (signature === previewSignature) return;
    previewSignature = signature;
    const request = ++previewRequest;
    clearTimeout(previewTimer);
    container.classList.remove('hidden');
    const label = mediaNames(media) || (link ? 'prévia do link' : 'anexo');
    if (attachment) {
      previewFallback(container, `Carregando ${label}…`);
      void loadAttachmentPreview(attachment, request, label);
    } else {
      previewFallback(container, 'Buscando prévia do link…');
      previewTimer = setTimeout(() => {
        if (request === previewRequest) void loadLinkPreview(link, request);
      }, 350);
    }
  }

  function updatePreview() {
    const text = $('pub-message-text').value, media = currentMedia();
    $('pub-char-counter').textContent = `${text.length} caracteres`;
    $('fb-preview-body').textContent = text || 'Sua mensagem aparecerá aqui.';
    $('fb-preview-body').classList.toggle('placeholder', !text);
    updateSelectedSummary(); syncMessageTabs();
    updateFacebookMedia(text, media);
  }

  function queuePayload() {
    return {
      // Os botões desta tela são do fluxo comum de grupos; o Marketplace tem
      // seu próprio payload e só é acionado explicitamente na aba dedicada.
      mode: 'common', group_urls: selectedUrls(), variations: variationsForSave(), listing: listingForSave(),
      message: state.firstMessageText || '', include_media: $('toggle-include-attachments').checked, rotation: state.rotationMode || 'sequential',
    };
  }
  function queuedCommonItems(queue) {
    return ((queue && queue.items) || []).filter(item => item && item.status === 'queued');
  }
  function assertQueueMatchesSelection(queue, selection) {
    // Pending rows must belong exclusively to the selection shown on screen.
    const allowed = new Set(selection);
    const queued = queuedCommonItems(queue).map(item => canonicalGroupUrl(item.group_url || item.url)).filter(Boolean);
    const foreign = queued.filter(url => !allowed.has(url));
    if (foreign.length) {
      throw new Error('A fila contém destinos de uma seleção anterior. Limpe a fila em “Limpar fila” e inicie novamente.');
    }
    return queued;
  }
  async function runQueue(replace) {
    try {
      syncActiveMessage(); validateManualUrls(); validateVariations();
      const hasMedia = variationsForSave().some(item => (item.photos || []).length || item.video);
      if (state.contentType === 'midia' && (!hasMedia || !$('toggle-include-attachments').checked)) throw new Error('Selecione e inclua ao menos uma foto ou um vídeo para o tipo Foto/Vídeo.');
      const payload = queuePayload();
      const selection = payload.group_urls;
      // Changing the selection/modality replaces the pending queue: nothing
      // from the previous run survives, so the appending path starts clean.
      if (!replace) {
        try {
          const current = state.queue?.items?.length ? state.queue : unwrap(await invoke('get_queue')).queue;
          const stale = queuedCommonItems(current).some(item => {
            const url = canonicalGroupUrl(item.group_url || item.url);
            return url && !selection.includes(url);
          });
          if (stale) unwrap(await invoke('discard_stale_queue', selection));
        } catch (_) { /* enqueue validates the selection in Python as well */ }
      }
      const enqueued = unwrap(await invoke('enqueue', {
        ...payload, delay_min: Number($('range-min-interval').value), delay_max: Number($('range-max-interval').value), replace: !!replace,
      }));
      // Validate the queued set before firing the run.
      assertQueueMatchesSelection(enqueued.queue, selection);
      if (replace) {
        unwrap(await invoke('start_queue'));
        if (state.settings?.background === true) await UI.windowControl('minimize');
      }
      toast(replace ? 'Fila iniciada. Um envio será executado por vez.' : 'Destinos adicionados à fila.', 'success');
      await refresh(true);
    } catch (error) { toast(error.message, 'error'); }
  }
  async function startSavedQueue() {
    const items = state.queue?.items || [];
    if (!items.length) { await runQueue(true); return; }
    if (state.queue?.paused) { await resumeQueue(); return; }
    if (!items.some(item => item.status === 'queued')) {
      const canRequeue = items.some(item => item.status === 'falha' && item.click_attempted === false);
      toast(canRequeue ? 'Use “Reenfileirar falhas” para criar uma nova tentativa manual; incertos não são reenviados.' : 'Não há envios pendentes. Resultados incertos não são reenviados automaticamente.', 'error'); return;
    }
    try {
      const selection = selectedUrls();
      // Drop pending rows from a previous modality/selection before starting.
      const stale = queuedCommonItems(state.queue).some(item => {
        const url = canonicalGroupUrl(item.group_url || item.url);
        return url && !selection.includes(url);
      });
      if (stale) {
        unwrap(await invoke('discard_stale_queue', selection));
        const reloaded = unwrap(await invoke('get_queue'));
        state.queue = reloaded.queue;
        if (!queuedCommonItems(state.queue).length) {
          throw new Error('Nenhum envio pendente pertence à seleção atual. Use “Iniciar fila” para montar a fila com os grupos selecionados.');
        }
      }
      assertQueueMatchesSelection(state.queue, selection);
      unwrap(await invoke('start_queue'));
      if (state.settings?.background === true) await UI.windowControl('minimize');
      toast('Fila salva iniciada. Um envio será executado por vez.', 'success'); await refresh(true);
    } catch (error) { toast(error.message, 'error'); }
  }
  async function stopQueue() { try { unwrap(await invoke('stop_queue')); toast('Parada solicitada; a ação atual será preservada.'); await refresh(true); } catch (error) { toast(error.message, 'error'); } }
  async function pauseQueue() { try { unwrap(await invoke('pause_queue')); toast('Pausa solicitada entre os envios.'); await refresh(true); } catch (error) { toast(error.message, 'error'); } }
  async function resumeQueue() { try { unwrap(await invoke('resume_queue')); if (state.settings?.background === true) await UI.windowControl('minimize'); toast('Fila retomada explicitamente.'); await refresh(true); } catch (error) { toast(error.message, 'error'); } }
  async function abortQueue() { try { unwrap(await invoke('abort_queue')); toast('Aborto solicitado; resultados incertos não serão reenviados.'); await refresh(true); } catch (error) { toast(error.message, 'error'); } }
  async function requeueFailed() { try { const result = unwrap(await invoke('requeue_failed_queue', true)); toast(`${result.queue.requeued || 0} falha(s) sem clique reenfileirada(s). Itens incertos foram preservados.`, 'success'); await refresh(true); } catch (error) { toast(error.message, 'error'); } }
  async function clearFailed() { try { const result = unwrap(await invoke('clear_failed_queue')); toast(`${result.queue.cleared || 0} falha(s) sem clique removida(s); cliques tentados, resultados desconhecidos e incertos foram preservados.`, 'success'); await refresh(true); } catch (error) { toast(error.message, 'error'); } }
  async function clearCompleted() { try { const result = unwrap(await invoke('clear_completed_queue')); toast(`${result.queue.cleared || 0} sucesso(s) confirmado(s) removido(s); resultados legados, falhas e incertos foram preservados.`, 'success'); await refresh(true); } catch (error) { toast(error.message, 'error'); } }
  async function clearQueue() {
    try {
      const uncertain = (state.queue?.items || []).some(item => item.status === 'incerto' || item.status === 'running');
      if (!window.confirm(uncertain ? 'Limpar toda a fila, incluindo resultados incertos? Eles podem representar um clique já acionado.' : 'Limpar a fila e os destinos selecionados? Logs, cookies e configurações serão preservados.')) return;
      if (uncertain && !window.confirm('Confirme novamente: deseja apagar os resultados incertos da fila?')) return;
      unwrap(await invoke('clear_queue', uncertain, uncertain));
      // Queue cleared => selection and its counter are cleared too, so the
      // next run can only use the groups the user marks/pastes next.
      cancelScheduledSave();
      state.selected = new Set();
      $('textarea-manual-links').value = '';
      if ($('dest-group-list')) $('dest-group-list').value = 'selected';
      if (state.draft) {
        state.draft.selected_group_urls = [];
        state.draft.updated_at = new Date().toISOString();
      }
      state.groupSelectionTouched = false;
      UI.screens.groups?.render?.();
      updateSelectedSummary();
      await clearPendingQueueRows();
      // Persist the empty selection right now; otherwise get_state() would
      // hand back the previous destinations and repopulate the counter.
      await persistClearedSelection();
      // Keep the live draft on screen (typed text is not replaced by the
      // stored one) and save everything again with the empty destination list.
      state.dirty = true;
      scheduleSave();
      toast('Fila e destinos selecionados limpos. Logs, cookies e configurações foram preservados.', 'success');
      await refresh(true);
    } catch (error) { toast(error.message, 'error'); }
  }
  async function refreshQueueView() {
    const filters = state.queueFilters || { status: 'all', query: '' };
    if (!state.queue || (filters.status === 'all' && !filters.query)) { state.queueView = state.queue; return; }
    const result = unwrap(await invoke('get_queue', filters)); state.queueView = result.queue;
  }
  async function updateQueueFilter() { try { await refreshQueueView(); renderQueue(); } catch (error) { toast(error.message, 'error'); } }
  function renderQueue() {
    const queue = state.queue || { items: [], counts: {} }, view = state.queueView || queue, counts = queue.counts || {};
    const set = (id, value) => { const element = document.getElementById(id); if (element) element.textContent = value; };
    set('queue-total', counts.total || 0); set('queue-success', counts.sucesso || 0); set('queue-fail', counts.falha || 0); set('queue-uncertain', counts.incerto || 0);
    const active = !!(queue.running || queue.working), hasQueued = (queue.items || []).some(item => item.status === 'queued'), hasFailed = (queue.items || []).some(item => item.status === 'falha');
    $('queueState').textContent = queue.paused ? 'Pausada' : active ? 'Em execução' : queue.interrupted ? 'Interrompida' : 'Pronto';
    $('queueRunLabel').textContent = queue.run_id ? `Execução ${String(queue.run_id).slice(0, 8)}` : 'Nenhuma execução';
    $('btn-stop-queue').classList.toggle('hidden', !active); $('btn-start-queue').disabled = active || !!queue.paused; $('btn-add-queue').disabled = active;
    $('btn-pause-queue').disabled = !active && !hasQueued; $('btn-resume-queue').disabled = !queue.paused; $('btn-abort-queue').disabled = !active && !(queue.items || []).length;
    $('btn-requeue-queue').disabled = active || !hasFailed; $('btn-clear-failed').disabled = active || !hasFailed; $('btn-clear-queue').disabled = active;
    $('btn-clear-done').disabled = active || !counts.sucesso;
    const container = $('tbody-queue'); container.replaceChildren();
    if (!view.items?.length) { container.innerHTML = '<tr><td colspan="3" class="empty">Os envios aparecerão aqui.</td></tr>'; return; }
    view.items.slice().reverse().forEach(item => {
      const row = document.createElement('tr'), url = escapeHtml(item.group_url || '—'), label = escapeHtml(statusLabel(item.status));
      const reason = escapeHtml(item.motivo || item.result?.motivo || item.result?.reason || item.result?.error || 'Aguardando execução.');
      const tone = item.status === 'sucesso' ? 'success' : item.status === 'falha' ? 'danger' : 'warning';
      row.innerHTML = `<td class="mono-cell">${url}</td><td><span class="badge badge--${tone}">${label}</span></td><td class="text-secondary">${reason}</td>`;
      container.append(row);
    });
  }

  async function connectBrowser() {
    const mode = $('conn-mode').value, launch = mode !== 'attach';
    try {
      if (mode === 'cookies' && $('textarea-cookies-json').value.trim()) unwrap(await invoke('save_cookies', $('textarea-cookies-json').value));
      unwrap(await invoke('start_browser_connect', { mode, launch, cdp_url: $('conn-cdp-url').value, cdp_port: Number($('conn-cdp-port').value), profile_dir: $('conn-profile-dir').value, chrome_path: $('conn-chrome-exe').value }));
      status('browserOperation', 'Conexão solicitada. Aguarde a abertura do Chromium…'); setTimeout(() => refresh(true), 1200);
    } catch (error) { status('browserOperation', error.message, 'error'); }
  }
  async function disconnectBrowser() {
    try { unwrap(await invoke('disconnect_browser')); toast('Chromium desconectado do Desktop.'); await refresh(true); }
    catch (error) { toast(error.message, 'error'); }
  }
  function renderConnection() {
    const browser = state.browser || {}, online = !!browser.connected, pill = $('connection-pill');
    pill.classList.toggle('status-pill--success', online); pill.classList.toggle('status-pill--offline', !online);
    const labels = pill.querySelectorAll('span'); if (labels.length) labels[labels.length - 1].textContent = online ? `Chromium conectado · ${browser.mode === 'launch' ? 'perfil persistente' : browser.mode === 'attach' ? 'CDP' : 'cookies'}` : 'Chromium não conectado';
    $('browserMode').textContent = browser.mode ? browser.mode.toUpperCase() : 'DESCONECTADO';
    $('sidebar-conn-text').textContent = online ? 'Status: Conectado' : 'Status: Desconectado';
    $('sidebar-connection-dot').classList.toggle('status-dot--green', online);
    $('statusbar-connection-dot').classList.toggle('status-dot--green', online);
    $('statusbar-text').textContent = online ? `Status: Chromium conectado · ${browser.mode || 'CDP'} · Pronto` : 'Status: local · conecte o Chromium para publicar';
    if (browser.profile_dir && !$('conn-profile-dir').value) $('conn-profile-dir').value = browser.profile_dir;
    updateCdpCommand();
    const operation = browser.operation;
    if (operation) status('browserOperation', operation.error ? operation.error : operation.message || '', operation.error ? 'error' : operation.running ? '' : 'success');
  }

  function suggestCities() {
    clearTimeout(timers.city);
    timers.city = setTimeout(async () => {
      try {
        const result = unwrap(await invoke('get_city_suggestions', $('saleLocation').value)), list = $('citySuggestions'); list.replaceChildren();
        result.items.forEach(city => { const option = document.createElement('option'); option.value = city.facebook; option.label = city.label; list.append(option); });
      } catch (_) { /* suggestions are optional; final validation remains strict */ }
    }, 250);
  }
  function intervalChanged() { syncIntervalLabels(); scheduleSettingsSave(); }

  function bind() {
    on('conn-mode', 'change', toggleConnectionFields); on('btn-fb-connect', 'click', connectBrowser); on('btn-fb-disconnect', 'click', disconnectBrowser);
    ['conn-cdp-url', 'conn-cdp-port', 'conn-profile-dir', 'conn-chrome-exe'].forEach(id => { on(id, 'input', updateCdpCommand); on(id, 'change', scheduleSettingsSave); });
    on('pub-post-mode', 'change', () => { toggleMode(); scheduleSave(); });
    ['pub-message-text', 'saleTitle', 'salePrice', 'saleCategory', 'saleLocation', 'saleCondition'].forEach(id => on(id, 'input', () => { if (id === 'pub-message-text') syncActiveMessage(); state.dirty = true; updatePreview(); scheduleSave(); }));
    ['salePublic', 'salePickup', 'saleDelivery'].forEach(id => on(id, 'change', scheduleSave));
    on('toggle-include-attachments', 'change', () => { $('pref-include-media').checked = $('toggle-include-attachments').checked; state.dirty = true; scheduleSave(); scheduleSettingsSave(); });
    on('pref-include-media', 'change', () => { $('toggle-include-attachments').checked = $('pref-include-media').checked; state.dirty = true; scheduleSave(); scheduleSettingsSave(); });
    on('pref-run-background', 'change', scheduleSettingsSave);
    on('pub-file-input', 'change', event => handleDraftMedia([...event.target.files]));
    on('btn-remove-attachment', 'click', removeCurrentMedia);
    const mediaPreview = $('draftMediaPreview');
    mediaPreview?.addEventListener('click', event => {
      const button = event.target.closest?.('[data-remove-media]');
      if (button) removeMedia(button.dataset.removeMedia, button.dataset.index);
    });
    const dropzone = $('pub-dropzone'), fileInput = $('pub-file-input');
    if (dropzone) {
      dropzone.addEventListener('click', event => { if (event.target !== fileInput) fileInput.click(); });
      dropzone.addEventListener('keydown', event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); fileInput.click(); } });
      dropzone.addEventListener('dragover', event => event.preventDefault());
      dropzone.addEventListener('drop', event => { event.preventDefault(); handleDraftMedia([...(event.dataTransfer?.files || [])]); });
    }
    on('btn-add-message', 'click', addVariation); on('btn-clear-all-messages', 'click', clearAllMessages);
    on('btn-json-templates', 'click', exportMessages); on('importMessages', 'change', importMessages);
    on('btn-load-json-templates', 'click', () => $('importMessages').click());
    on('range-min-interval', 'input', intervalChanged); on('range-max-interval', 'input', intervalChanged);
    on('btn-start-queue', 'click', startSavedQueue); on('btn-add-queue', 'click', () => runQueue(false)); on('btn-stop-queue', 'click', stopQueue);
    on('btn-pause-queue', 'click', pauseQueue); on('btn-resume-queue', 'click', resumeQueue); on('btn-abort-queue', 'click', abortQueue);
    on('btn-requeue-queue', 'click', requeueFailed); on('btn-clear-failed', 'click', clearFailed); on('btn-clear-queue', 'click', clearQueue); on('btn-clear-done', 'click', clearCompleted);
    on('btn-export-queue-log', 'click', exportReport); on('dest-group-list', 'change', updateSelectedSummary);
    on('queueStatusFilter', 'change', event => { state.queueFilters.status = event.target.value; updateQueueFilter(); });
    on('queueQuery', 'input', event => { state.queueFilters.query = event.target.value; updateQueueFilter(); });
    on('saleLocation', 'input', suggestCities);
    document.querySelectorAll('#msg-tabs [data-msg-index]').forEach(button => button.addEventListener('click', () => showMessage(Number(button.dataset.msgIndex))));
    document.querySelectorAll('#seg-post-type [data-type]').forEach(button => button.addEventListener('click', () => {
      state.contentType = button.dataset.type;
      document.querySelectorAll('#seg-post-type [data-type]').forEach(other => other.classList.toggle('is-active', other === button));
      if (state.contentType === 'link') toast('Links são preservados como texto na mensagem.', 'success');
    }));
    document.querySelectorAll('#seg-rotation-mode [data-rotation]').forEach(button => button.addEventListener('click', () => {
      state.rotationMode = button.dataset.rotation;
      document.querySelectorAll('#seg-rotation-mode [data-rotation]').forEach(other => other.classList.toggle('is-active', other === button));
    }));
    document.querySelectorAll('.step-btn[data-target]').forEach(button => button.addEventListener('click', () => {
      const input = document.getElementById(button.dataset.target === 'min-interval' ? 'range-min-interval' : 'range-max-interval'); if (!input) return;
      input.value = String(Math.max(Number(input.min || 5), Math.min(Number(input.max || 600), Number(input.value) + Number(button.dataset.delta || 0))));
      intervalChanged();
    }));
    document.querySelectorAll('#queue-filter-tabs [data-qfilter]').forEach(button => button.addEventListener('click', () => {
      const filter = button.dataset.qfilter, aliases = { pending: 'queued', sent: 'sucesso', fail: 'falha' };
      state.queueFilters.status = aliases[filter] || 'all'; $('queueStatusFilter').value = state.queueFilters.status;
      document.querySelectorAll('#queue-filter-tabs [data-qfilter]').forEach(other => other.classList.toggle('is-active', other === button)); updateQueueFilter();
    }));
  }

  UI.screens.publish = {
    bind, populateDraft, toggleConnectionFields, toggleMode, updateCdpCommand, scheduleSave, persistDraft,
    scheduleSettingsSave, variationsForSave, listingForSave, selectedUrls, updateSelectedSummary, clearSelectedGroups, clearAllMessages,
    renderVariations, renderMediaPreview, removeMedia, removeCurrentMedia, updatePreview, queuePayload, runQueue,
    startSavedQueue, stopQueue, pauseQueue, resumeQueue, abortQueue, requeueFailed,
    clearFailed, clearCompleted, clearQueue, renderQueue, refreshQueueView, connectBrowser, disconnectBrowser, renderConnection, suggestCities,
    showMessage, syncMessageTabs, syncIntervalLabels,
  };
})();
