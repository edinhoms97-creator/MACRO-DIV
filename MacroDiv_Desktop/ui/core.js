/* Shared UI state and pure view helpers. No automation rules live here. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const state = {
    draft: null, settings: null, groups: [], discovery: [], filteredGroups: [], filteredDiscovery: [],
    queue: null, queueView: null, queueFilters: { status: 'all', query: '' },
    browser: null, cookies: null, selected: new Set(),
    draftMedia: { photos: [], video: null }, extraVariations: [], dirty: false,
    currentView: 'publish', logs: [], logFilters: { status: 'all', query: '' },
    groupScan: null, filtersApplied: false,
  };
  const timers = { save: null, settingsSave: null, toast: null, city: null };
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
  function canonicalGroupUrl(value) {
    try {
      const url = new URL(String(value || ''));
      if (!['facebook.com', 'www.facebook.com', 'm.facebook.com'].includes(url.hostname) || url.protocol !== 'https:') return String(value || '');
      const match = url.pathname.match(/^\/groups\/([^/]+)\/?$/);
      if (!match || ['feed', 'joins', 'discover', 'search', 'create', 'your_groups', 'notifications', 'groups', 'marketplace'].includes(match[1])) return String(value || '');
      return `https://www.facebook.com/groups/${match[1]}/`;
    } catch (_) { return String(value || ''); }
  }
  function toast(message, type = '') {
    const element = $('toast');
    element.textContent = message;
    element.className = `toast show ${type}`;
    clearTimeout(timers.toast);
    timers.toast = setTimeout(() => { element.className = 'toast'; }, 4500);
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
    const screens = window.MacroDivUI.screens;
    if (view === 'groups') screens.groups?.render?.();
    if (view === 'logs') screens.logs?.refresh?.();
    if (view === 'cookies') screens.settings?.refreshCookies?.();
  }

  window.MacroDivUI = {
    state, timers, titles, $, api, invoke, unwrap, escapeHtml, canonicalGroupUrl,
    toast, status, formatBytes, formatDate, statusLabel, switchView, screens: {},
  };
})();
