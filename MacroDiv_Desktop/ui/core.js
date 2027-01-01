/* Shared state and pure helpers for the local file:// pywebview UI. */
(() => {
  'use strict';

  const $ = id => document.getElementById(id);
  const state = {
    draft: null, settings: null, groups: [], discovery: [], filteredGroups: [], filteredDiscovery: [],
    queue: null, queueView: null, queueFilters: { status: 'all', query: '' },
    browser: null, cookies: null, cookieItems: [], selected: new Set(), groupSelectionTouched: false,
    draftMedia: { photos: [], video: null }, extraVariations: [], dirty: false,
    currentView: 'publish', logs: [], logFilters: { status: 'all', query: '' },
    groupScan: null, filtersApplied: false, activeMessage: 0,
    marketplaceDraft: null, marketplaceOperation: null, marketplaceDirty: false, legacySaleDraft: false,
    rotationMode: 'sequential', contentType: 'texto', firstMessageText: '',
    license: null,
  };
  const timers = { save: null, settingsSave: null, toast: null, city: null };
  const titles = {
    publish: ['Publicações', 'Prepare o conteúdo, escolha os destinos e acompanhe cada envio.'],
    marketplace: ['Marketplace', 'Publique itens no Marketplace ou somente nos grupos de vendas selecionados.'],
    groups: ['Meus grupos', 'Encontre, filtre e selecione os destinos da fila.'],
    cookies: ['Cookies', 'Importe e aplique cookies no Chromium controlado.'],
    logs: ['Logs e relatórios', 'Baixe os registros incrementais e o relatório da fila.'],
    settings: ['Configurações', 'Ajuste o ritmo, a mídia e a conexão do Desktop.'],
  };
  const VIEW_ALIASES = {
    publicacoes: 'publish', marketplace: 'marketplace', 'meus-grupos': 'groups', configuracoes: 'settings',
    publish: 'publish', groups: 'groups', cookies: 'cookies', logs: 'logs', settings: 'settings',
  };
  const SECTIONS = { publish: 'publicacoes', marketplace: 'marketplace', groups: 'meus-grupos', cookies: 'cookies', logs: 'logs', settings: 'configuracoes' };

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
      const url = new URL(String(value || '').trim());
      if (url.protocol !== 'https:' || !['facebook.com', 'www.facebook.com', 'm.facebook.com'].includes(url.hostname)) return '';
      if (url.port || url.username || url.password) return '';
      const match = url.pathname.match(/^\/groups\/([\w.-]+)\/?$/);
      if (!match || ['feed', 'joins', 'discover', 'search', 'create', 'your_groups', 'notifications', 'groups', 'marketplace'].includes(match[1])) return '';
      return `https://www.facebook.com/groups/${match[1]}/`;
    } catch (_) { return ''; }
  }
  function toast(message, type = '') {
    const element = $('toast');
    if (!element) return;
    element.textContent = message;
    element.className = `toast desktop-toast show ${type}`;
    clearTimeout(timers.toast);
    timers.toast = setTimeout(() => { element.className = 'toast desktop-toast'; }, 4500);
  }
  function status(id, message, type = '') {
    const element = $(id);
    if (!element) return;
    element.textContent = message || '';
    element.className = `inline-status ${type}`.trim();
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
    const canonical = VIEW_ALIASES[view] || view;
    if (!titles[canonical]) return;
    state.currentView = canonical;
    const sectionName = SECTIONS[canonical];
    document.querySelectorAll('.view').forEach(element => {
      const active = element.dataset.viewSection === sectionName;
      element.classList.toggle('is-active', active);
      element.classList.toggle('active', active);
    });
    document.querySelectorAll('.nav-item').forEach(element => {
      const active = (VIEW_ALIASES[element.dataset.view] || element.dataset.view) === canonical;
      element.classList.toggle('is-active', active);
      element.classList.toggle('active', active);
    });
    const activeSection = document.querySelector(`[data-view-section="${sectionName}"]`);
    if (activeSection) {
      const title = activeSection.querySelector('.page-title');
      const subtitle = activeSection.querySelector('.page-subtitle') || activeSection.querySelector('.breadcrumb');
      if (title) title.textContent = titles[canonical][0];
      if (subtitle) subtitle.textContent = titles[canonical][1];
    }
    const screens = window.MacroDivUI.screens;
    if (canonical === 'marketplace') screens.marketplace?.refresh?.();
    if (canonical === 'groups') screens.groups?.render?.();
    if (canonical === 'logs') screens.logs?.refresh?.();
    if (canonical === 'cookies') screens.settings?.refreshCookies?.();
  }
  function openLogDetail(entry) {
    const modal = $('log-detail-modal');
    if (!modal) return;
    $('modal-title').textContent = entry?.event || 'Detalhes do evento';
    $('modal-body').textContent = JSON.stringify(entry || {}, null, 2);
    modal.hidden = false;
    $('btn-close-modal')?.focus?.();
  }
  function closeLogDetail() {
    const modal = $('log-detail-modal');
    if (modal) modal.hidden = true;
  }
  async function windowControl(action) {
    try {
      if (api() && typeof api().window_control === 'function') {
        unwrap(await invoke('window_control', action));
      } else if (window.pywebview?.window && typeof window.pywebview.window[action] === 'function') {
        window.pywebview.window[action]();
      } else {
        toast('Este controle depende da versão do pywebview.', 'error');
      }
    } catch (error) { toast(error.message, 'error'); }
  }
  async function copyText(value) {
    const text = String(value || '');
    try {
      await navigator.clipboard.writeText(text);
    } catch (_) {
      const area = document.createElement('textarea');
      area.value = text; document.body.append(area); area.select(); document.execCommand('copy'); area.remove();
    }
    toast('Conteúdo copiado.', 'success');
  }
  async function applyBrandAsset() {
    const image = $('brand-image');
    if (!image) return;
    try {
      // DesktopAPI resolves this through resource_path()/_MEIPASS. The relative
      // src in index.html remains a fallback for a plain file:// preview.
      const result = unwrap(await invoke('get_brand_asset_url'));
      if (result.url) image.src = result.url;
    } catch (_) {
      // A lightweight preview without pywebview keeps the packaged relative asset.
    }
  }

  // Price sanitizer: never re-applies a mask to an already formatted value.
  // "32" stays "32", "1.234,56" stays "1.234,56"; only stray characters are
  // removed and more than two decimal places are rejected, not multiplied.
  function sanitizePrice(value) {
    let text = String(value ?? '').trim().replace(/^R\$\s*/i, '').replace(/\s+/g, '');
    if (!text) return '';
    text = text.replace(/[^0-9.,]/g, '');
    if (!text) return '';
    const hasComma = text.includes(',');
    if (hasComma) {
      if ((text.match(/,/g) || []).length > 1) return '';
      if (/^\d{1,3}(\.\d{3})*,\d{1,2}$/.test(text) || /^\d+,\d{1,2}$/.test(text)) {
        const [whole, decimals] = text.split(',');
        return `${whole.replace(/\./g, '')},${decimals}`;
      }
      return '';
    }
    if (/^\d{1,3}(\.\d{3})+$/.test(text)) return text;
    if (/^\d+(\.\d{1,2})?$/.test(text)) return text;
    return '';
  }

  window.MacroDivUI = {
    state, timers, titles, VIEW_ALIASES, $, api, invoke, unwrap, escapeHtml, canonicalGroupUrl,
    toast, status, formatBytes, formatDate, statusLabel, switchView, screens: {},
    openLogDetail, closeLogDetail, windowControl, copyText, applyBrandAsset, sanitizePrice,
  };
})();
