/* Composition root for the local pywebview UI. Classic scripts work from file://. */
(() => {
  'use strict';
  const UI = window.MacroDivUI;
  const { state, $, invoke, unwrap, status } = UI;
  let refreshing = false;

  async function refresh(initial = false) {
    if (refreshing) return;
    refreshing = true;
    try {
      const result = unwrap(await invoke('get_state'));
      state.settings = result.settings || state.settings;
      state.groups = result.groups || []; state.discovery = result.discovery || [];
      await UI.screens.groups.refreshFilters();
      state.queue = result.queue || state.queue; state.queueView = state.queue;
      await UI.screens.publish.refreshQueueView();
      state.browser = result.browser || state.browser; state.cookies = result.cookies || state.cookies;
      state.groupScan = result.group_scan || state.groupScan;
      if (result.marketplace_draft) state.marketplaceDraft = result.marketplace_draft;
      if (result.marketplace_operation) state.marketplaceOperation = result.marketplace_operation;
      if (result.sale_queue) state.saleQueue = result.sale_queue;
      if (!state.draft || (initial && !state.dirty)) {
        state.draft = result.draft || state.draft;
        UI.screens.publish.populateDraft();
      }
      if (initial && !state.marketplaceDirty) UI.screens.marketplace?.populateDraft?.();
      UI.screens.publish.renderConnection(); UI.screens.publish.renderQueue(); UI.screens.groups.renderScan();
      UI.screens.marketplace?.renderGroupSummary?.();
      UI.screens.marketplace?.renderOperation?.();
      UI.screens.marketplace?.renderSaleQueue?.();
      UI.screens.logs.renderReport();
      if (state.currentView === 'groups') UI.screens.groups.render();
      if (state.currentView === 'cookies') await UI.screens.settings.refreshCookies();
    } catch (error) {
      if (initial) status('browserOperation', error.message, 'error');
    } finally { refreshing = false; }
  }
  UI.refresh = refresh;

  function bindEvents() {
    document.querySelectorAll('[data-view]').forEach(button => button.addEventListener('click', () => UI.switchView(button.dataset.view)));
    document.querySelectorAll('[data-go]').forEach(button => button.addEventListener('click', () => UI.switchView(button.dataset.go)));
    [['btn-win-minimize', 'minimize'], ['btn-win-maximize', 'maximize'], ['btn-win-close', 'close']].forEach(([id, action]) => {
      const button = document.getElementById(id); if (button) button.addEventListener('click', () => UI.windowControl(action));
    });
    document.addEventListener('keydown', event => { if (event.key === 'Escape') UI.closeLogDetail(); });
    UI.screens.publish.bind(); UI.screens.marketplace?.bind(); UI.screens.groups.bind(); UI.screens.logs.bind(); UI.screens.settings.bind();
  }

  async function init() {
    bindEvents();
    await UI.applyBrandAsset();
    if (document.body && document.body.dataset) document.body.dataset.licensePage = '0';
    // Modo ativador: o boot so abriu esta janela quando NAO ha licenca valida.
    // O app principal fica oculto e so aparece depois de ativar.
    let licenseOnly = false;
    try {
      // The activador URL uses a #license=1 fragment: WebView2 on Windows fails
      // to load file:// URLs that carry a query string (ERR_FILE_NOT_FOUND).
      const where = String(location.search || '') + String(location.hash || '');
      licenseOnly = /[?&#]license=1(?:&|$)/.test(where);
    } catch (_) { licenseOnly = false; }
    if (licenseOnly) {
      document.body.dataset.licensePage = '1';
      const shell = document.getElementById('app-shell');
      if (shell) shell.style.display = 'none';
    }
    UI.screens.publish.toggleConnectionFields(); UI.screens.publish.toggleMode();
    let loaded = false;
    if (!licenseOnly) {
      try {
        const boot = unwrap(await invoke('get_boot_state'));
        state.settings = boot.settings || state.settings; state.draft = boot.draft || state.draft;
        state.marketplaceDraft = boot.marketplace_draft || state.marketplaceDraft;
        state.license = boot.license || null;
        UI.screens.publish.clearSelectedGroups?.();
        UI.screens.publish.populateDraft(); UI.screens.marketplace?.populateDraft?.(); UI.screens.publish.renderConnection(); UI.screens.publish.renderQueue(); UI.screens.groups.renderScan();
        loaded = true;
      } catch (_) {
        // Older/local test shells may not expose the lightweight boot method.
      }
    }
    // The Python side also flags the activador window; rely on it when the
    // page was opened without the fragment (same window, same behaviour).
    if (!licenseOnly) {
      try {
        const probe = unwrap(await invoke('get_license_status'));
        if (probe && probe.license_only) {
          licenseOnly = true;
          document.body.dataset.licensePage = '1';
          const shell = document.getElementById('app-shell');
          if (shell) shell.style.display = 'none';
        }
      } catch (_) { /* ignore: normal main-window flow */ }
    }
    if (licenseOnly) {
      window.macrodivLicenseOnly = true;
      let info = null;
      try { info = unwrap(await invoke('get_license_status')); state.license = info; } catch (_) { info = state.license; }
      UI.screens.settings.showSupportPopup(info);
      return;
    }
    await refresh(!loaded);
    // A validacao acontece UMA vez, no ativador aberto antes do app (main.py).
    // Com licenca valida o app carrega desbloqueado e nao pede nova validacao.
    let license = state.license;
    if (!license || !license.valid) {
      try {
        license = unwrap(await invoke('get_license_status'));
        state.license = license;
      } catch (_) { license = state.license; }
    }
    setInterval(() => refresh(false), 2500);
  }
  document.addEventListener('DOMContentLoaded', init);
})();
