/* Composition root for the local pywebview UI. Screens are classic scripts so
   this works from file:// without an HTTP server or ES-module CORS dependency. */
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
      state.groups = result.groups || [];
      state.discovery = result.discovery || [];
      // Recompute the filtered projection from the fresh raw library on every
      // poll. Inspection can change type/members without leaving a stale view.
      await UI.screens.groups.refreshFilters();
      state.queue = result.queue || state.queue;
      state.queueView = state.queue;
      await UI.screens.publish.refreshQueueView();
      state.browser = result.browser || state.browser;
      state.cookies = result.cookies || state.cookies;
      state.groupScan = result.group_scan || state.groupScan;
      if (initial || !state.dirty) {
        state.draft = result.draft || state.draft;
        UI.screens.publish.populateDraft();
      }
      UI.screens.publish.renderConnection();
      UI.screens.publish.renderQueue();
      UI.screens.groups.renderScan();
      if (state.currentView === 'groups') UI.screens.groups.render();
      if (state.currentView === 'cookies' && result.cookies) UI.screens.settings.renderCookieSummary(result.cookies);
    } catch (error) {
      if (initial) status('browserOperation', error.message, 'error');
    } finally {
      refreshing = false;
    }
  }
  UI.refresh = refresh;

  function bindEvents() {
    document.querySelectorAll('[data-view]').forEach(button => button.addEventListener('click', () => UI.switchView(button.dataset.view)));
    document.querySelectorAll('[data-go]').forEach(button => button.addEventListener('click', () => UI.switchView(button.dataset.go)));
    UI.screens.publish.bind();
    UI.screens.groups.bind();
    UI.screens.logs.bind();
    UI.screens.settings.bind();
  }

  async function init() {
    bindEvents();
    UI.screens.publish.toggleConnectionFields();
    UI.screens.publish.toggleMode();
    $('settingsDelayMin').value = 45;
    $('settingsDelayMax').value = 105;
    try {
      const boot = unwrap(await invoke('get_boot_state'));
      state.settings = boot.settings || state.settings;
      state.draft = boot.draft || state.draft;
      UI.screens.publish.populateDraft();
      UI.screens.publish.renderConnection();
      UI.screens.publish.renderQueue();
      UI.screens.groups.renderScan();
    } catch (error) {
      // Older/local test shells may not expose the lightweight boot method;
      // the normal Desktop API always does.
      await refresh(true);
    }
    await refresh(false);
    setInterval(() => refresh(false), 2500);
  }
  document.addEventListener('DOMContentLoaded', init);
})();
