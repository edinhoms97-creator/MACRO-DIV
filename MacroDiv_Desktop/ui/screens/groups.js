/* Group discovery/collection screen. DOM collection remains in macrodiv/page. */
(() => {
  'use strict';
  const UI = window.MacroDivUI;
  const { state, $, invoke, unwrap, escapeHtml, canonicalGroupUrl, toast } = UI;
  const persistDraft = (...args) => UI.screens.publish.persistDraft(...args);
  const updateSelectedSummary = (...args) => UI.screens.publish.updateSelectedSummary(...args);
  const scheduleSave = (...args) => UI.screens.publish.scheduleSave(...args);
  const refresh = (...args) => UI.refresh(...args);
  const on = (id, event, fn) => { const element = $(id); if (element) element.addEventListener(event, fn); };

  async function collectGroups(target) {
    try {
      const criteria = groupCriteria();
      const result = unwrap(await invoke('start_group_collection', target, $('input-search-fb-groups').value, Number($('select-group-limit').value || 0), criteria));
      state.filtersApplied = true; state.groupScan = result.state; renderGroupScan();
      toast(target === 'mine' ? 'Busca dos seus grupos iniciada.' : 'Busca no Facebook iniciada.', 'success');
    } catch (error) { toast(error.message, 'error'); }
  }
  async function stopGroupCollection() {
    try { const result = unwrap(await invoke('stop_group_collection')); state.groupScan = result.state; renderGroupScan(); }
    catch (error) { toast(error.message, 'error'); }
  }
  function renderGroupScan() {
    const scan = state.groupScan || {}, running = !!(scan.running || scan.working), pill = $('group-search-pill');
    pill.textContent = running ? 'Lendo…' : scan.error ? 'Erro' : 'Pronto para busca';
    pill.classList.toggle('badge--warning', running); pill.classList.toggle('badge--danger', !!scan.error); pill.classList.toggle('badge--success', !running && !scan.error);
    $('groupScanStatus').textContent = scan.error ? scan.error : scan.message || 'Os resultados parciais ficam salvos se você parar a leitura.';
    $('btn-stop-scan').disabled = !running;
  }
  async function inspectTypes() {
    try {
      const items = [...state.groups, ...state.discovery].filter((item, index, all) => {
        const url = canonicalGroupUrl(item.url);
        return url && all.findIndex(other => canonicalGroupUrl(other.url) === url) === index;
      });
      if (!items.length) throw new Error('Não há grupos válidos para verificar.');
      const result = unwrap(await invoke('start_group_type_inspection', items, groupCriteria()));
      state.groupScan = result.state; renderGroupScan();
      toast('Verificação de tipos iniciada.', 'success');
    } catch (error) { toast(error.message, 'error'); }
  }
  function groupCriteria() {
    const post = $('lib-filter-post-now').value || 'all';
    return {
      keyword: $('lib-filter-name').value, match: $('lib-filter-match').value, min_members: $('lib-filter-min-members').value,
      postable_only: post === 'yes', postable_filter: post,
      type_filter: $('lib-filter-type').value || 'all', sort: $('lib-filter-sort').value || 'relevance',
      privacy_filter: $('lib-filter-privacy').value || 'all',
    };
  }
  async function refreshFilters() {
    if (!state.filtersApplied) { state.filteredGroups = state.groups; state.filteredDiscovery = state.discovery; return; }
    const criteria = groupCriteria();
    const [mine, discovery] = await Promise.all([invoke('filter_groups', state.groups, criteria), invoke('filter_groups', state.discovery, criteria)]);
    state.filteredGroups = unwrap(mine).items; state.filteredDiscovery = unwrap(discovery).items;
  }
  async function applyGroupFilters() {
    try { state.filtersApplied = true; await refreshFilters(); renderGroups(); }
    catch (error) { toast(error.message, 'error'); }
  }
  function visibleGroups() { return state.filtersApplied ? state.filteredGroups : state.groups; }
  function visibleDiscovery() { return state.filtersApplied ? state.filteredDiscovery : state.discovery; }
  function renderGroups() {
    renderGroupRows($('tbody-library'), visibleGroups()); renderGroupRows($('tbody-search-results'), visibleDiscovery());
    $('groupCount').textContent = state.filtersApplied ? `${visibleGroups().length} de ${state.groups.length} grupos` : `${state.groups.length} grupos`;
    $('card-search-results').classList.toggle('hidden', !state.discovery.length);
    updateMaster('chk-lib-master', visibleGroups()); updateMaster('chk-results-master', visibleDiscovery());
  }
  function updateMaster(id, items) {
    const master = $(id); if (!master) return;
    master.checked = !!items.length && items.every(item => state.selected.has(canonicalGroupUrl(item.url)));
    master.indeterminate = !master.checked && items.some(item => state.selected.has(canonicalGroupUrl(item.url)));
  }
  function typeLabel(value) {
    return ({ sale: 'Vendas', discussion: 'Discussão', normal: 'Comum', unknown: 'Não verificado' })[value] || value || 'não verificado';
  }
  function renderGroupRows(tbody, items) {
    if (!tbody) return;
    const search = tbody.id === 'tbody-search-results';
    tbody.replaceChildren();
    if (!items.length) { tbody.innerHTML = `<tr><td colspan="${search ? 5 : 6}" class="empty">Nenhum grupo encontrado.</td></tr>`; return; }
    items.forEach(group => {
      const row = document.createElement('tr'), url = canonicalGroupUrl(group.url), displayUrl = url || String(group.url || '—');
      const valid = !!url, checked = valid && state.selected.has(url) ? 'checked' : '';
      const name = `<strong>${escapeHtml(group.name || 'Grupo sem nome')}</strong><br><span class="muted">${escapeHtml(displayUrl)}</span>`;
      const members = group.members == null ? '—' : escapeHtml(typeof group.members === 'number' ? group.members.toLocaleString('pt-BR') : group.members);
      const available = group.postableNow == null ? '—' : group.postableNow ? 'Sim' : 'Não';
      const checkbox = `<input type="checkbox" data-group-url="${escapeHtml(url)}" ${checked} ${valid ? '' : 'disabled'} aria-label="Selecionar ${escapeHtml(group.name || displayUrl)}">`;
      // O link fica visível e copiável (texto selecionável + "Copiar").
      const link = valid
        ? `<a class="group-link" href="${escapeHtml(url)}" target="_blank" rel="noopener">${escapeHtml(url)}</a><button type="button" class="btn btn--secondary btn--sm" data-copy-url="${escapeHtml(url)}">Copiar</button>`
        : '<span class="text-secondary">Link inválido</span>';
      if (search) row.innerHTML = `<td>${checkbox}</td><td>${name}</td><td>${members}</td><td><span class="badge badge--${group.postableNow ? 'success' : 'neutral'}">${available}</span></td><td>${link}</td>`;
      else row.innerHTML = `<td>${checkbox}</td><td>${name}</td><td>${escapeHtml(typeLabel(group.type))}</td><td>${members}</td><td>${available}</td><td>${link}</td>`;
      tbody.append(row);
    });
  }
  function selectedGroupLinks() {
    // Only canonical, valid group URLs currently marked in Meus grupos.
    return [...state.selected].map(canonicalGroupUrl).filter(Boolean);
  }
  async function copyLinks(urls, label) {
    const links = [...new Set((urls || []).map(canonicalGroupUrl).filter(Boolean))];
    if (!links.length) { toast('Marque ao menos um grupo para copiar os links.', 'error'); return 0; }
    const text = links.join('\n');
    let copied = false;
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(text);
        copied = true;
      }
    } catch (_) { copied = false; }
    if (!copied) {
      try {
        const area = document.createElement('textarea');
        area.value = text;
        area.setAttribute('readonly', 'readonly');
        document.body.append(area);
        area.select();
        copied = document.execCommand('copy');
        area.remove();
      } catch (_) { copied = false; }
    }
    const message = `${links.length} link${links.length === 1 ? '' : 's'} copiado${links.length === 1 ? '' : 's'}`;
    if (copied) toast(label ? `${message} (${label}).` : `${message}.`, 'success');
    else toast('Não foi possível copiar automaticamente. Selecione o link na tabela e use Ctrl+C.', 'error');
    return copied ? links.length : 0;
  }
  function copySelectedLinks() { return copyLinks(selectedGroupLinks(), ''); }
  function copyDiscoveryLinks() {
    // Discovery rows share the same selection set; copy only the marked ones.
    const marked = selectedGroupLinks();
    const available = new Set(visibleDiscovery().map(item => canonicalGroupUrl(item.url)).filter(Boolean));
    return copyLinks(marked.filter(url => available.has(url)), 'resultados da busca');
  }
  async function copyRowLink(event) {
    const button = event.target.closest?.('[data-copy-url]');
    if (!button) return;
    event.preventDefault?.();
    await copyLinks([button.dataset.copyUrl], '');
  }

  function removeManualUrl(url) {
    const lines = $('textarea-manual-links').value.split('\n').map(value => value.trim()).filter(Boolean);
    $('textarea-manual-links').value = lines.filter(value => canonicalGroupUrl(value) !== url).join('\n');
  }
  function markGroupSelectionChanged() {
    state.groupSelectionTouched = true;
    updateSelectedSummary();
  }
  function groupSelectionChanged(event) {
    const input = event.target.closest?.('[data-group-url]'); if (!input) return;
    const url = canonicalGroupUrl(input.dataset.groupUrl); if (!url) return;
    if (input.checked) state.selected.add(url); else { state.selected.delete(url); removeManualUrl(url); }
    markGroupSelectionChanged(); scheduleSave(); renderGroups();
  }
  function selectMany(items) {
    items.forEach(item => { const url = canonicalGroupUrl(item.url); if (url) state.selected.add(url); });
    renderGroups(); markGroupSelectionChanged(); scheduleSave();
  }
  function selectFiltered() { selectMany(visibleGroups()); }
  function clearSelection() { state.selected.clear(); $('textarea-manual-links').value = ''; renderGroups(); markGroupSelectionChanged(); scheduleSave(); }
  function clearDiscoverySelection() {
    const mine = new Set(state.groups.map(item => canonicalGroupUrl(item.url)));
    visibleDiscovery().forEach(item => { const url = canonicalGroupUrl(item.url); if (url && !mine.has(url)) { state.selected.delete(url); removeManualUrl(url); } });
    renderGroups(); markGroupSelectionChanged(); scheduleSave();
  }
  async function clearGroupResults() {
    try {
      if (!window.confirm('Limpar os resultados salvos de grupos e busca? Cookies, perfil e configurações serão preservados.')) return;
      clearTimeout(UI.timers.save);
      const wasDirty = state.dirty;
      const result = unwrap(await invoke('clear_group_results', 'all'));
      if (result.draft) {
        state.draft = result.draft;
        state.selected = new Set((result.draft.selected_group_urls || []).map(canonicalGroupUrl).filter(Boolean));
      }
      state.groupSelectionTouched = false;
      state.filtersApplied = false; state.filteredGroups = []; state.filteredDiscovery = [];
      state.dirty = wasDirty;
      await refresh(false); renderGroups(); updateSelectedSummary();
      if (wasDirty) scheduleSave();
      toast('Resultados temporários limpos; conexões, preferências e texto editado foram preservados.', 'success');
    } catch (error) { toast(error.message, 'error'); }
  }
  async function useSelectedGroups() {
    $('dest-group-list').value = 'selected';
    // The new selection is now the only authority: mark it as touched so the
    // Marketplace tab also reads the groups on screen, never a cached list.
    state.groupSelectionTouched = true;
    const saved = await persistDraft(); if (!saved) return;
    const selection = (saved.draft.selected_group_urls || []).map(canonicalGroupUrl).filter(Boolean);
    try {
      // Drop pending rows from the previous modality/selection so the queue
      // never mixes old groups with the new selection.
      const result = unwrap(await invoke('discard_stale_queue', selection));
      if (result.queue) state.queue = result.queue;
    } catch (_) { /* the enqueue/start paths validate the selection as well */ }
    UI.switchView('publish'); toast(`${selection.length} destino(s) pronto(s) para a fila.`, 'success');
  }
  async function saveManualUrls() {
    const lines = $('textarea-manual-links').value.split('\n').map(value => value.trim()).filter(Boolean);
    if (lines.some(value => !canonicalGroupUrl(value))) return toast('Há um link de grupo inválido. Use URLs HTTPS diretas do Facebook.', 'error');
    lines.forEach(value => state.selected.add(canonicalGroupUrl(value)));
    $('textarea-manual-links').value = ''; markGroupSelectionChanged();
    const saved = await persistDraft(); if (saved) toast('Links adicionados à seleção.', 'success');
  }
  function toggleManualLinks() {
    const button = $('btn-toggle-manual-links'), body = $('manual-links-body'), open = body.hidden;
    body.hidden = !open; button.setAttribute('aria-expanded', open ? 'true' : 'false');
  }
  function masterChanged(id, items, select) {
    const master = $(id); if (!master) return;
    if (select) selectMany(items); else { items.forEach(item => { const url = canonicalGroupUrl(item.url); state.selected.delete(url); removeManualUrl(url); }); renderGroups(); markGroupSelectionChanged(); scheduleSave(); }
  }

  function bind() {
    on('btn-fetch-my-groups', 'click', () => collectGroups('mine')); on('btn-search-fb-groups', 'click', () => collectGroups('discovery'));
    on('btn-stop-scan', 'click', stopGroupCollection); on('btn-verify-types', 'click', inspectTypes); on('btn-lib-filter', 'click', applyGroupFilters);
    on('btn-select-results', 'click', selectFiltered); on('btn-select-all-lib', 'click', () => selectMany(state.groups)); on('btn-deselect-all-lib', 'click', clearSelection);
    on('btn-clear-selected-groups', 'click', () => UI.screens.publish.clearSelectedGroups());
    on('btn-clear-selected-groups-lib', 'click', () => UI.screens.publish.clearSelectedGroups());
    on('btn-select-discovery', 'click', () => selectMany(visibleDiscovery())); on('btn-select-all-discovery', 'click', () => selectMany(state.discovery)); on('btn-clear-discovery', 'click', clearDiscoverySelection);
    on('btn-use-selected', 'click', useSelectedGroups); on('btn-clear-saved-results', 'click', clearGroupResults); on('btn-add-manual-links', 'click', saveManualUrls);
    on('tbody-library', 'change', groupSelectionChanged); on('tbody-search-results', 'change', groupSelectionChanged);
    on('btn-copy-selected-links', 'click', copySelectedLinks);
    on('btn-copy-discovery-links', 'click', copyDiscoveryLinks);
    on('tbody-library', 'click', copyRowLink); on('tbody-search-results', 'click', copyRowLink);
    on('btn-toggle-manual-links', 'click', toggleManualLinks);
    on('chk-lib-master', 'change', () => masterChanged('chk-lib-master', visibleGroups(), $('chk-lib-master').checked));
    on('chk-results-master', 'change', () => masterChanged('chk-results-master', visibleDiscovery(), $('chk-results-master').checked));
  }

  UI.screens.groups = {
    bind, render: renderGroups, renderScan: renderGroupScan, refreshFilters,
    groupCriteria, visibleGroups, visibleDiscovery, applyGroupFilters, inspectTypes,
    collectGroups, stopGroupCollection, renderGroupRows,
    copySelectedLinks, copyDiscoveryLinks, selectedGroupLinks,
  };
})();
