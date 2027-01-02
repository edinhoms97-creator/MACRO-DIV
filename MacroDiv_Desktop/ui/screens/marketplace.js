/* Dedicated Marketplace / group-sale item screen. Common posts stay in publish.js. */
(() => {
  'use strict';
  const UI = window.MacroDivUI;
  const { state, $, invoke, unwrap, escapeHtml, toast, status } = UI;
  const on = (id, event, fn) => { const element = $(id); if (element) element.addEventListener(event, fn); };
  let slots = [];
  let saveTimer = null;

  // Facebook renders the condition list top-to-bottom in this exact order;
  // the backend uses the same positional map when the listbox is virtualised.
  const CONDITIONS = [
    ['new', 'Novo'], ['like_new', 'Usado — estado de novo'],
    ['good', 'Usado — em boas condições'], ['fair', 'Usado — em condições razoáveis'],
  ];
  const MIME_BY_EXTENSION = { png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', webp: 'image/webp' };

  function blankSlot() {
    return {
      titulo: '', preco: '', condicao: 'good', categoria: 'Diversos', descricao: '',
      disponibilidade: 'Anunciar como item único', localizacao: '', fotos: [],
      encontro_publico: false, retirada: false, entrega: false,
      rotulo_ia: false, promover_apos_publicar: false, grupos_extra: [],
    };
  }
  function conditionCode(value) {
    const raw = String(value || 'good').trim();
    if (CONDITIONS.some(([code]) => code === raw)) return raw;
    const normalized = raw.toLowerCase();
    if (normalized === 'novo' || normalized === 'new') return 'new';
    if (normalized.includes('como novo') || normalized.includes('estado de novo') || normalized.includes('like new')) return 'like_new';
    if (normalized.includes('razo') || normalized.includes('fair')) return 'fair';
    return 'good';
  }
  function normalizeSlot(raw) {
    const item = { ...blankSlot(), ...(raw && typeof raw === 'object' ? raw : {}) };
    item.condicao = conditionCode(item.condicao);
    item.fotos = Array.isArray(item.fotos) ? item.fotos.slice() : (Array.isArray(item.photos) ? item.photos.slice() : []);
    item.grupos_extra = Array.isArray(item.grupos_extra) ? item.grupos_extra.slice(0, 20) : [];
    return item;
  }
  function photoName(photo) {
    if (typeof photo === 'string') return photo.split(/[\\/]/).pop() || photo;
    return photo?.name || photo?.id || 'Foto';
  }
  function photoKind(photo) {
    return typeof photo === 'object' && photo?.kind === 'video' ? 'video' : 'image';
  }
  function markDirty() {
    state.marketplaceDirty = true;
  }
  function scheduleSave() {
    markDirty();
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => { void saveDraft(); }, 450);
  }

  function legacyMarketplaceDraft() {
    const legacy = state.draft || {};
    const listing = legacy.listing && typeof legacy.listing === 'object' ? legacy.listing : {};
    const variations = Array.isArray(legacy.variations) && legacy.variations.length ? legacy.variations : [{ text: legacy.message || '', photos: legacy.photos || [], video: null }];
    const meetingPreferences = listing.preferences || {};
    const items = variations.slice(0, 6).map(variation => ({
      titulo: listing.title || '', preco: listing.price || '', condicao: listing.condition || 'good',
      categoria: listing.category || 'Diversos', descricao: variation.text || variation.message || '',
      disponibilidade: 'Anunciar como item único', localizacao: listing.location || '',
      fotos: Array.isArray(variation.photos) ? variation.photos : (Array.isArray(variation.media) ? variation.media : []),
      encontro_publico: meetingPreferences.public === true,
      retirada: meetingPreferences.pickup === true,
      entrega: meetingPreferences.delivery === true,
      rotulo_ia: false, promover_apos_publicar: false, grupos_extra: [],
    }));
    return {
      mode: legacy.mode === 'sale' ? 'sale' : 'marketplace', quantity: Math.max(1, Math.min(6, items.length)),
      rotation: 'sequential', interval_min: 45, interval_max: 105,
      items, group_urls: legacy.mode === 'sale' ? (legacy.selected_group_urls || []) : [],
    };
  }
  function selectedGroupUrls() {
    // While the sale tab is opened for the first time, use its own saved
    // selection. Once the user changes Meus grupos, that live selection wins.
    const mode = $('marketplace-mode')?.value || state.marketplaceDraft?.mode || 'marketplace';
    if (mode === 'sale' && state.marketplaceDraft?.mode === 'sale' && !state.groupSelectionTouched && Array.isArray(state.marketplaceDraft?.group_urls)) {
      return [...new Set(state.marketplaceDraft.group_urls.map(UI.canonicalGroupUrl).filter(Boolean))];
    }
    return [...new Set([...(state.selected || [])].map(UI.canonicalGroupUrl).filter(Boolean))];
  }
  function populateDraft() {
    let draft = state.marketplaceDraft || {};
    if ((!Array.isArray(draft.items) || !draft.items.length) && (state.draft?.mode === 'sale' || state.draft?.mode === 'marketplace')) {
      draft = legacyMarketplaceDraft();
      state.marketplaceDraft = draft;
    }
    const items = Array.isArray(draft.items) ? draft.items.slice(0, 6).map(normalizeSlot) : [];
    slots = items.length ? items : [blankSlot()];
    if (draft.mode === 'sale' && !state.groupSelectionTouched && !(state.selected || new Set()).size) {
      state.marketplaceDraft = { ...draft, group_urls: [] };
      draft = state.marketplaceDraft;
    }
    if ($('marketplace-mode')) $('marketplace-mode').value = draft.mode === 'sale' ? 'sale' : 'marketplace';
    if ($('marketplace-quantity')) $('marketplace-quantity').value = String(Math.max(1, Math.min(6, Number(draft.quantity) || 1)));
    if ($('marketplace-rotation')) $('marketplace-rotation').value = ['sequential', 'random', 'off'].includes(draft.rotation) ? draft.rotation : 'sequential';
    if ($('marketplace-interval-min')) $('marketplace-interval-min').value = String(intervalOr(draft.interval_min, 45));
    if ($('marketplace-interval-max')) $('marketplace-interval-max').value = String(intervalOr(draft.interval_max, 105));
    renderSlots(); toggleMode(); renderGroupSummary(); renderOperation();
    state.marketplaceDirty = false;
  }

  function optionsFor(condition) {
    return CONDITIONS.map(([code, label]) => `<option value="${code}"${code === condition ? ' selected' : ''}>${escapeHtml(label)}</option>`).join('');
  }
  function photosMarkup(slot, index) {
    if (!slot.fotos.length) return '<span class="helper-text">Nenhuma foto selecionada.</span>';
    return slot.fotos.map((photo, photoIndex) => {
      const name = photoName(photo);
      return `<span class="media-chip"><span class="media-chip-name" title="${escapeHtml(name)}">${photoKind(photo) === 'video' ? 'Vídeo' : 'Foto'}: ${escapeHtml(name)}</span> <button type="button" class="btn btn--danger-subtle btn--sm" data-action="remove-photo" data-slot="${index}" data-photo="${photoIndex}" aria-label="Remover ${escapeHtml(name)}">Remover</button></span>`;
    }).join('');
  }
  function slotMarkup(slot, index) {
    const number = index + 1;
    return `<article class="card marketplace-slot" data-slot-card="${index}">
      <div class="card-header card-header--between"><h3 class="card-title">Anúncio ${number}</h3><span class="badge badge--neutral">Slot ${number}</span></div>
      <div class="form-grid">
        <label class="field wide">Título <input class="input" data-slot="${index}" data-field="titulo" maxlength="100" value="${escapeHtml(slot.titulo)}" placeholder="Título do item" /></label>
        <label class="field">Preço <input class="input" data-slot="${index}" data-field="preco" inputmode="decimal" value="${escapeHtml(slot.preco)}" placeholder="Valor do item" /></label>
        <label class="field">Condição <select class="input select" data-slot="${index}" data-field="condicao">${optionsFor(slot.condicao)}</select></label>
        <label class="field wide">Categoria <input class="input" data-slot="${index}" data-field="categoria" value="${escapeHtml(slot.categoria)}" placeholder="Categoria do item" /></label>
        <label class="field wide">Descrição (opcional) <textarea class="textarea" data-slot="${index}" data-field="descricao" rows="3" placeholder="Detalhes do item (opcional)">${escapeHtml(slot.descricao)}</textarea></label>
        <label class="field">Disponibilidade <input class="input" data-slot="${index}" data-field="disponibilidade" value="${escapeHtml(slot.disponibilidade)}" placeholder="Anunciar como item único" /></label>
        <label class="field">Localização <input class="input" data-slot="${index}" data-field="localizacao" value="${escapeHtml(slot.localizacao)}" placeholder="Cidade e UF" /></label>
      </div>
      <div class="field">
        <span class="field-label">Fotos — mantenha a ordem desejada</span>
        <input type="file" data-action="slot-files" data-slot="${index}" accept="image/png,image/jpeg,image/webp,.png,.jpg,.jpeg,.webp" multiple hidden />
        <div class="batch-actions"><button type="button" class="btn btn--secondary btn--sm" data-action="choose-photos" data-slot="${index}">Selecionar fotos</button>${slot.fotos.length ? `<button type="button" class="btn btn--danger-subtle btn--sm" data-action="clear-photos" data-slot="${index}">Remover todas as fotos</button>` : ''}</div>
        <div class="media-preview" data-photos="${index}">${photosMarkup(slot, index)}</div>
      </div>
      <fieldset class="preferences"><legend>Preferências de encontro</legend><div class="preferences-options">
        <label><input type="checkbox" data-slot="${index}" data-field="encontro_publico"${slot.encontro_publico ? ' checked' : ''} /> Encontro público</label>
        <label><input type="checkbox" data-slot="${index}" data-field="retirada"${slot.retirada ? ' checked' : ''} /> Retirada</label>
        <label><input type="checkbox" data-slot="${index}" data-field="entrega"${slot.entrega ? ' checked' : ''} /> Entrega</label>
      </div></fieldset>
    </article>`;
  }
  function renderSlots() {
    const container = $('marketplace-slots');
    if (!container) return;
    container.innerHTML = slots.map(slotMarkup).join('');
    if ($('marketplace-remove-slot')) $('marketplace-remove-slot').disabled = slots.length <= 1;
    if ($('marketplace-add-slot')) $('marketplace-add-slot').disabled = slots.length >= 6;
  }

  function toggleMode() {
    const mode = $('marketplace-mode')?.value || 'marketplace';
    const sale = mode === 'sale';
    $('marketplace-group-card')?.classList.toggle('hidden', !sale);
    $('card-sale-queue')?.classList.toggle('hidden', !sale);
    $('marketplace-quantity-field')?.classList.toggle('hidden', sale);
    $('marketplace-rotation-field')?.classList.toggle('hidden', sale);
    if ($('marketplace-slots-title')) $('marketplace-slots-title').textContent = sale ? 'Item para venda nos grupos' : 'Anúncios e slots';
    if ($('marketplace-mode-hint')) $('marketplace-mode-hint').textContent = sale
      ? 'Somente os links selecionados em Meus grupos serão abertos. Grupos sem classificados serão registrados como group_sale_unsupported.'
      : 'O destino é somente facebook.com/marketplace/create/item/. Links de grupos não serão usados.';
    renderGroupSummary();
  }
  function renderGroupSummary() {
    const element = $('marketplace-selected-groups');
    if (!element) return;
    const urls = selectedGroupUrls();
    element.textContent = urls.length ? `${urls.length} grupo(s) selecionado(s) em Meus grupos.` : 'Nenhum grupo selecionado. Use Meus grupos antes de iniciar.';
  }

  function slotPayload(slot) {
    return {
      titulo: slot.titulo, preco: slot.preco, condicao: slot.condicao,
      categoria: slot.categoria, descricao: slot.descricao,
      disponibilidade: slot.disponibilidade, localizacao: slot.localizacao,
      fotos: slot.fotos, encontro_publico: !!slot.encontro_publico,
      retirada: !!slot.retirada, entrega: !!slot.entrega,
      rotulo_ia: !!slot.rotulo_ia, promover_apos_publicar: false,
      grupos_extra: slot.grupos_extra || [],
    };
  }
  function intervalOr(raw, fallback) {
    if (raw === undefined || raw === null || String(raw).trim() === '') return fallback;
    const value = Number(raw);
    return Number.isFinite(value) ? value : fallback;
  }
  function intervalValue(id, fallback) {
    return intervalOr($(id)?.value, fallback);
  }
  function payload() {
    const mode = $('marketplace-mode')?.value || 'marketplace';
    return {
      mode, quantity: Number($('marketplace-quantity')?.value || 1),
      rotation: $('marketplace-rotation')?.value || 'sequential',
      interval_min: intervalValue('marketplace-interval-min', 45),
      interval_max: intervalValue('marketplace-interval-max', 105),
      items: slots.map(slotPayload),
      group_urls: mode === 'sale' ? selectedGroupUrls() : [],
    };
  }
  function validate(data) {
    if (!data.items.length || data.items.length > 6) throw new Error('Configure de 1 a 6 slots.');
    if (data.mode === 'marketplace' && (!Number.isInteger(data.quantity) || data.quantity < 1 || data.quantity > 6)) throw new Error('O lote deve ter de 1 a 6 anúncios.');
    data.items.forEach((item, index) => {
      if (!String(item.titulo || '').trim()) throw new Error(`Informe o título do slot ${index + 1}.`);
      if (!String(item.preco || '').trim()) throw new Error(`Informe o preço do slot ${index + 1}.`);
      if (UI.sanitizePrice && !String(UI.sanitizePrice(item.preco) || '').trim()) throw new Error(`Preço inválido no slot ${index + 1}. Use, por exemplo, 32 ou 1.234,56.`);
      if (!String(item.localizacao || '').trim()) throw new Error(`Informe a localização do slot ${index + 1}.`);
      if (!String(item.disponibilidade || '').trim()) throw new Error(`Informe a disponibilidade do slot ${index + 1}.`);
      if (!item.fotos.length) throw new Error(`Selecione ao menos uma foto no slot ${index + 1}.`);
      if (data.mode === 'marketplace' && !String(item.categoria || '').trim()) throw new Error(`Informe a categoria do slot ${index + 1}.`);
    });
    if (data.mode === 'sale' && !data.group_urls.length) throw new Error('Selecione ao menos um grupo em Meus grupos.');
    const min = Number(data.interval_min), max = Number(data.interval_max);
    if (!Number.isFinite(min) || !Number.isFinite(max) || min < 0 || max < 0) throw new Error('Informe intervalos válidos em segundos.');
    if (min > max) throw new Error('O intervalo mínimo não pode ser maior que o máximo.');
  }

  async function saveDraft() {
    try {
      const result = unwrap(await invoke('save_marketplace_draft', payload()));
      state.marketplaceDraft = result.draft;
      state.marketplaceDirty = false;
      return result;
    } catch (error) {
      status('marketplace-status', error.message, 'error');
      return null;
    }
  }

  function readDataUrl(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.onerror = () => reject(reader.error || new Error('Falha ao ler a imagem.'));
      reader.onabort = () => reject(new Error('Leitura cancelada.'));
      reader.readAsDataURL(file);
    });
  }
  function mediaMime(file) {
    const extension = String(file.name || '').split('.').pop().toLowerCase();
    const reported = String(file.type || '').toLowerCase();
    return ['image/png', 'image/jpeg', 'image/webp'].includes(reported) ? reported : (MIME_BY_EXTENSION[extension] || reported);
  }
  async function savePhoto(file) {
    const mime = mediaMime(file);
    if (!['image/png', 'image/jpeg', 'image/webp'].includes(mime)) throw new Error(`Formato não aceito: ${file.name}. Use PNG, JPG ou WEBP.`);
    if (file.size > 10 * 1024 * 1024) throw new Error(`A imagem ${file.name} deve ter até 10 MB.`);
    const data = await readDataUrl(file), encoded = String(data).split(',', 2)[1] || '';
    const result = unwrap(await invoke('save_media', `data:${mime};base64,${encoded}`, file.name));
    return result.media;
  }
  async function handleSlotFiles(index, files) {
    if (!files.length || !slots[index]) return;
    try {
      if (files.length > 10) throw new Error('Use até 10 fotos por anúncio.');
      if (files.reduce((sum, file) => sum + file.size, 0) > 30 * 1024 * 1024) throw new Error('As fotos devem totalizar no máximo 30 MB.');
      const saved = [];
      for (const file of files) saved.push(await savePhoto(file));
      // set_input_files receives this array in the same order in Python.
      slots[index].fotos = saved;
      renderSlots(); scheduleSave();
      toast('Fotos salvas na ordem selecionada.', 'success');
    } catch (error) { toast(error.message, 'error'); }
  }
  function removePhoto(slotIndex, photoIndex) {
    const slot = slots[slotIndex], index = Number(photoIndex);
    if (!slot || !Number.isInteger(index) || index < 0 || index >= slot.fotos.length) return;
    slot.fotos.splice(index, 1);
    renderSlots(); scheduleSave();
    toast('Foto removida do anexo. O arquivo da biblioteca foi preservado.', 'success');
  }
  function clearSlotPhotos(slotIndex) {
    if (!slots[slotIndex]) return;
    slots[slotIndex].fotos = [];
    renderSlots(); scheduleSave();
    toast('Todas as fotos foram removidas deste anexo.', 'success');
  }
  function addSlot() {
    if (slots.length >= 6) return toast('Use no máximo 6 slots.', 'error');
    slots.push(blankSlot()); renderSlots(); scheduleSave();
  }
  function removeLastSlot() {
    if (slots.length <= 1) return toast('Mantenha ao menos um slot.', 'error');
    slots.pop(); renderSlots(); scheduleSave();
  }

  function clearResidualStatus() {
    // Residual banners/errors from the previous execution must not be shown
    // when a new run starts.
    status('marketplace-status', '', '');
    if ($('marketplaceBundleStatus')) $('marketplaceBundleStatus').textContent = '';
    const results = $('marketplace-results');
    if (results) results.innerHTML = '';
    if ($('toast')) $('toast').className = 'toast desktop-toast';
  }
  async function start(continueBatch = false) {
    const operation = state.marketplaceOperation;
    if (operation?.running) return toast('Aguarde o fluxo atual terminar.', 'error');
    clearResidualStatus();
    try {
      const data = payload(); validate(data);
      if (data.mode === 'sale') {
        // Only the groups selected on screen are valid destinations: never
        // reuse the list of the previous modality/run.
        const current = [...new Set([...(state.selected || [])].map(UI.canonicalGroupUrl).filter(Boolean))];
        const foreign = (data.group_urls || []).filter(url => !current.includes(url));
        if (foreign.length) {
          throw new Error('A seleção de grupos mudou. Abra Meus grupos, marque os grupos atuais e clique em “Usar selecionados na publicação”.');
        }
      }
      const method = continueBatch ? 'continue_marketplace_flow' : 'start_marketplace_flow';
      const result = unwrap(await invoke(method, data));
      state.marketplaceOperation = result.operation;
      status('marketplace-status', continueBatch ? 'Novo lote iniciado sem reiniciar o app.' : 'Fluxo de venda iniciado.', 'success');
      renderOperation(); await UI.refresh(false);
    } catch (error) { status('marketplace-status', error.message, 'error'); toast(error.message, 'error'); }
  }
  async function stop() {
    try {
      const result = unwrap(await invoke('stop_marketplace_flow'));
      state.marketplaceOperation = result.operation; renderOperation();
      toast('Parada solicitada; o resultado atual será preservado.');
    } catch (error) { toast(error.message, 'error'); }
  }
  function renderOperation(operation) {
    const current = operation || state.marketplaceOperation || { running: false, results: [] };
    state.marketplaceOperation = current;
    const running = !!current.running;
    if ($('marketplace-operation-state')) $('marketplace-operation-state').textContent = current.message || (running ? 'Fluxo em execução.' : 'Pronto para um novo lote.');
    if ($('marketplace-operation-badge')) {
      $('marketplace-operation-badge').textContent = running ? 'Em execução' : 'Pronto';
      $('marketplace-operation-badge').className = `badge badge--${running ? 'warning' : 'neutral'}`;
    }
    if ($('marketplace-start')) $('marketplace-start').disabled = running;
    if ($('marketplace-continue')) $('marketplace-continue').disabled = running;
    if ($('marketplace-stop')) $('marketplace-stop').disabled = !running;
    const container = $('marketplace-results');
    if (container) {
        const results = Array.isArray(current.results) ? current.results : [];
      const failed = results.filter(result => String(result.status || '') === 'falha');
      container.innerHTML = results.length
        ? results.map(result => `<div class="media-chip"><strong>${escapeHtml(result.status || '—')}</strong> · ${escapeHtml(result.reason || '—')} · ${escapeHtml(result.error || 'Sem erro informado')}</div>`).join('')
        : '<p class="helper-text">Os resultados aparecerão aqui e também em envios.jsonl / envios.txt.</p>';
      if (!current.running && !failed.length) status('marketplace-status', '', '');
    }
    if ($('marketplace-connection-status')) $('marketplace-connection-status').textContent = state.browser?.connected ? 'Chromium conectado. Revise os itens antes de iniciar.' : 'Conecte o Chromium em Publicações antes de iniciar.';
  }
  // ----- Fila atual do Grupo de vendas (Item) -------------------------------
  // Own queue (sale_queue.json): counts, filters, clear/requeue/clear-done
  // mirror the Publicações card and never touch the common queue.
  const SALE_QUEUE_FILTERS = { all: 'all', pending: 'queued', sent: 'sucesso', fail: 'falha' };
  function saleQueue() {
    return state.saleQueue || { items: [], counts: {}, visible_items: [], filters: 'all' };
  }
  function saleQueueLabel(status) {
    if (typeof UI.statusLabel === 'function') return UI.statusLabel(status);
    return String(status || '—');
  }
  function saleQueueReason(item) {
    const result = item.result && typeof item.result === 'object' ? item.result : {};
    return item.motivo || result.motivo || result.reason || result.error || item.reason || item.error || 'Aguardando execução.';
  }
  function renderSaleQueue() {
    const queue = saleQueue();
    const counts = queue.counts || {};
    const set = (id, value) => { const element = $(id); if (element) element.textContent = value; };
    set('sale-queue-total', counts.total || 0);
    set('sale-queue-success', counts.sucesso || 0);
    set('sale-queue-fail', counts.falha || 0);
    set('sale-queue-uncertain', counts.incerto || 0);
    const running = !!(queue.running || queue.working);
    if ($('saleQueueState')) $('saleQueueState').textContent = running ? 'Em execução' : 'Pronto';
    if ($('saleQueueRunLabel')) {
      $('saleQueueRunLabel').textContent = queue.run_id
        ? `Execução ${String(queue.run_id).slice(0, 8)}`
        : 'Nenhuma execução';
    }
    const hasFailed = (queue.items || []).some(item => item.status === 'falha');
    if ($('btn-sale-requeue')) $('btn-sale-requeue').disabled = running || !hasFailed;
    if ($('btn-sale-clear-queue')) $('btn-sale-clear-queue').disabled = running;
    if ($('btn-sale-clear-done')) $('btn-sale-clear-done').disabled = running || !counts.sucesso;
    const filter = queue.filters || 'all';

    const container = $('tbody-sale-queue');
    if (!container) return;
    const all = queue.items || [];
    const rows = Array.isArray(queue.visible_items)
      ? queue.visible_items
      : all.filter(item => filter === 'all' || item.status === filter);
    container.replaceChildren();
    if (!rows.length) {
      container.innerHTML = '<tr><td colspan="3" class="empty">Os envios de grupo aparecerão aqui.</td></tr>';
      return;
    }
    rows.slice().reverse().forEach(item => {
      const row = document.createElement('tr');
      const url = escapeHtml(item.group_url || item.url || '—');
      const label = escapeHtml(saleQueueLabel(item.status));
      const reason = escapeHtml(saleQueueReason(item));
      const tone = item.status === 'sucesso' ? 'success' : item.status === 'falha' ? 'danger' : 'warning';
      row.innerHTML = `<td class="mono-cell">${url}</td><td><span class="badge badge--${tone}">${label}</span></td><td class="text-secondary">${reason}</td>`;
      container.append(row);
    });
  }
  async function refreshSaleQueue(filters) {
    try {
      const result = unwrap(await invoke('get_sale_queue', filters || { status: saleQueue().filters || 'all' }));
      state.saleQueue = result.queue;
    } catch (_) {
      // Never let a missing sale queue RPC break the Marketplace screen.
      state.saleQueue = state.saleQueue || { items: [], counts: {}, visible_items: [], filters: 'all' };
    }
  }
  async function updateSaleQueueFilter(filter) {
    const status = SALE_QUEUE_FILTERS[filter] || 'all';
    try {
      await refreshSaleQueue({ status });
      renderSaleQueue();
    } catch (error) { toast(error.message, 'error'); }
  }
  async function clearSaleQueue() {
    try {
      const items = saleQueue().items || [];
      const uncertain = items.some(item => item.status === 'incerto' || item.status === 'running');
      const message = uncertain
        ? 'Limpar toda a fila de vendas, incluindo resultados incertos? Eles podem representar um clique já acionado.'
        : 'Limpar a fila de vendas e os destinos pendentes? Itens, contadores e histórico desta modalidade serão zerados.';
      if (!window.confirm(message)) return;
      if (uncertain && !window.confirm('Confirme novamente: deseja apagar os resultados incertos da fila de vendas?')) return;
      unwrap(await invoke('clear_sale_queue', uncertain, uncertain));
      // Zero the sale destinations of this modality: the queue, the pending
      // selection and the saved draft all start clean (common posts untouched).
      if (state.marketplaceDraft) {
        state.marketplaceDraft = { ...state.marketplaceDraft, group_urls: [] };
      }
      if ($('marketplace-mode')?.value === 'sale') {
        state.selected = new Set();
        state.groupSelectionTouched = true;
        UI.screens.groups?.render?.();
      }
      const saved = unwrap(await invoke('save_marketplace_draft', { ...payload(), group_urls: [] }));
      state.marketplaceDraft = { ...saved.draft, group_urls: [] };
      state.marketplaceDirty = false;
      await refreshSaleQueue();
      renderGroupSummary(); renderSaleQueue();
      toast('Fila de vendas limpa. Logs, cookies e configurações foram preservados.', 'success');
    } catch (error) { toast(error.message, 'error'); }
  }
  async function requeueSaleFailed() {
    try {
      const result = unwrap(await invoke('requeue_failed_sale_queue', true));
      state.saleQueue = result.queue;
      renderSaleQueue();
      toast(`${result.queue.requeued || 0} falha(s) sem clique reenfileirada(s). Itens incertos foram preservados.`, 'success');
    } catch (error) { toast(error.message, 'error'); }
  }
  async function clearSaleCompleted() {
    try {
      const result = unwrap(await invoke('clear_completed_sale_queue'));
      state.saleQueue = result.queue;
      renderSaleQueue();
      toast(`${result.queue.cleared || 0} sucesso(s) confirmado(s) removido(s); falhas e incertos foram preservados.`, 'success');
    } catch (error) { toast(error.message, 'error'); }
  }

  function refresh() {
    renderGroupSummary(); renderOperation(); renderSaleQueue();
    void refreshSaleQueue();
  }

  const JSON_TARGET_LABELS = { marketplace: 'Marketplace (Item)', sale: 'Grupo de vendas (Item)' };
  function jsonTarget() { return $('marketplace-json-target')?.value || 'all'; }
  async function exportJson() {
    try {
      const target = jsonTarget();
      const data = payload();
      if (target !== 'all' && data.mode !== target) {
        throw new Error(`Selecione o destino ${JSON_TARGET_LABELS[data.mode] || data.mode} ou mude o modo de venda para exportar.`);
      }
      const saved = unwrap(await invoke('save_marketplace_draft', data));
      state.marketplaceDraft = saved.draft;
      state.marketplaceDirty = false;
      const result = unwrap(await invoke('download_marketplace_messages', true));
      $('marketplaceBundleStatus').textContent = `${result.items} anúncio(s) e fotos salvos em ${result.path}`;
      toast('JSON do Marketplace salvo localmente.', 'success');
    } catch (error) {
      $('marketplaceBundleStatus').textContent = error.message;
      toast(error.message, 'error');
    }
  }
  async function importJson(event) {
    const input = event.target, file = input.files && input.files[0];
    if (!file) return;
    try {
      if (file.size > 600 * 1024 * 1024) throw new Error('O arquivo é grande demais. Divida os anexos e tente novamente.');
      const payload = JSON.parse(await file.text());
      const result = unwrap(await invoke('import_marketplace_messages', payload, true));
      const target = jsonTarget();
      if (target !== 'all' && result.draft.mode !== target) {
        throw new Error(`Este JSON é de ${JSON_TARGET_LABELS[result.draft.mode] || result.draft.mode}; selecione o destino correspondente.`);
      }
      state.marketplaceDraft = result.draft;
      state.marketplaceDirty = false;
      populateDraft();
      $('marketplaceBundleStatus').textContent = `${result.imported} anúncio(s) carregados. Revise os slots antes de iniciar.`;
      toast('JSON do Marketplace carregado.', 'success');
    } catch (error) {
      $('marketplaceBundleStatus').textContent = `Não foi possível carregar o arquivo: ${error.message}`;
      toast(error.message, 'error');
    } finally { input.value = ''; }
  }

  function handleField(event) {
    const target = event.target, index = Number(target.dataset?.slot), field = target.dataset?.field;
    if (!Number.isInteger(index) || !slots[index] || !field || field === 'fotos') return;
    if (field === 'preco') {
      const cleaned = target.value.replace(/[^0-9.,]/g, '');
      if (cleaned !== target.value) target.value = cleaned;
      slots[index][field] = cleaned;
    } else {
      slots[index][field] = target.type === 'checkbox' ? target.checked : target.value;
    }
    scheduleSave();
  }
  function handleAction(event) {
    const target = event.target, action = target.dataset?.action, index = Number(target.dataset?.slot);
    if (!action) return;
    if (action === 'choose-photos') {
      const card = target.closest?.('[data-slot-card]');
      card?.querySelector?.('input[type="file"]')?.click();
    } else if (action === 'remove-photo') removePhoto(index, Number(target.dataset.photo));
    else if (action === 'clear-photos') clearSlotPhotos(index);
  }
  function handleFiles(event) {
    const target = event.target;
    if (target.dataset?.action !== 'slot-files') return;
    const files = [...(target.files || [])];
    target.value = '';
    void handleSlotFiles(Number(target.dataset.slot), files);
  }

  function bind() {
    on('marketplace-mode', 'change', () => {
      // The cached sale selection belongs to the previous modality.
      state.marketplaceDraft = { ...(state.marketplaceDraft || {}), mode: $('marketplace-mode')?.value === 'sale' ? 'sale' : 'marketplace', group_urls: [] };
      state.groupSelectionTouched = false;
      toggleMode(); scheduleSave();
    });
    on('marketplace-quantity', 'input', scheduleSave); on('marketplace-rotation', 'change', scheduleSave);
    on('marketplace-interval-min', 'input', scheduleSave); on('marketplace-interval-max', 'input', scheduleSave);
    on('marketplace-export-json', 'click', exportJson);
    on('marketplace-load-json', 'click', () => $('importMarketplaceMessages')?.click());
    on('importMarketplaceMessages', 'change', importJson);
    on('marketplace-add-slot', 'click', addSlot); on('marketplace-remove-slot', 'click', removeLastSlot);
    on('marketplace-start', 'click', () => start(false)); on('marketplace-continue', 'click', () => start(true)); on('marketplace-stop', 'click', stop);
    on('btn-sale-requeue', 'click', requeueSaleFailed);
    on('btn-sale-clear-queue', 'click', clearSaleQueue);
    on('btn-sale-clear-done', 'click', clearSaleCompleted);
    on('sale-queue-filter-tabs', 'click', event => {
      const button = event.target?.closest?.('[data-sqfilter]');
      if (!button) return;
      document.querySelectorAll?.('#sale-queue-filter-tabs [data-sqfilter]')?.forEach?.(other => other.classList?.toggle?.('is-active', other === button));
      void updateSaleQueueFilter(button.dataset.sqfilter);
    });
    const container = $('marketplace-slots');
    if (container) {
      container.addEventListener('input', handleField); container.addEventListener('change', handleField);
      container.addEventListener('change', handleFiles); container.addEventListener('click', handleAction);
    }
  }

  UI.screens.marketplace = {
    bind, populateDraft, renderSlots, toggleMode, refresh, renderOperation, renderGroupSummary,
    payload, validate, saveDraft, start, stop, addSlot, removeLastSlot, removePhoto, clearSlotPhotos,
    selectedGroupUrls, handleSlotFiles, exportJson, importJson,
    CONDITIONS, clearResidualStatus,
    renderSaleQueue, refreshSaleQueue, updateSaleQueueFilter,
    clearSaleQueue, requeueSaleFailed, clearSaleCompleted,
  };
})();
