/* Group discovery/collection screen. DOM collection remains in macrodiv/page. */
(() => {
  'use strict';
  const UI = window.MacroDivUI;
  const { state, $, invoke, unwrap, escapeHtml, canonicalGroupUrl, toast } = UI;
  const persistDraft = (...args) => UI.screens.publish.persistDraft(...args);
  const updateSelectedSummary = (...args) => UI.screens.publish.updateSelectedSummary(...args);
  const scheduleSave = (...args) => UI.screens.publish.scheduleSave(...args);
  const selectedUrls = (...args) => UI.screens.publish.selectedUrls(...args);
  const refresh = (...args) => UI.refresh(...args);
  const switchView = (...args) => UI.switchView(...args);

  async function collectGroups(target) {
    try {
      const criteria = groupCriteria();
      const result = unwrap(await invoke('start_group_collection', target, $('groupQuery').value, Number($('groupLimit').value || 0), criteria));
      state.filtersApplied = true;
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
    try {
      const items = [...visibleGroups(), ...visibleDiscovery()].filter((item, index, all) => all.findIndex(other => canonicalGroupUrl(other.url) === canonicalGroupUrl(item.url)) === index);
      if (!items.length) throw new Error('Não há grupos para verificar.');
      const result = unwrap(await invoke('start_group_type_inspection', items, groupCriteria()));
      state.groupScan = result.state; renderGroupScan();
    } catch (error) { toast(error.message, 'error'); }
  }
  function groupCriteria() {
    return { keyword: $('groupKeyword').value, match: $('groupMatch').value, min_members: $('groupMinMembers').value, postable_only: $('groupPostable').checked, type_filter: $('groupTypeFilter').value, sort: $('groupSort').value, privacy_filter: $('groupPrivacy')?.value || 'all' };
  }
  async function refreshFilters() {
    if (!state.filtersApplied) {
      state.filteredGroups = state.groups;
      state.filteredDiscovery = state.discovery;
      return;
    }
    const criteria = groupCriteria();
    const [mine, discovery] = await Promise.all([
      invoke('filter_groups', state.groups, criteria),
      invoke('filter_groups', state.discovery, criteria),
    ]);
    state.filteredGroups = unwrap(mine).items;
    state.filteredDiscovery = unwrap(discovery).items;
  }
  async function applyGroupFilters() {
    try {
      state.filtersApplied = true;
      await refreshFilters();
      renderGroups();
    } catch (error) { toast(error.message, 'error'); }
  }
  function visibleGroups() { return state.filtersApplied ? state.filteredGroups : state.groups; }
  function visibleDiscovery() { return state.filtersApplied ? state.filteredDiscovery : state.discovery; }
  function renderGroups() {
    renderGroupRows($('groupResults'), visibleGroups());
    renderGroupRows($('discoveryResults'), visibleDiscovery());
    $('groupCount').textContent = state.filtersApplied ? `${visibleGroups().length} de ${state.groups.length} grupos` : `${state.groups.length} grupos`;
    $('discoveryWrap').classList.toggle('hidden', !state.discovery.length);
  }
  function renderGroupRows(tbody, items) {
    tbody.replaceChildren();
    if (!items.length) { tbody.innerHTML = '<tr><td colspan="6" class="empty">Nenhum grupo encontrado.</td></tr>'; return; }
    items.forEach(group => {
      const row = document.createElement('tr');
      const url = canonicalGroupUrl(group.url);
      const displayUrl = url || String(group.url || '');
      const checked = state.selected.has(url) ? 'checked' : '';
      row.innerHTML = `<td><input type="checkbox" data-group-url="${escapeHtml(url)}" ${checked} aria-label="Selecionar ${escapeHtml(group.name || displayUrl)}"></td><td><strong>${escapeHtml(group.name || 'Grupo sem nome')}</strong><br><span class="muted">${escapeHtml(displayUrl)}</span></td><td>${escapeHtml(group.type || 'não verificado')}</td><td>${group.members == null ? '—' : escapeHtml(group.members.toLocaleString('pt-BR'))}</td><td>${group.postableNow == null ? '—' : group.postableNow ? 'Sim' : 'Não'}</td><td><a href="${escapeHtml(displayUrl)}" target="_blank" rel="noopener">Abrir</a></td>`;
      tbody.append(row);
    });
  }
  function removeManualUrl(url) {
    const lines = $('manualUrls').value.split('\n').map(value => value.trim()).filter(Boolean);
    $('manualUrls').value = lines.filter(value => canonicalGroupUrl(value) !== url).join('\n');
  }
  function groupSelectionChanged(event) {
    const input = event.target.closest('[data-group-url]'); if (!input) return;
    const url = canonicalGroupUrl(input.dataset.groupUrl);
    if (input.checked) state.selected.add(url);
    else { state.selected.delete(url); removeManualUrl(url); }
    updateSelectedSummary(); scheduleSave();
  }
  function selectMany(items) {
    items.forEach(item => { const url = canonicalGroupUrl(item.url); if (url) state.selected.add(url); });
    renderGroups(); updateSelectedSummary(); scheduleSave();
  }
  function selectFiltered() { selectMany(visibleGroups()); }
  function clearSelection() { state.selected.clear(); $('manualUrls').value = ''; renderGroups(); updateSelectedSummary(); scheduleSave(); }
  function clearDiscoverySelection() {
    const mine = new Set(state.groups.map(item => canonicalGroupUrl(item.url)));
    visibleDiscovery().forEach(item => {
      const url = canonicalGroupUrl(item.url);
      if (!mine.has(url)) { state.selected.delete(url); removeManualUrl(url); }
    });
    renderGroups(); updateSelectedSummary(); scheduleSave();
  }
  async function clearGroupResults() {
    try {
      if (!window.confirm('Limpar os resultados salvos de grupos e busca? Cookies, perfil e configurações serão preservados.')) return;
      unwrap(await invoke('clear_group_results', 'all'));
      state.filtersApplied = false; state.filteredGroups = []; state.filteredDiscovery = []; state.dirty = false;
      await refresh(true); renderGroups();
      toast('Resultados temporários limpos; conexões e preferências foram preservadas.', 'success');
    } catch (error) { toast(error.message, 'error'); }
  }
  async function useSelectedGroups() {
    const saved = await persistDraft();
    if (!saved) return;
    switchView('publish'); toast(`${(saved.draft.selected_group_urls || []).length} destino(s) pronto(s) para a fila.`, 'success');
  }
  async function saveManualUrls() {
    state.selected = new Set(selectedUrls());
    $('manualUrls').value = '';
    updateSelectedSummary();
    const saved = await persistDraft();
    if (saved) toast('Links adicionados.', 'success');
  }


  function bind() {
    $('collectMine').addEventListener('click', () => collectGroups('mine'));
    $('searchGroups').addEventListener('click', () => collectGroups('discovery'));
    $('stopGroups').addEventListener('click', stopGroupCollection);
    $('inspectTypes').addEventListener('click', inspectTypes);
    $('applyGroupFilters').addEventListener('click', applyGroupFilters);
    $('selectFiltered').addEventListener('click', selectFiltered);
    $('selectAllGroups').addEventListener('click', () => selectMany(state.groups));
    $('clearAllGroups').addEventListener('click', clearSelection);
    $('selectDiscovery').addEventListener('click', () => selectMany(visibleDiscovery()));
    $('selectAllDiscovery').addEventListener('click', () => selectMany(state.discovery));
    $('clearDiscovery').addEventListener('click', clearDiscoverySelection);
    $('useSelectedGroups').addEventListener('click', useSelectedGroups);
    $('clearGroupResults').addEventListener('click', clearGroupResults);
    $('saveManualUrls').addEventListener('click', saveManualUrls);
    $('groupResults').addEventListener('change', groupSelectionChanged);
    $('discoveryResults').addEventListener('change', groupSelectionChanged);
  }

  UI.screens.groups = {
    bind, render: renderGroups, renderScan: renderGroupScan, refreshFilters,
    groupCriteria, visibleGroups, visibleDiscovery, applyGroupFilters, inspectTypes,
    collectGroups, stopGroupCollection,
  };
})();
