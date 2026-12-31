/* Local pywebview UI. No fetch()/HTTP bridge is used for application data. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const state = {
    draft: null, settings: null, groups: [], discovery: [], filteredGroups: [],
    queue: null, browser: null, cookies: null, selected: new Set(),
    draftMedia: { photos: [], video: null }, extraVariations: [], dirty: false,
    currentView: 'publish', logs: [], groupScan: null, filtersApplied: false,
  };
  let saveTimer = null, toastTimer = null, cityTimer = null, refreshing = false;

  const titles = {
    publish: ['Central de publicações', 'Publicações', 'Prepare o conteúdo, escolha os destinos e acompanhe cada envio.'],
    groups: ['Central de publicações', 'Meus grupos', 'Encontre, filtre e selecione os destinos da fila.'],
    cookies: ['Configuração local', 'Cookies', 'Importe e aplique cookies no Chromium controlado.'],
    logs: ['Auditoria', 'Logs e relatórios', 'Baixe os registros incrementais e o relatório da fila.'],
    settings: ['Preferências', 'Configurações', 'Ajuste o ritmo, a mídia e a conexão do Desktop.'],
  };

  function api() { return window.pywebview && window.pywebview.api; }
  async function invoke(name, ...args) {
    const bridge = api();
    if (!bridge || typeof bridge[name] !== 'function') throw new Error('A API local do Desktop não está disponível. Reabra o aplicativo.');
    return await bridge[name](...args);
  }
  function unwrap(result) {
    if (!result || result.ok === false) throw new Error((result && (result.error || result.erro)) || 'A operação local falhou.');
    return result;
  }
  function escapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, char => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]));
  }
  function toast(message, type = '') {
    const element = $('toast');
    element.textContent = message;
    element.className = `toast show ${type}`;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { element.className = 'toast'; }, 4500);
  }
  function status(id, message, type = '') {
    const element = $(id);
    if (!element) return;
    element.textContent = message || '';
    element.className = `inline-status ${type}`;
  }
  function formatBytes(bytes) {
    const value = Number(bytes || 0);
    if (value < 1024) return `${value} B`;
    if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
    return `${(value / 1024 / 1024).toFixed(2)} MB`;
  }
  function formatDate(value) {
    if (!value) return '—';
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString('pt-BR');
  }
  function statusLabel(value) {
    return ({ sucesso: 'Sucesso', falha: 'Falha', incerto: 'Incerto', queued: 'Na fila', running: 'Executando' })[value] || value || '—';
  }
  function switchView(view) {
    if (!titles[view]) return;
    state.currentView = view;
    document.querySelectorAll('.view').forEach(element => element.classList.toggle('active', element.id === `view-${view}`));
    document.querySelectorAll('.nav-item').forEach(element => element.classList.toggle('active', element.dataset.view === view));
    $('breadcrumb').textContent = titles[view][0];
    $('pageTitle').textContent = titles[view][1];
    $('pageSubtitle').textContent = titles[view][2];
    if (view === 'groups') renderGroups();
    if (view === 'logs') refreshLogs();
    if (view === 'cookies') refreshCookies();
  }

  function bindEvents() {
    document.querySelectorAll('[data-view]').forEach(button => button.addEventListener('click', () => switchView(button.dataset.view)));
    document.querySelectorAll('[data-go]').forEach(button => button.addEventListener('click', () => switchView(button.dataset.go)));
    $('connectionMode').addEventListener('change', toggleConnectionFields);
    $('connectBrowser').addEventListener('click', connectBrowser);
    $('postMode').addEventListener('change', () => { toggleMode(); scheduleSave(); });
    ['message', 'saleTitle', 'salePrice', 'saleCategory', 'saleLocation', 'saleCondition'].forEach(id => $(id).addEventListener('input', () => { state.dirty = true; updatePreview(); scheduleSave(); }));
    ['salePublic', 'salePickup', 'saleDelivery'].forEach(id => $(id).addEventListener('change', scheduleSave));
    $('includeMedia').addEventListener('change', () => { state.dirty = true; $('settingsIncludeMedia').checked = $('includeMedia').checked; scheduleSave(); });
    $('settingsIncludeMedia').addEventListener('change', () => { $('includeMedia').checked = $('settingsIncludeMedia').checked; state.dirty = true; scheduleSave(); scheduleSettingsSave(); });
    $('draftMedia').addEventListener('change', event => handleDraftMedia([...event.target.files]));
    $('addVariation').addEventListener('click', addVariation);
    $('delayMin').addEventListener('input', scheduleSettingsSave);
    $('delayMax').addEventListener('input', scheduleSettingsSave);
    $('startQueue').addEventListener('click', startSavedQueue);
    $('addToQueue').addEventListener('click', () => runQueue(false));
    $('stopQueue').addEventListener('click', stopQueue);
    $('exportReport').addEventListener('click', exportReport);
    $('exportReportLogs').addEventListener('click', exportReport);
    $('collectMine').addEventListener('click', () => collectGroups('mine'));
    $('searchGroups').addEventListener('click', () => collectGroups('discovery'));
    $('stopGroups').addEventListener('click', stopGroupCollection);
    $('inspectTypes').addEventListener('click', inspectTypes);
    $('applyGroupFilters').addEventListener('click', applyGroupFilters);
    $('selectFiltered').addEventListener('click', selectFiltered);
    $('selectAllGroups').addEventListener('click', () => selectMany(state.groups));
    $('clearAllGroups').addEventListener('click', clearSelection);
    $('useSelectedGroups').addEventListener('click', useSelectedGroups);
    $('saveManualUrls').addEventListener('click', saveManualUrls);
    $('groupResults').addEventListener('change', groupSelectionChanged);
    $('discoveryResults').addEventListener('change', groupSelectionChanged);
    $('cookieFile').addEventListener('change', readCookieFile);
    $('saveCookies').addEventListener('click', () => saveCookiePayload(false));
    $('applyCookies').addEventListener('click', () => saveCookiePayload(true));
    $('refreshCookies').addEventListener('click', refreshCookies);
    $('downloadTxt').addEventListener('click', () => downloadLog('txt'));
    $('downloadJsonl').addEventListener('click', () => downloadLog('jsonl'));
    $('openLogs').addEventListener('click', openLogs);
    $('refreshLogs').addEventListener('click', refreshLogs);
    $('saveSettings').addEventListener('click', saveSettings);
    $('copyPix').addEventListener('click', copyPix);
    $('saleLocation').addEventListener('input', suggestCities);
  }

  async function refresh(initial = false) {
    if (refreshing) return;
    refreshing = true;
    try {
      const result = unwrap(await invoke('get_state'));
      state.settings = result.settings || state.settings;
      state.groups = result.groups || [];
      state.discovery = result.discovery || [];
      state.queue = result.queue || state.queue;
      state.browser = result.browser || state.browser;
      state.cookies = result.cookies || state.cookies;
      state.groupScan = result.group_scan || state.groupScan;
      if (initial || !state.dirty) {
        state.draft = result.draft || state.draft;
        populateDraft();
      }
      renderConnection();
      renderQueue();
      renderGroupScan();
      if (state.currentView === 'groups') renderGroups();
      if (state.currentView === 'cookies' && result.cookies) renderCookieSummary(result.cookies);
    } catch (error) {
      if (initial) status('browserOperation', error.message, 'error');
    } finally {
      refreshing = false;
    }
  }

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
    state.selected = new Set(draft.selected_group_urls || []);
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
    clearTimeout(saveTimer);
    saveTimer = setTimeout(persistDraft, 450);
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
      state.dirty = false;
    } catch (error) { status('browserOperation', error.message, 'error'); }
  }
  function scheduleSettingsSave() {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(saveSettings, 500);
  }
  async function saveSettings() {
    try {
      const result = unwrap(await invoke('save_settings', {
        delay_min: Number($('delayMin').value), delay_max: Number($('delayMax').value),
        include_media: $('includeMedia').checked, background: $('settingsBackground').checked,
        cdp_url: $('cdpUrl').value, cdp_port: Number($('cdpPort').value),
        profile_dir: $('profileDir').value, chrome_path: $('chromePath').value,
      }));
      state.settings = result.settings;
      $('settingsDelayMin').value = result.settings.delay_min;
      $('settingsDelayMax').value = result.settings.delay_max;
      status('settingsStatus', 'Configurações salvas.', 'success');
    } catch (error) { status('settingsStatus', error.message, 'error'); }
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
    return [...new Set([...state.selected, ...manual])];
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

  function listingPayload() { return listingForSave(); }
  function entriesForQueue() {
    const mode = $('postMode').value;
    let urls = selectedUrls();
    if (mode === 'marketplace') urls = ['https://www.facebook.com/marketplace/create/item/'];
    if (!urls.length) throw new Error('Selecione ao menos um grupo.');
    let variations = variationsForSave();
    if (!$('includeMedia').checked) variations = variations.map(item => ({ ...item, photos: [], video: null }));
    if (mode === 'marketplace') variations = variations.filter(item => (item.photos || []).length > 0);
    if (!variations.length) throw new Error(mode === 'marketplace' ? 'Adicione ao menos uma foto para o Marketplace.' : 'Escreva pelo menos uma mensagem.');
    let previous = -1;
    return urls.map(url => {
      let index = Math.floor(Math.random() * variations.length);
      if (variations.length > 1 && previous >= 0 && index === previous) index = (index + 1) % variations.length;
      previous = index;
      const variation = variations[index];
      return { group_url: url, mode, message: variation.text, photos: variation.photos || [], video: variation.video || null, listing: listingPayload() };
    });
  }
  async function runQueue(replace) {
    try {
      const entries = entriesForQueue();
      const payload = { entries, delay_min: Number($('delayMin').value), delay_max: Number($('delayMax').value), replace };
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
    if (!items.some(item => item.status === 'queued')) {
      toast('Não há envios pendentes. Resultados incertos não são reenviados automaticamente.', 'error');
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
  function renderQueue() {
    const queue = state.queue || { items: [], counts: {} };
    const counts = queue.counts || {};
    $('queueStats').innerHTML = `<span>${counts.total || 0} total</span><span class="success">${counts.sucesso || 0} sucesso</span><span class="failure">${counts.falha || 0} falha</span><span class="uncertain">${counts.incerto || 0} incerto</span>`;
    $('queueState').textContent = queue.running || queue.working ? 'Em execução' : queue.interrupted ? 'Interrompida' : 'Pronto';
    $('queueRunLabel').textContent = queue.run_id ? `Execução ${String(queue.run_id).slice(0, 8)}` : 'Nenhuma execução';
    $('stopQueue').classList.toggle('hidden', !(queue.running || queue.working));
    $('startQueue').disabled = !!(queue.running || queue.working);
    $('addToQueue').disabled = !!(queue.running || queue.working);
    const container = $('queueItems'); container.replaceChildren();
    if (!queue.items?.length) { container.innerHTML = '<p class="empty">Os envios aparecerão aqui.</p>'; return; }
    queue.items.slice().reverse().forEach(item => {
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

  async function collectGroups(target) {
    try {
      const result = unwrap(await invoke('start_group_collection', target, $('groupQuery').value, Number($('groupLimit').value || 0)));
      state.groupScan = result.state; renderGroupScan();
      toast(target === 'mine' ? 'Busca dos seus grupos iniciada.' : 'Busca no Facebook iniciada.', 'success');
    } catch (error) { toast(error.message, 'error'); }
  }
  async function stopGroupCollection() {
    try { const result = unwrap(await invoke('stop_group_collection')); state.groupScan = result.state; renderGroupScan(); }
    catch (error) { toast(error.message, 'error'); }
  }
  function renderGroupScan() {
    const scan = state.groupScan || {};
    $('groupScanBadge').textContent = scan.running || scan.working ? 'Lendo…' : 'Pronto';
    $('groupScanStatus').textContent = scan.error ? scan.error : scan.message || 'Os resultados parciais ficam salvos se você parar a leitura.';
    $('stopGroups').disabled = !(scan.running || scan.working);
  }
  async function inspectTypes() {
    try { const result = unwrap(await invoke('start_group_type_inspection', state.filteredGroups.length ? state.filteredGroups : state.groups)); state.groupScan = result.state; renderGroupScan(); }
    catch (error) { toast(error.message, 'error'); }
  }
  function groupCriteria() {
    return { keyword: $('groupKeyword').value, match: $('groupMatch').value, min_members: $('groupMinMembers').value, postable_only: $('groupPostable').checked, type_filter: $('groupTypeFilter').value, sort: $('groupSort').value };
  }
  async function applyGroupFilters() {
    try {
      const result = unwrap(await invoke('filter_groups', state.groups, groupCriteria()));
      state.filteredGroups = result.items; state.filtersApplied = true; renderGroupRows($('groupResults'), result.items);
    } catch (error) { toast(error.message, 'error'); }
  }
  function renderGroups() {
    const visibleGroups = state.filtersApplied ? state.filteredGroups : state.groups;
    renderGroupRows($('groupResults'), visibleGroups);
    renderGroupRows($('discoveryResults'), state.discovery);
    $('groupCount').textContent = `${state.groups.length} grupos`;
    $('discoveryWrap').classList.toggle('hidden', !state.discovery.length);
  }
  function renderGroupRows(tbody, items) {
    tbody.replaceChildren();
    if (!items.length) { tbody.innerHTML = '<tr><td colspan="6" class="empty">Nenhum grupo encontrado.</td></tr>'; return; }
    items.forEach(group => {
      const row = document.createElement('tr');
      const checked = state.selected.has(group.url) ? 'checked' : '';
      row.innerHTML = `<td><input type="checkbox" data-group-url="${escapeHtml(group.url)}" ${checked} aria-label="Selecionar ${escapeHtml(group.name || group.url)}"></td><td><strong>${escapeHtml(group.name || 'Grupo sem nome')}</strong><br><span class="muted">${escapeHtml(group.url)}</span></td><td>${escapeHtml(group.type || 'não verificado')}</td><td>${group.members == null ? '—' : escapeHtml(group.members.toLocaleString('pt-BR'))}</td><td>${group.postableNow == null ? '—' : group.postableNow ? 'Sim' : 'Não'}</td><td><a href="${escapeHtml(group.url)}" target="_blank" rel="noopener">Abrir</a></td>`;
      tbody.append(row);
    });
  }
  function groupSelectionChanged(event) {
    const input = event.target.closest('[data-group-url]'); if (!input) return;
    if (input.checked) state.selected.add(input.dataset.groupUrl); else state.selected.delete(input.dataset.groupUrl);
    updateSelectedSummary(); scheduleSave();
  }
  function selectMany(items) { items.forEach(item => state.selected.add(item.url)); renderGroups(); updateSelectedSummary(); scheduleSave(); }
  function selectFiltered() { selectMany(state.filtersApplied ? state.filteredGroups : state.groups); }
  function clearSelection() { state.selected.clear(); $('manualUrls').value = ''; renderGroups(); updateSelectedSummary(); scheduleSave(); }
  async function useSelectedGroups() {
    await persistDraft(); switchView('publish'); toast(`${selectedUrls().length} destino(s) pronto(s) para a fila.`, 'success');
  }
  async function saveManualUrls() {
    const urls = $('manualUrls').value.split('\n').map(value => value.trim()).filter(Boolean);
    state.selected = new Set([...state.selected, ...urls]);
    $('manualUrls').value = '';
    updateSelectedSummary(); await persistDraft(); toast('Links adicionados.', 'success');
  }

  function readCookieFile(event) {
    const file = event.target.files[0]; if (!file) return;
    const reader = new FileReader();
    reader.onload = () => { $('cookieJson').value = String(reader.result || ''); status('cookieStatus', `Arquivo ${file.name} carregado. Revise e clique em Aplicar / Salvar.`); };
    reader.onerror = () => status('cookieStatus', 'Não foi possível ler o arquivo JSON.', 'error');
    reader.readAsText(file);
  }
  async function saveCookiePayload(apply) {
    try {
      const result = unwrap(await invoke(apply ? 'apply_cookies' : 'save_cookies', $('cookieJson').value));
      const message = apply ? (result.applied ? `${result.count} cookie(s) aplicados ao Chromium. Recarregue o Facebook.` : 'Cookies salvos. Conecte o Chromium para aplicá-los.') : `${result.summary.count} cookie(s) salvos.`;
      status('cookieStatus', message, 'success'); toast(message, 'success'); await refreshCookies();
    } catch (error) { status('cookieStatus', error.message, 'error'); }
  }
  async function refreshCookies() {
    try { const result = unwrap(await invoke('get_cookies')); state.cookies = result.summary; renderCookieSummary(result.summary); }
    catch (error) { status('cookieStatus', error.message, 'error'); }
  }
  function renderCookieSummary(summary) {
    $('cookieSummary').innerHTML = `<span>${summary.count || 0} cookies</span><span>${summary.session || 0} de sessão</span><span>${escapeHtml((summary.domains || []).join(', ') || 'nenhum domínio')}</span>`;
  }

  async function refreshLogs() {
    try {
      const result = unwrap(await invoke('get_log_entries', 100)); state.logs = result.items || [];
      $('logCount').textContent = `${state.logs.length} eventos`;
      $('logPaths').textContent = `TXT: ${result.txt} · JSONL: ${result.jsonl}`;
      const tbody = $('logEntries'); tbody.replaceChildren();
      if (!state.logs.length) { tbody.innerHTML = '<tr><td colspan="6" class="empty">Nenhum envio registrado ainda.</td></tr>'; return; }
      state.logs.slice().reverse().forEach(entry => {
        const row = document.createElement('tr');
        const modal = entry.modal || {};
        row.innerHTML = `<td>${escapeHtml(formatDate(entry.ts))}</td><td>${escapeHtml(entry.event || '')}</td><td>${escapeHtml(entry.grupo_url || entry.url || '—')}</td><td>${escapeHtml(entry.strategy || '—')}</td><td>${escapeHtml(entry.reason || entry.error || entry.status || '—')}</td><td>${escapeHtml(`open=${modal.open} · count=${modal.count}`)}</td>`;
        tbody.append(row);
      });
    } catch (error) { toast(error.message, 'error'); }
  }
  async function downloadLog(format) {
    try { const result = unwrap(await invoke('download_log', format)); toast(`Log salvo em ${result.path}`, 'success'); }
    catch (error) { toast(error.message, 'error'); }
  }
  async function openLogs() { try { unwrap(await invoke('open_log_folder')); } catch (error) { toast(error.message, 'error'); } }
  async function exportReport() { try { const result = unwrap(await invoke('export_report')); toast(`Relatório salvo em ${result.path}`, 'success'); } catch (error) { toast(error.message, 'error'); } }

  function suggestCities() {
    clearTimeout(cityTimer);
    cityTimer = setTimeout(async () => {
      try {
        const result = unwrap(await invoke('get_city_suggestions', $('saleLocation').value));
        const list = $('citySuggestions'); list.replaceChildren();
        result.items.forEach(city => { const option = document.createElement('option'); option.value = city.facebook; option.label = city.label; list.append(option); });
      } catch (_) { /* suggestions are optional; final validation remains strict */ }
    }, 250);
  }
  async function copyPix() {
    const value = '11913028882';
    try { await navigator.clipboard.writeText(value); toast('Chave PIX copiada.', 'success'); }
    catch (_) { const area = document.createElement('textarea'); area.value = value; document.body.append(area); area.select(); document.execCommand('copy'); area.remove(); toast('Chave PIX copiada.', 'success'); }
  }

  async function init() {
    bindEvents();
    toggleConnectionFields(); toggleMode();
    $('settingsDelayMin').value = 45; $('settingsDelayMax').value = 105;
    await refresh(true);
    setInterval(() => refresh(false), 2500);
  }
  document.addEventListener('DOMContentLoaded', init);
})();
