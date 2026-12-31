/* Composer, draft, media and queue screen. View state only; publishing stays in Python. */
(() => {
  'use strict';
  const UI = window.MacroDivUI;
  const { state, timers, $, invoke, unwrap, escapeHtml, canonicalGroupUrl, toast, status, statusLabel } = UI;
  const refresh = (...args) => UI.refresh(...args);
  const switchView = (...args) => UI.switchView(...args);
  const saveSettings = (...args) => UI.screens.settings.saveSettings(...args);
  const exportReport = (...args) => UI.screens.logs.exportReport(...args);

  function populateDraft() {
    const draft = state.draft || {};
    $('message').value = draft.message || '';
    $('postMode').value = draft.mode || 'common';
    $('includeMedia').checked = state.settings ? state.settings.include_media !== false : true;
    $('settingsIncludeMedia').checked = $('includeMedia').checked;
    $('settingsBackground').checked = state.settings?.background === true;
    $('settingsDelayMin').value = state.settings?.delay_min ?? 45;
    $('settingsDelayMax').value = state.settings?.delay_max ?? 105;
    $('delayMin').value = state.settings?.delay_min ?? 45;
    $('delayMax').value = state.settings?.delay_max ?? 105;
    $('cdpUrl').value = state.settings?.cdp_url || 'http://127.0.0.1:9222';
    $('cdpPort').value = state.settings?.cdp_port ?? 9222;
    $('profileDir').value = state.settings?.profile_dir || '';
    $('chromePath').value = state.settings?.chrome_path || 'C:\\playwright-browsers\\chromium-1260\\chrome-win64\\chrome.exe';
    const listing = draft.listing || {};
    $('saleTitle').value = listing.title || '';
    $('salePrice').value = listing.price || '';
    $('saleCategory').value = listing.category || '';
    $('saleCondition').value = listing.condition || 'good';
    $('saleLocation').value = listing.location || '';
    ['public', 'pickup', 'delivery'].forEach((key, index) => { $(['salePublic', 'salePickup', 'saleDelivery'][index]).checked = listing.preferences?.[key] === true; });
    const variations = Array.isArray(draft.variations) ? draft.variations : [];
    const first = variations.find(item => item.id === 'draft') || null;
    state.draftMedia = { photos: first?.photos || [], video: first?.video || null };
    state.extraVariations = variations.filter(item => item.id !== 'draft').map(item => ({ id: item.id, text: item.text || '', photos: item.photos || [], video: item.video || null }));
    if (!first && !state.extraVariations.length && $('message').value) state.draftMedia = { photos: [], video: null };
    state.selected = new Set((draft.selected_group_urls || []).map(canonicalGroupUrl).filter(Boolean));
    $('manualUrls').value = [...state.selected].join('\n');
    toggleMode();
    renderVariations();
    renderMediaPreview();
    updatePreview();
    updateSelectedSummary();
  }

  function toggleConnectionFields() {
    const launch = $('connectionMode').value === 'launch';
    $('cdpUrlField').classList.toggle('hidden', launch);
    $('cdpPortField').classList.toggle('hidden', !launch);
    $('profileField').classList.toggle('hidden', !launch);
    $('chromePathField').classList.toggle('hidden', !launch);
  }
  function toggleMode() {
    const mode = $('postMode').value;
    $('listingCard').classList.toggle('hidden', mode === 'common');
    $('modeHint').textContent = mode === 'common'
      ? 'A venda nunca será usada como fallback para uma publicação comum.'
      : mode === 'marketplace' ? 'Marketplace usa um destino próprio e exige ao menos uma foto.' : 'Os campos do item são usados somente nos grupos de vendas selecionados.';
  }

  function scheduleSave() {
    state.dirty = true;
    clearTimeout(timers.save);
    timers.save = setTimeout(persistDraft, 450);
  }
  async function persistDraft() {
    if (!state.draft && !state.settings) return;
    const payload = {
      mode: $('postMode').value, message: $('message').value,
      variations: variationsForSave(), listing: listingForSave(),
      selected_group_urls: selectedUrls(),
    };
    try {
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
    const first = { id: 'draft', text: $('message').value, photos: state.draftMedia.photos || [], video: state.draftMedia.video || null };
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
    const manual = $('manualUrls').value.split('\n').map(value => value.trim()).filter(Boolean);
    return [...new Set([...state.selected, ...manual].map(canonicalGroupUrl).filter(Boolean))];
  }
  function updateSelectedSummary() {
    const count = selectedUrls().length;
    $('selectedSummary').textContent = count ? `${count} destino(s) selecionado(s)` : 'Nenhum grupo selecionado';
    $('previewDestination').textContent = count ? `${count} destino(s) na fila` : 'Selecione um grupo';
  }

  function addVariation() {
    if (state.extraVariations.length >= 5) return toast('Use no máximo 6 mensagens no total.', 'error');
    state.extraVariations.push({ id: `variation-${Date.now()}-${Math.random().toString(16).slice(2)}`, text: '', photos: [], video: null });
    renderVariations();
    scheduleSave();
  }
  function renderVariations() {
    const container = $('variationsList');
    container.replaceChildren();
    state.extraVariations.forEach((variation, index) => {
      const row = document.createElement('div');
      row.className = 'variation-row';
      row.innerHTML = `<div class="variation-head"><strong>Mensagem ${index + 2}</strong><button type="button" class="remove-link" data-remove="${index}">Remover</button></div><textarea rows="4" maxlength="10000" placeholder="Escreva uma mensagem diferente" data-variation-text="${index}">${escapeHtml(variation.text)}</textarea><div class="variation-footer"><label class="file-label btn ghost small">Anexo opcional<input type="file" accept="image/png,image/jpeg,image/webp,video/mp4,video/quicktime,video/x-m4v,.png,.jpg,.jpeg,.webp,.mp4,.mov,.m4v" data-variation-file="${index}"></label><span class="help">${escapeHtml(mediaNames(variation)) || 'Nenhum anexo'}</span></div>`;
      container.append(row);
    });
    container.querySelectorAll('[data-variation-text]').forEach(input => input.addEventListener('input', event => {
      state.extraVariations[Number(event.target.dataset.variationText)].text = event.target.value;
      state.dirty = true; updatePreview(); scheduleSave();
    }));
    container.querySelectorAll('[data-variation-file]').forEach(input => input.addEventListener('change', event => handleExtraMedia(Number(event.target.dataset.variationFile), event.target.files[0])));
    container.querySelectorAll('[data-remove]').forEach(button => button.addEventListener('click', () => {
      state.extraVariations.splice(Number(button.dataset.remove), 1); renderVariations(); scheduleSave();
    }));
    $('addVariation').disabled = state.extraVariations.length >= 5;
  }
  function mediaNames(variation) {
    return [...(variation.photos || []).map(photo => photo.name), variation.video?.name].filter(Boolean).join(' · ');
  }
  function renderMediaPreview() {
    const preview = $('draftMediaPreview');
    const names = mediaNames({ photos: state.draftMedia.photos, video: state.draftMedia.video });
    preview.classList.toggle('hidden', !names);
    preview.innerHTML = names ? `<span class="media-chip">${escapeHtml(names)}</span>` : '';
    $('draftMediaPicker').classList.toggle('hidden', !!names);
  }
  function readDataUrl(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result); reader.onerror = () => reject(reader.error || new Error('Falha ao ler o arquivo.'));
      reader.onabort = () => reject(new Error('Leitura cancelada.')); reader.readAsDataURL(file);
    });
  }
  async function saveFile(file) {
    const data = await readDataUrl(file);
    const encoded = data.split(',', 2)[1] || '';
    const normalized = `data:${mediaMime(file)};base64,${encoded}`;
    const result = unwrap(await invoke('save_media', normalized, file.name));
    return result.media;
  }
  const MIME_BY_EXTENSION = {
    png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', webp: 'image/webp',
    mp4: 'video/mp4', mov: 'video/quicktime', m4v: 'video/x-m4v',
  };
  function mediaMime(file) {
    const extension = String(file.name || '').split('.').pop().toLowerCase();
    const reported = String(file.type || '').toLowerCase();
    const allowed = ['image/png', 'image/jpeg', 'image/webp', 'video/mp4', 'video/quicktime', 'video/x-m4v'];
    return allowed.includes(reported) ? reported : (MIME_BY_EXTENSION[extension] || reported);
  }
  function validFile(file) {
    const mime = mediaMime(file);
    const image = ['image/png', 'image/jpeg', 'image/webp'].includes(mime);
    const video = ['video/mp4', 'video/quicktime', 'video/x-m4v'].includes(mime);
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
      if (kinds.filter(kind => kind === 'image').reduce((sum, _, index) => sum + files[index].size, 0) > 30 * 1024 * 1024) throw new Error('As fotos devem totalizar no máximo 30 MB.');
      const saved = [];
      for (const file of files) saved.push({ kind: validFile(file), media: await saveFile(file) });
      if (saved[0].kind === 'video') state.draftMedia = { photos: [], video: saved[0].media };
      else state.draftMedia = { photos: saved.map(item => item.media), video: null };
      $('draftMedia').value = '';
      renderMediaPreview(); state.dirty = true; updatePreview(); scheduleSave();
      toast('Anexo salvo localmente.', 'success');
    } catch (error) { toast(error.message, 'error'); }
  }
  async function handleExtraMedia(index, file) {
    if (!file) return;
    try {
      const kind = validFile(file), media = await saveFile(file);
      const variation = state.extraVariations[index];
      variation.photos = kind === 'image' ? [media] : [];
      variation.video = kind === 'video' ? media : null;
      renderVariations(); state.dirty = true; scheduleSave();
    } catch (error) { toast(error.message, 'error'); }
  }

  async function exportMessages() {
    try {
      const result = unwrap(await invoke('download_messages', $('includeMedia').checked));
      $('messageBundleStatus').textContent = `${result.messages} mensagem(ns) e anexos salvos em ${result.path}`;
      toast('Preset JSON salvo localmente.', 'success');
    } catch (error) { $('messageBundleStatus').textContent = error.message; toast(error.message, 'error'); }
  }
  async function importMessages(event) {
    const input = event.target;
    const file = input.files && input.files[0];
    if (!file) return;
    try {
      if (file.size > 600 * 1024 * 1024) throw new Error('O arquivo é grande demais. Divida os anexos e tente novamente.');
      const payload = JSON.parse(await file.text());
      const result = unwrap(await invoke('import_messages', payload, true, true));
      state.draft = result.draft;
      state.dirty = false;
      populateDraft();
      $('messageBundleStatus').textContent = `${result.imported} mensagem(ns) carregadas. Revise o conteúdo antes de publicar.`;
      toast('Mensagens e anexos carregados localmente.', 'success');
    } catch (error) {
      $('messageBundleStatus').textContent = `Não foi possível carregar o arquivo: ${error.message}`;
      toast(error.message, 'error');
    } finally { input.value = ''; }
  }

  function updatePreview() {
    const variations = variationsForSave();
    const text = $('message').value || variations[0]?.text || '';
    $('messageCount').textContent = `${$('message').value.length} caracteres`;
    $('previewText').textContent = text || 'Sua mensagem aparecerá aqui.';
    $('previewText').classList.toggle('placeholder', !text);
    const media = state.draftMedia;
    $('previewMedia').classList.toggle('hidden', !mediaNames(media));
    $('previewMedia').innerHTML = mediaNames(media) ? `<span class="media-chip">${escapeHtml(mediaNames(media))}</span>` : '';
    updateSelectedSummary();
  }

  function queuePayload() {
    // Only collect view inputs. Destination/mode/media/variation rules are
    // applied by build_queue_entries in the Python domain service.
    return {
      mode: $('postMode').value, group_urls: selectedUrls(),
      variations: variationsForSave(), listing: listingForSave(),
      message: $('message').value, include_media: $('includeMedia').checked,
    };
  }
  async function runQueue(replace) {
    try {
      const payload = {
        ...queuePayload(), delay_min: Number($('delayMin').value),
        delay_max: Number($('delayMax').value), replace,
      };
      unwrap(await invoke('enqueue', payload));
      if (replace) unwrap(await invoke('start_queue'));
      toast(replace ? 'Fila iniciada. Um envio será executado por vez.' : 'Destinos adicionados à fila.', 'success');
      await refresh(true);
    } catch (error) { toast(error.message, 'error'); }
  }
  async function startSavedQueue() {
    const items = state.queue?.items || [];
    if (!items.length) {
      await runQueue(true);
      return;
    }
    if (state.queue?.paused) {
      await resumeQueue();
      return;
    }
    if (!items.some(item => item.status === 'queued')) {
      const canRequeue = items.some(item => item.status === 'falha' && item.click_attempted === false);
      toast(canRequeue ? 'Use “Reenfileirar falhas” para criar uma nova tentativa manual; incertos não são reenviados.' : 'Não há envios pendentes. Resultados incertos não são reenviados automaticamente.', 'error');
      return;
    }
    try {
      unwrap(await invoke('start_queue'));
      toast('Fila salva iniciada. Um envio será executado por vez.', 'success');
      await refresh(true);
    } catch (error) { toast(error.message, 'error'); }
  }
  async function stopQueue() {
    try { unwrap(await invoke('stop_queue')); toast('Parada solicitada; a ação atual será preservada.'); await refresh(true); }
    catch (error) { toast(error.message, 'error'); }
  }
  async function pauseQueue() {
    try { unwrap(await invoke('pause_queue')); toast('Pausa solicitada entre os envios.'); await refresh(true); }
    catch (error) { toast(error.message, 'error'); }
  }
  async function resumeQueue() {
    try { unwrap(await invoke('resume_queue')); toast('Fila retomada explicitamente.'); await refresh(true); }
    catch (error) { toast(error.message, 'error'); }
  }
  async function abortQueue() {
    try { unwrap(await invoke('abort_queue')); toast('Aborto solicitado; resultados incertos não serão reenviados.'); await refresh(true); }
    catch (error) { toast(error.message, 'error'); }
  }
  async function requeueFailed() {
    try {
      const result = unwrap(await invoke('requeue_failed_queue', true));
      toast(`${result.queue.requeued || 0} falha(s) sem clique reenfileirada(s). Itens incertos foram preservados.`, 'success');
      await refresh(true);
    } catch (error) { toast(error.message, 'error'); }
  }
  async function clearFailed() {
    try { unwrap(await invoke('clear_failed_queue')); toast('Somente falhas conhecidas foram removidas; logs e incertos foram preservados.'); await refresh(true); }
    catch (error) { toast(error.message, 'error'); }
  }
  async function clearQueue() {
    try {
      const uncertain = (state.queue?.items || []).some(item => item.status === 'incerto' || item.status === 'running');
      if (!window.confirm(uncertain ? 'Limpar toda a fila, incluindo resultados incertos? Eles podem representar um clique já acionado.' : 'Limpar a fila atual? Logs, cookies e configurações serão preservados.')) return;
      if (uncertain && !window.confirm('Confirme novamente: deseja apagar os resultados incertos da fila?')) return;
      unwrap(await invoke('clear_queue', uncertain, uncertain));
      toast('Fila limpa. Logs, cookies e configurações foram preservados.', 'success');
      await refresh(true);
    } catch (error) { toast(error.message, 'error'); }
  }
  async function refreshQueueView() {
    const filters = state.queueFilters || { status: 'all', query: '' };
    if (!state.queue || (filters.status === 'all' && !filters.query)) {
      state.queueView = state.queue;
      return;
    }
    const result = unwrap(await invoke('get_queue', filters));
    state.queueView = result.queue;
  }
  async function updateQueueFilter() {
    try {
      await refreshQueueView();
      renderQueue();
    } catch (error) { toast(error.message, 'error'); }
  }
  function renderQueue() {
    const queue = state.queue || { items: [], counts: {} };
    const view = state.queueView || queue;
    const counts = queue.counts || {};
    $('queueStats').innerHTML = `<span>${counts.total || 0} total</span><span class="success">${counts.sucesso || 0} sucesso</span><span class="failure">${counts.falha || 0} falha</span><span class="uncertain">${counts.incerto || 0} incerto</span>`;
    const active = !!(queue.running || queue.working);
    const hasQueued = (queue.items || []).some(item => item.status === 'queued');
    const hasFailed = (queue.items || []).some(item => item.status === 'falha');
    $('queueState').textContent = queue.paused ? 'Pausada' : active ? 'Em execução' : queue.interrupted ? 'Interrompida' : 'Pronto';
    $('queueRunLabel').textContent = queue.run_id ? `Execução ${String(queue.run_id).slice(0, 8)}` : 'Nenhuma execução';
    $('stopQueue').classList.toggle('hidden', !active);
    $('startQueue').disabled = active || !!queue.paused;
    $('addToQueue').disabled = active;
    $('pauseQueue').disabled = !active && !hasQueued;
    $('resumeQueue').disabled = !queue.paused;
    $('abortQueue').disabled = !active && !(queue.items || []).length;
    $('requeueFailed').disabled = active || !hasFailed;
    $('clearFailed').disabled = active || !hasFailed;
    $('clearQueue').disabled = active;
    const container = $('queueItems'); container.replaceChildren();
    if (!view.items?.length) { container.innerHTML = '<p class="empty">Os envios aparecerão aqui.</p>'; return; }
    view.items.slice().reverse().forEach(item => {
      const row = document.createElement('div'); row.className = 'queue-item';
      row.innerHTML = `<div class="queue-item-top"><strong title="${escapeHtml(item.group_url)}">${escapeHtml(item.group_url)}</strong><span class="status ${escapeHtml(item.status)}">${escapeHtml(statusLabel(item.status))}</span></div><small>${escapeHtml(item.motivo || item.result?.motivo || 'Aguardando execução.')}</small>`;
      container.append(row);
    });
  }

  async function connectBrowser() {
    const launch = $('connectionMode').value === 'launch';
    try {
      unwrap(await invoke('start_browser_connect', { launch, cdp_url: $('cdpUrl').value, cdp_port: Number($('cdpPort').value), profile_dir: $('profileDir').value, chrome_path: $('chromePath').value }));
      status('browserOperation', 'Conexão solicitada. Aguarde a abertura do Chromium…');
      setTimeout(() => refresh(true), 1200);
    } catch (error) { status('browserOperation', error.message, 'error'); }
  }
  function renderConnection() {
    const browser = state.browser || {};
    const online = !!browser.connected;
    $('connectionPill').classList.toggle('online', online);
    $('connectionPill').querySelector('span').textContent = online ? `Chromium conectado · ${browser.mode === 'launch' ? 'perfil persistente' : 'CDP'}` : 'Chromium não conectado';
    $('browserMode').textContent = browser.mode ? browser.mode.toUpperCase() : 'CDP';
    const operation = browser.operation || state.browser?.operation;
    if (operation) status('browserOperation', operation.error ? operation.error : operation.message || '', operation.error ? 'error' : operation.running ? '' : 'success');
  }


  function suggestCities() {
    clearTimeout(timers.city);
    timers.city = setTimeout(async () => {
      try {
        const result = unwrap(await invoke('get_city_suggestions', $('saleLocation').value));
        const list = $('citySuggestions'); list.replaceChildren();
        result.items.forEach(city => { const option = document.createElement('option'); option.value = city.facebook; option.label = city.label; list.append(option); });
      } catch (_) { /* suggestions are optional; final validation remains strict */ }
    }, 250);
  }

  function bind() {
    $('connectionMode').addEventListener('change', toggleConnectionFields);
    $('connectBrowser').addEventListener('click', connectBrowser);
    $('postMode').addEventListener('change', () => { toggleMode(); scheduleSave(); });
    ['message', 'saleTitle', 'salePrice', 'saleCategory', 'saleLocation', 'saleCondition'].forEach(id => $(id).addEventListener('input', () => { state.dirty = true; updatePreview(); scheduleSave(); }));
    ['salePublic', 'salePickup', 'saleDelivery'].forEach(id => $(id).addEventListener('change', scheduleSave));
    $('includeMedia').addEventListener('change', () => { state.dirty = true; $('settingsIncludeMedia').checked = $('includeMedia').checked; scheduleSave(); scheduleSettingsSave(); });
    $('settingsIncludeMedia').addEventListener('change', () => { $('includeMedia').checked = $('settingsIncludeMedia').checked; state.dirty = true; scheduleSave(); scheduleSettingsSave(); });
    $('draftMedia').addEventListener('change', event => handleDraftMedia([...event.target.files]));
    $('addVariation').addEventListener('click', addVariation);
    $('exportMessages').addEventListener('click', exportMessages);
    $('importMessages').addEventListener('change', importMessages);
    $('delayMin').addEventListener('input', () => { $('settingsDelayMin').value = $('delayMin').value; scheduleSettingsSave(); });
    $('delayMax').addEventListener('input', () => { $('settingsDelayMax').value = $('delayMax').value; scheduleSettingsSave(); });
    ['settingsDelayMin', 'settingsDelayMax'].forEach(id => $(id).addEventListener('input', () => {
      const publishId = id === 'settingsDelayMin' ? 'delayMin' : 'delayMax';
      $(publishId).value = $(id).value;
      scheduleSettingsSave();
    }));
    $('startQueue').addEventListener('click', startSavedQueue);
    $('addToQueue').addEventListener('click', () => runQueue(false));
    $('stopQueue').addEventListener('click', stopQueue);
    $('pauseQueue').addEventListener('click', pauseQueue);
    $('resumeQueue').addEventListener('click', resumeQueue);
    $('abortQueue').addEventListener('click', abortQueue);
    $('requeueFailed').addEventListener('click', requeueFailed);
    $('clearFailed').addEventListener('click', clearFailed);
    $('clearQueue').addEventListener('click', clearQueue);
    $('exportReport').addEventListener('click', exportReport);
    const queueStatus = $('queueStatusFilter');
    if (queueStatus) queueStatus.addEventListener('change', () => {
      state.queueFilters.status = queueStatus.value;
      updateQueueFilter();
    });
    const queueQuery = $('queueQuery');
    if (queueQuery) queueQuery.addEventListener('input', () => {
      state.queueFilters.query = queueQuery.value;
      updateQueueFilter();
    });
    $('saleLocation').addEventListener('input', suggestCities);
  }

  UI.screens.publish = {
    bind, populateDraft, toggleConnectionFields, toggleMode, scheduleSave, persistDraft,
    scheduleSettingsSave, variationsForSave, listingForSave, selectedUrls, updateSelectedSummary,
    renderVariations, renderMediaPreview, updatePreview, queuePayload, runQueue,
    startSavedQueue, stopQueue, pauseQueue, resumeQueue, abortQueue, requeueFailed,
    clearFailed, clearQueue, renderQueue, refreshQueueView, connectBrowser, renderConnection, suggestCities,
  };
})();
