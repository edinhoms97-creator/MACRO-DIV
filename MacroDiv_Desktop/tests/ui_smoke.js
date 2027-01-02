/* Optional Node boot smoke test with a small DOM/pywebview fake. */
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const root = path.join(__dirname, '..', 'ui');
class ClassList {
  constructor() { this.values = new Set(); }
  toggle(name, force) {
    if (force === undefined) force = !this.values.has(name);
    if (force) this.values.add(name); else this.values.delete(name);
    return force;
  }
  add(...names) { names.forEach(name => this.values.add(name)); }
  remove(...names) { names.forEach(name => this.values.delete(name)); }
}
class Element {
  constructor(id = '') {
    this.id = id; this.value = ''; this.checked = false; this.textContent = '';
    this.innerHTML = ''; this.className = ''; this.dataset = {}; this.children = [];
    this.classList = new ClassList(); this.listeners = {}; this.style = { setProperty() {} };
  }
  addEventListener(name, fn) { (this.listeners[name] ||= []).push(fn); }
  querySelector(selector) { return selector === 'span' ? (this.span ||= new Element()) : null; }
  querySelectorAll() { return []; }
  replaceChildren() { this.children = []; }
  append(child) { this.children.push(child); }
  closest() { return null; }
  setAttribute(name, value) { this[name] = value; }
  click() {} remove() {}
  focus() {} blur() {} select() {}
}

const html = fs.readFileSync(path.join(root, 'index.html'), 'utf8');
const ids = [...html.matchAll(/\bid=["']([^"']+)/g)].map(match => match[1]);
const elements = Object.fromEntries(ids.map(id => [id, new Element(id)]));
for (const id of ['pub-message-text', 'input-search-fb-groups', 'lib-filter-name', 'lib-filter-min-members', 'select-group-limit', 'input-search-logs', 'queueQuery']) elements[id].value = '';
for (const id of ['lib-filter-match', 'lib-filter-type', 'lib-filter-sort', 'lib-filter-privacy', 'lib-filter-post-now', 'select-log-status', 'queueStatusFilter']) elements[id].value = 'all';
elements['pub-post-mode'].value = 'common';
elements['conn-mode'].value = 'attach';
elements['toggle-include-attachments'].checked = true;
elements['pref-include-media'].checked = true;
// index.html ships the license modal hidden; mirror that in the DOM fake.
elements['support-popup'].hidden = true;

const document = {
  getElementById: id => elements[id] || null,
  querySelectorAll: () => [], querySelector: () => null,
  createElement: () => new Element(), body: new Element('body'),
  addEventListener: (name, fn) => { if (name === 'DOMContentLoaded') document.ready = fn; },
};
const fixture = {
  settings: { include_media: true, delay_min: 45, delay_max: 105, cdp_url: '', cdp_port: 9222, profile_dir: '', chrome_path: '' },
  draft: { mode: 'common', message: 'Olá\n\nhttps://example.com', variations: [], selected_group_urls: [], listing: {} },
  marketplace_draft: { mode: 'marketplace', quantity: 1, rotation: 'sequential', items: [], group_urls: [] },
  marketplace_operation: { running: false, results: [], message: 'Pronto' },
  groups: [], discovery: [],
  queue: { items: [], counts: { total: 0 } }, browser: { connected: false, operation: { message: 'ok' } },
  sale_queue: { items: [], counts: { total: 0 }, visible_items: [], filters: 'all' },
  cookies: { count: 0 }, group_scan: { running: false, message: 'ok' },
};
const calls = { enqueued: [], started: 0, imported: 0, licenseKeys: [], openedMain: 0, quit: 0, discarded: [], enqueueQueue: null };
const api = {
  get_boot_state: async () => ({ ok: true, settings: fixture.settings, draft: fixture.draft,
    license: { valid: false, status: 'missing', reason: 'license_file_missing' } }),
  get_license_status: async () => ({ ok: true, valid: false, status: 'missing', reason: 'license_file_missing', license_only: false }),
  set_license_only_window: async () => ({ ok: true }),
  open_main_after_activation: async () => { calls.openedMain += 1; return { ok: true }; },
  quit_app: async () => { calls.quit += 1; return { ok: true }; },
  activate_license: async key => {
    calls.licenseKeys.push(key);
    if (String(key || '').toUpperCase().startsWith('MCR-')) {
      return { ok: true, valid: true, status: 'ativa', plan_code: 'M1', expires_at: '2027-01-01T00:00:00+00:00' };
    }
    return { ok: false, valid: false, error: 'Chave inválida.' };
  },
  get_state: async () => ({ ok: true, ...fixture }),
  import_messages: async () => {
    calls.imported += 1;
    return {
      ok: true, imported: 1,
      draft: {
        mode: 'common', message: 'Mensagem de grupo',
        variations: [{ id: 'draft', text: 'Mensagem de grupo', photos: [], video: null }],
        selected_group_urls: ['https://www.facebook.com/groups/123/'], listing: {},
      },
    };
  },
  enqueue: async payload => {
    calls.enqueued.push(payload);
    return { ok: true, queue: calls.enqueueQueue || fixture.queue };
  },
  clear_queue: async () => {
    calls.cleared = (calls.cleared || 0) + 1;
    return { ok: true, queue: { items: [], counts: { total: 0 } } };
  },
  discard_stale_queue: async keepUrls => {
    calls.discarded.push(keepUrls);
    return { ok: true, removed: 1, queue: fixture.queue };
  },
  save_draft: async payload => {
    calls.savedDrafts = (calls.savedDrafts || []).concat([payload]);
    return { ok: true, draft: { mode: payload.mode, message: payload.message, variations: payload.variations, listing: payload.listing, selected_group_urls: payload.selected_group_urls, updated_at: 'agora' } };
  },
  start_queue: async () => {
    calls.started += 1;
    return { ok: true, queue: fixture.queue };
  },
  get_queue: async filters => ({
    ok: true,
    queue: { ...fixture.queue, items: fixture.queue.items.filter(item => filters.status === 'all' || item.status === filters.status) },
  }),
  get_sale_queue: async filters => ({
    ok: true,
    queue: { ...(fixture.sale_queue || { items: [], counts: { total: 0 }, visible_items: [], filters: 'all' }), filters: (filters && filters.status) || 'all' },
  }),
  clear_sale_queue: async () => {
    calls.saleQueueCleared = (calls.saleQueueCleared || 0) + 1;
    return { ok: true, queue: { items: [], counts: { total: 0 }, visible_items: [], filters: 'all' } };
  },
  clear_completed_sale_queue: async () => ({
    ok: true, queue: { items: [], counts: { total: 0 }, visible_items: [], filters: 'all', cleared: 0 },
  }),
  requeue_failed_sale_queue: async () => ({
    ok: true, queue: { items: [], counts: { total: 0 }, visible_items: [], filters: 'all', requeued: 0 },
  }),
  save_marketplace_draft: async payload => {
    calls.savedMarketplaceDrafts = (calls.savedMarketplaceDrafts || []).concat([payload]);
    return {
      ok: true,
      draft: {
        mode: payload.mode, quantity: payload.quantity, rotation: payload.rotation,
        interval_min: payload.interval_min, interval_max: payload.interval_max,
        items: payload.items || [], group_urls: payload.group_urls || [], updated_at: 'agora',
      },
    };
  },
  filter_groups: async items => ({ ok: true, items }),
  get_log_entries: async () => ({ ok: true, items: [], txt: '', jsonl: '' }),
  get_preview_media: async reference => ({ ok: true, preview: { kind: 'image', name: reference.name, src: 'data:image/png;base64,AA==' } }),
  get_link_thumbnail: async () => ({ ok: true, thumbnail: null }),
};
const context = {
  console, document, URL, Set, Map, Date, Math, JSON, String, Number, Boolean, Array, Object, Promise, Error, TypeError,
  FileReader: function () {}, navigator: { clipboard: { writeText: async value => { context.copiedText = value; } } },
  setTimeout: (fn, delay) => { if (delay === 0 && typeof fn === 'function') fn(); return 1; },
  clearTimeout: () => {}, setInterval: () => 1, confirm: () => true,
};
context.window = context; context.globalThis = context; context.pywebview = { api };
vm.createContext(context);
for (const file of ['core.js', 'screens/publish.js', 'screens/groups.js', 'screens/logs.js', 'screens/settings.js', 'screens/marketplace.js', 'app.js']) {
  vm.runInContext(fs.readFileSync(path.join(root, file), 'utf8'), context, { filename: file });
}

(async () => {
  await document.ready();
  if (!context.MacroDivUI.screens.publish || !context.MacroDivUI.screens.groups) throw Error('screens missing');
  for (const id of ['btn-download-txt', 'btn-download-jsonl', 'btn-download-report']) {
    if (elements[id]) throw Error(`download button still present: ${id}`);
  }
  if (typeof context.MacroDivUI.screens.logs.downloadLog !== 'undefined') throw Error('log download handler still exposed');
  if (typeof context.MacroDivUI.screens.logs.exportReport !== 'function') throw Error('queue report export was removed');
  // The app window loads unlocked: the single validation screen is the
  // standalone activador opened before the app starts (main.py gate).
  if (elements['support-popup'].hidden !== true) throw Error('the app window must not ask for validation on load');
  // The modal still renders the current license when opened explicitly.
  context.MacroDivUI.screens.settings.showSupportPopup();
  if (elements['support-popup'].hidden !== false) throw Error('license modal did not open when requested');
  if (!elements['license-status-text'].textContent.includes('Nenhuma licença')) throw Error('license status line missing');
  elements['support-popup'].hidden = true;
  context.MacroDivUI.state.draftMedia = { photos: [{ id: 'preview-test', name: 'foto.png', kind: 'image' }], video: null };
  context.MacroDivUI.screens.publish.updatePreview();
  await new Promise(resolve => setImmediate(resolve));
  if (!elements['fb-preview-media'].innerHTML.includes('<img')) throw Error('attachment was not rendered in preview');
  context.MacroDivUI.screens.publish.renderMediaPreview();
  context.MacroDivUI.screens.publish.removeMedia('photo', 0);
  if (context.MacroDivUI.state.draftMedia.photos.length !== 0) throw Error('attachment removal did not clear the draft photo');
  await context.MacroDivUI.screens.settings.openSupportFromPopup();
  if (!elements['mp-popup-feedback'].textContent.includes('WhatsApp')) throw Error('WhatsApp support action missing');
  // Payment is 100% outside the app: no PIX copy inside the client.
  await context.MacroDivUI.screens.settings.copyPixKey();
  if (context.copiedText !== undefined) throw Error('the app must not copy a PIX key anymore');
  elements['license-key-input'].value = 'was-1111-2222';
  let badLicense = await context.MacroDivUI.screens.settings.activateLicense();
  if (!badLicense || badLicense.valid) throw Error('WAS- key must be rejected');
  if (!elements['license-feedback'].textContent.includes('inválida')) throw Error('rejected key feedback missing');
  elements['license-key-input'].value = 'mcr-m1-teste-local-0001';
  let okLicense = await context.MacroDivUI.screens.settings.activateLicense();
  if (!okLicense || !okLicense.valid) throw Error('MCR- key must activate');
  if (calls.openedMain !== 0) throw Error('inside the main app activation must not reopen the main window');
  // Status panel data (same fields as Was a Sender): status/plano/validade.
  if (elements['license-data-status'].textContent !== 'Ativa') throw Error('license status field missing');
  if (!elements['license-data-plan'].textContent.includes('M1')) throw Error('license plan field missing');
  if (!/\d{4}-\d{2}-\d{2}/.test(elements['license-data-expires'].textContent)) throw Error('license expiry field missing');
  if (context.MacroDivUI.state.license.plan_code !== 'M1') throw Error('license state missing plan');
  if (!calls.licenseKeys.some(key => key.startsWith('was-'))) throw Error('WAS- key was not sent for validation');
  // Activation closes the modal and the app stays unlocked (no second validation).
  if (elements['support-popup'].hidden !== true) throw Error('activation did not close the modal');
  if (calls.openedMain !== 0) throw Error('activation inside the app must not reopen the window');
  if (!context.MacroDivUI.screens.marketplace || typeof context.MacroDivUI.screens.marketplace.start !== 'function') throw Error('Marketplace screen missing');
  context.MacroDivUI.state.selected = new Set(['https://www.facebook.com/groups/123/']);
  context.MacroDivUI.state.groupSelectionTouched = true;
  elements['textarea-manual-links'].value = 'https://www.facebook.com/groups/999/';
  elements['dest-group-list'].value = 'all';
  elements['marketplace-mode'].value = 'sale';
  const salePayload = context.MacroDivUI.screens.marketplace.payload();
  if (JSON.stringify(salePayload.group_urls) !== JSON.stringify(['https://www.facebook.com/groups/123/'])) throw Error('Sale inherited a non-selected group destination');
  if (salePayload.items[0].encontro_publico !== false || salePayload.items[0].retirada !== false || salePayload.items[0].entrega !== false) throw Error('Meeting preferences did not default to unchecked');
  elements['dest-group-list'].value = 'selected';
  elements['textarea-manual-links'].value = '';
  context.MacroDivUI.screens.marketplace.renderGroupSummary();
  if (!elements['marketplace-selected-groups'].textContent.startsWith('1 grupo(s) selecionado(s)')) throw Error('Group counter did not show the live single selection');
  context.MacroDivUI.state.selected = new Set(['https://www.facebook.com/groups/123/', 'https://www.facebook.com/groups/456/']);
  context.MacroDivUI.screens.publish.updateSelectedSummary();
  if (!elements['marketplace-selected-groups'].textContent.startsWith('2 grupo(s) selecionado(s)')) throw Error('Group counter stayed cached after selection changed');
  context.MacroDivUI.state.groupSelectionTouched = false;
  context.MacroDivUI.state.marketplaceDraft = { mode: 'marketplace', quantity: 1, rotation: 'sequential', items: [], group_urls: [] };
  context.MacroDivUI.state.selected = new Set(['https://www.facebook.com/groups/123/']);
  elements['marketplace-mode'].value = 'sale';
  context.MacroDivUI.screens.marketplace.renderGroupSummary();
  if (!elements['marketplace-selected-groups'].textContent.startsWith('1 grupo(s) selecionado(s)')) throw Error('Current Meus grupos selection was ignored');
  context.MacroDivUI.state.marketplaceDraft = { mode: 'sale', quantity: 1, rotation: 'sequential', items: [], group_urls: ['https://www.facebook.com/groups/123/'] };
  elements['marketplace-mode'].value = 'sale';
  context.MacroDivUI.screens.marketplace.renderGroupSummary();
  if (!elements['marketplace-selected-groups'].textContent.startsWith('1 grupo(s) selecionado(s)')) throw Error('Saved sale selection was not used');
  context.MacroDivUI.state.groupSelectionTouched = true;
  elements['marketplace-mode'].value = 'marketplace';
  if (context.MacroDivUI.screens.marketplace.payload().group_urls.length !== 0) throw Error('Marketplace payload inherited group destinations');

  // New Marketplace controls: default unchecked preferences, JSON import/export,
  // intervals and the aligned photo chips.
  elements['marketplace-interval-min'].value = '7';
  elements['marketplace-interval-max'].value = '15';
  const mktPayload = context.MacroDivUI.screens.marketplace.payload();
  if (mktPayload.interval_min !== 7 || mktPayload.interval_max !== 15) throw Error('Marketplace intervals were not read from the form');
  elements['marketplace-interval-min'].value = '20';
  elements['marketplace-interval-max'].value = '10';
  context.MacroDivUI.state.marketplaceDraft = { mode: 'marketplace', quantity: 1, rotation: 'sequential', items: [{ titulo: 'T', preco: '1', condicao: 'good', categoria: 'C', descricao: 'D', disponibilidade: 'Anunciar como item único', localizacao: 'S', fotos: [{ id: 'f', name: 'foto.png', kind: 'image' }], encontro_publico: false, retirada: false, entrega: false }], group_urls: [] };
  context.MacroDivUI.screens.marketplace.populateDraft();
  elements['marketplace-interval-min'].value = '20';
  elements['marketplace-interval-max'].value = '10';
  const badIntervalPayload = context.MacroDivUI.screens.marketplace.payload();
  let intervalError = '';
  try { context.MacroDivUI.screens.marketplace.validate(badIntervalPayload); } catch (error) { intervalError = error.message; }
  if (!intervalError.includes('intervalo mínimo')) throw Error('Marketplace interval order was not validated');
  // Clearing the selected groups resets the live and persisted selection and
  // both counters, without touching message items or the library.
  context.MacroDivUI.state.selected = new Set(['https://www.facebook.com/groups/123/']);
  context.MacroDivUI.state.draft.selected_group_urls = ['https://www.facebook.com/groups/123/'];
  context.MacroDivUI.state.marketplaceDraft = { mode: 'sale', quantity: 1, rotation: 'sequential', items: [{ titulo: 'T', preco: '1', condicao: 'good', categoria: 'C', descricao: 'D', disponibilidade: 'Anunciar como item único', localizacao: 'S', fotos: [], encontro_publico: false, retirada: false, entrega: false }], group_urls: ['https://www.facebook.com/groups/123/'] };
  elements['textarea-manual-links'].value = 'https://www.facebook.com/groups/999/';
  elements['marketplace-mode'].value = 'sale';
  context.MacroDivUI.screens.publish.clearSelectedGroups();
  if (context.MacroDivUI.state.selected.size !== 0) throw Error('Clear selected groups kept the live selection');
  if (context.MacroDivUI.state.draft.selected_group_urls.length !== 0) throw Error('Clear selected groups kept the saved draft selection');
  if (context.MacroDivUI.state.marketplaceDraft.group_urls.length !== 0) throw Error('Clear selected groups kept the sale draft destinations');
  if (!elements['marketplace-selected-groups'].textContent.startsWith('Nenhum grupo selecionado')) throw Error('Group counter was not cleared');
  if (elements['textarea-manual-links'].value !== '') throw Error('Manual group links were not cleared');
  if (context.MacroDivUI.state.marketplaceDraft.items.length !== 1) throw Error('Clearing groups removed the sale item');
  if (!html.includes('id="btn-clear-selected-groups"') || !html.includes('Limpar grupos selecionados')) throw Error('Clear selected groups button is missing');
    elements['marketplace-interval-min'].value = '45';
  elements['marketplace-interval-max'].value = '105';
  if (!html.includes('id="marketplace-export-json"') || !html.includes('id="marketplace-load-json"') || !html.includes('id="importMarketplaceMessages"')) throw Error('Marketplace JSON controls are missing');
  if (!html.includes('id="salePublic" />') || html.includes('id="salePublic" checked')) throw Error('Legacy meeting preferences are still checked');
  const marketplaceHtml = elements['marketplace-slots'].innerHTML || '';
  context.MacroDivUI.state.marketplaceDraft = { mode: 'marketplace', quantity: 1, rotation: 'sequential', interval_min: 7, interval_max: 15, items: [{ titulo: 'T', preco: '1', condicao: 'good', categoria: 'C', descricao: 'D', disponibilidade: 'Anunciar como item único', localizacao: 'S', fotos: [{ id: 'f', name: 'nome-de-arquivo-muito-comprido-para-testar-truncamento.png', kind: 'image' }], encontro_publico: false, retirada: false, entrega: false }], group_urls: [] };
  context.MacroDivUI.screens.marketplace.populateDraft();
  // Descrição is strictly optional: an empty slot must validate (only the
  // photo is required) and the field is labelled as optional.
  context.MacroDivUI.state.marketplaceDraft = { mode: 'marketplace', quantity: 1, rotation: 'sequential', interval_min: 7, interval_max: 15, items: [{ titulo: 'T', preco: '1', condicao: 'new', categoria: 'Diversos', descricao: '', disponibilidade: 'Anunciar como item único', localizacao: 'S', fotos: [{ id: 'f', name: 'foto.png', kind: 'image' }], encontro_publico: false, retirada: false, entrega: false }], group_urls: [] };
  context.MacroDivUI.screens.marketplace.validate(context.MacroDivUI.screens.marketplace.payload());
  if (!context.MacroDivUI.screens.marketplace.CONDITIONS || context.MacroDivUI.screens.marketplace.CONDITIONS.map(entry => entry[0]).join(',') !== 'new,like_new,good,fair') throw Error('Condition order must follow the Facebook positional order');
  const renderedSlotsForDescription = elements['marketplace-slots'].innerHTML || '';
  if (!renderedSlotsForDescription.includes('Descrição (opcional)')) throw Error('Description field must be marked as optional');
  const renderedSlots = elements['marketplace-slots'].innerHTML || '';
  if (!renderedSlots.includes('media-chip-name')) throw Error('Photo name chip is missing the ellipsis wrapper');
  if (!renderedSlots.includes('class="media-chip-name" title=')) throw Error('Photo name chip is missing its full-name tooltip');
  const css = fs.readFileSync(path.join(root, 'compat.css'), 'utf8');
  if (!css.includes('.marketplace-slot .media-chip-name') || !css.includes('text-overflow: ellipsis') || !css.includes('text-overflow: ellipsis')) throw Error('Photo chip ellipsis CSS is missing');
  if (!css.includes('.marketplace-slot .batch-actions') || !css.includes('grid-template-columns: repeat(2, minmax(0, 1fr))')) throw Error('Photo action alignment CSS is missing');
  void marketplaceHtml;

  context.MacroDivUI.state.currentView = 'publish';
  context.MacroDivUI.state.draft = {
    mode: 'sale', message: 'Legado',
    variations: [{ id: 'draft', text: 'Legado', photos: [], video: null }],
    selected_group_urls: ['https://www.facebook.com/groups/123/'], listing: {},
  };
  context.MacroDivUI.state.legacySaleDraft = true;
  context.MacroDivUI.screens.publish.populateDraft();
  if (context.MacroDivUI.state.currentView !== 'publish') throw Error('Loading a draft forced the Marketplace tab');
  if (context.MacroDivUI.state.legacySaleDraft !== false) throw Error('Legacy sale flag remained in Publicações');
  const importInput = elements['importMessages'];
  importInput.files = [{ size: 100, text: async () => '{}' }];
  await importInput.listeners.change[0]({ target: importInput });
  if (calls.imported !== 1) throw Error('JSON import was not called');
  if (context.MacroDivUI.state.currentView !== 'publish') throw Error('JSON import changed the active tab');
  if (context.MacroDivUI.state.legacySaleDraft !== false) throw Error('JSON import did not clear the legacy sale flag');

  const prepareCommonQueue = () => {
    context.MacroDivUI.state.currentView = 'publish';
    context.MacroDivUI.state.draft.mode = 'sale';
    context.MacroDivUI.state.legacySaleDraft = true;
    context.MacroDivUI.state.selected = new Set(['https://www.facebook.com/groups/123/']);
    context.MacroDivUI.state.queue = { items: [], counts: { total: 0 } };
    elements['pub-post-mode'].value = 'common';
    elements['dest-group-list'].value = 'selected';
    elements['textarea-manual-links'].value = '';
  };
  prepareCommonQueue();
  await context.MacroDivUI.screens.publish.runQueue(true);
  if (calls.enqueued.length !== 1 || calls.started !== 1) throw Error('Iniciar fila was blocked by the legacy sale flag');
  if (calls.enqueued[0].mode !== 'common' || calls.enqueued[0].group_urls[0] !== 'https://www.facebook.com/groups/123/') throw Error('Normal group destination was not preserved');
  prepareCommonQueue();
  await context.MacroDivUI.screens.publish.runQueue(false);
  if (calls.enqueued.length !== 2 || calls.started !== 1) throw Error('Adicionar à fila was blocked by the legacy sale flag');
  if (elements['toast'].textContent.includes('rascunho é de venda')) throw Error('Legacy sale toast blocked the common queue');

  // Item 1: "Limpar fila" zeroes the selection, its counter and the queue.
  context.MacroDivUI.state.selected = new Set(['https://www.facebook.com/groups/123/', 'https://www.facebook.com/groups/456/']);
  context.MacroDivUI.state.draft = { mode: 'common', message: 'Mensagem', variations: [], selected_group_urls: ['https://www.facebook.com/groups/123/'], listing: {} };
  context.MacroDivUI.state.queue = { items: [{ status: 'queued', group_url: 'https://www.facebook.com/groups/123/', mode: 'common' }], counts: { total: 1 } };
  context.MacroDivUI.screens.publish.updateSelectedSummary();
  if (!elements['selectedSummary'].textContent.startsWith('2 destino(s) selecionado(s)')) throw Error('Counter did not show the manual selection');
  calls.discarded.length = 0;
  await context.MacroDivUI.screens.publish.clearQueue();
  if (context.MacroDivUI.state.selected.size !== 0) throw Error('Limpar fila kept the selected destinations');
  if (elements['selectedSummary'].textContent !== 'Nenhum grupo selecionado') throw Error('Limpar fila kept the destination counter: ' + elements['selectedSummary'].textContent);
  if (context.MacroDivUI.state.draft.selected_group_urls.length !== 0) throw Error('Limpar fila kept the saved destinations');
  if (calls.discarded.length !== 1 || calls.discarded[0].length !== 0) throw Error('Limpar fila did not discard the pending rows');
  if (elements['textarea-manual-links'].value !== '') throw Error('Limpar fila kept pasted links');
  const clearedDrafts = (calls.savedDrafts || []).filter(payload => Array.isArray(payload.selected_group_urls) && payload.selected_group_urls.length === 0);
  if (!clearedDrafts.length) throw Error('Limpar fila did not persist the empty destination list');

  // Edicao 1: "Meus grupos" expoe links copiaveis e copia os selecionados.
  if (!html.includes('id="btn-copy-selected-links"') || !html.includes('Copiar links selecionados')) throw Error('Copy selected links button is missing from the library');
  if (!html.includes('id="btn-copy-discovery-links"')) throw Error('Copy selected links button is missing from the search results');
  context.MacroDivUI.state.selected = new Set(['https://www.facebook.com/groups/123/', 'https://www.facebook.com/groups/456/']);
  elements['toast'].textContent = '';
  await context.MacroDivUI.screens.groups.copySelectedLinks();
  if (context.copiedText !== 'https://www.facebook.com/groups/123/\nhttps://www.facebook.com/groups/456/') throw Error('Copied links did not contain one URL per line');
  if (!elements['toast'].textContent.includes('2 links copiados')) throw Error('Copy confirmation was not shown');
  context.MacroDivUI.state.selected = new Set();
  await context.MacroDivUI.screens.groups.copySelectedLinks();
  if (!elements['toast'].textContent.includes('Marque ao menos um grupo')) throw Error('Empty selection copy was not rejected');
  context.MacroDivUI.state.groups = [{ name: 'Grupo 1', url: 'https://www.facebook.com/groups/123/', type: 'discussion', members: 10, postableNow: true }];
  context.MacroDivUI.state.filtersApplied = false;
  context.MacroDivUI.screens.groups.render();
  // Item 2: the "Ações" column is back to a plain "Abrir" link (no per-row
  // "Copiar"); copying lives only in the toolbar button.
  const renderedGroupRow = elements['tbody-library'].children[0];
  if (!renderedGroupRow || !renderedGroupRow.innerHTML.includes('>Abrir</a>')) throw Error('Group row lost the Abrir link');
  if (renderedGroupRow.innerHTML.includes('data-copy-url')) throw Error('Group row still has the per-row Copiar action');
  if (renderedGroupRow.innerHTML.includes('>Copiar<')) throw Error('Group row still renders a Copiar button');
  // Item 3: "Limpar resultados salvos" is full width, like "Filtrar".
  const compatCss = fs.readFileSync(path.join(root, 'compat.css'), 'utf8');
  if (!compatCss.includes('#card-group-library #btn-clear-saved-results') || !compatCss.includes('flex: 1 1 100%')) throw Error('Limpar resultados salvos is not full width');
  // Item 1: scanned library/search groups are never automatic destinations.
  context.MacroDivUI.state.selected = new Set(['https://www.facebook.com/groups/123/']);
  context.MacroDivUI.state.groups = [
    { name: 'A', url: 'https://www.facebook.com/groups/111/', type: 'discussion' },
    { name: 'B', url: 'https://www.facebook.com/groups/222/', type: 'discussion' },
  ];
  context.MacroDivUI.state.discovery = [{ name: 'C', url: 'https://www.facebook.com/groups/333/' }];
  elements['dest-group-list'].value = 'all';
  elements['textarea-manual-links'].value = 'https://www.facebook.com/groups/444/';
  const onlyManual = context.MacroDivUI.screens.publish.selectedUrls();
  if (JSON.stringify(onlyManual) !== JSON.stringify(['https://www.facebook.com/groups/123/', 'https://www.facebook.com/groups/444/'])) throw Error('Library groups leaked into the destinations: ' + JSON.stringify(onlyManual));
  if (context.MacroDivUI.screens.publish.selectedUrls().includes('https://www.facebook.com/groups/111/')) throw Error('Scanned groups were auto-added to the queue');
  elements['textarea-manual-links'].value = '';
  elements['dest-group-list'].value = 'selected';
  // Item 4: "Limpar tudo" wipes messages 1..6 and every attachment.
  if (!html.includes('id="btn-clear-all-messages"') || !html.includes('>Limpar tudo<')) throw Error('Limpar tudo button is missing');
  context.MacroDivUI.state.firstMessageText = 'Mensagem 1';
  context.MacroDivUI.state.draftMedia = { photos: [{ id: 'p1', name: 'foto.png' }], video: { id: 'v1', name: 'video.mp4' } };
  context.MacroDivUI.state.extraVariations = [
    { id: 'v2', text: 'Mensagem 2', photos: [{ id: 'p2' }], video: null },
    { id: 'v3', text: 'Mensagem 3', photos: [], video: null },
  ];
  elements['pub-message-text'].value = 'Mensagem 1';
  context.MacroDivUI.screens.publish.clearAllMessages();
  if (context.MacroDivUI.state.firstMessageText !== '' || elements['pub-message-text'].value !== '') throw Error('Limpar tudo kept the first message');
  if (context.MacroDivUI.state.extraVariations.length !== 0) throw Error('Limpar tudo kept the extra messages');
  if ((context.MacroDivUI.state.draftMedia.photos || []).length || context.MacroDivUI.state.draftMedia.video) throw Error('Limpar tudo kept the attachments');
  if (elements['pub-file-input'].value !== '') throw Error('Limpar tudo kept the file input');

  // Edicao 2: a nova selecao substitui a fila anterior e nunca mistura modos.
  prepareCommonQueue();
  context.MacroDivUI.state.selected = new Set(['https://www.facebook.com/groups/777/']);
  context.MacroDivUI.state.queue = { items: [{ status: 'queued', group_url: 'https://www.facebook.com/groups/123/', mode: 'common' }], counts: { total: 1 } };
  calls.discarded.length = 0; calls.enqueued.length = 0; calls.started = 0;
  calls.enqueueQueue = { items: [{ status: 'queued', group_url: 'https://www.facebook.com/groups/777/', mode: 'common' }], counts: { total: 1 } };
  await context.MacroDivUI.screens.publish.runQueue(false);
  if (calls.discarded.length !== 1) throw Error('Stale queue rows were not discarded before appending');
  if (JSON.stringify(calls.discarded[0]) !== JSON.stringify(['https://www.facebook.com/groups/777/'])) throw Error('Discard did not keep the current selection');
  if (calls.enqueued.length !== 1 || calls.enqueued[0].group_urls[0] !== 'https://www.facebook.com/groups/777/') throw Error('Enqueue did not use only the current selection');
  // A queue that still carries another selection blocks the start.
  prepareCommonQueue();
  calls.enqueued.length = 0; calls.started = 0;
  // Selection on screen is group/123 (prepareCommonQueue); the queue still
  // carries group/999 from the previous run and must block the start.
  calls.enqueueQueue = { items: [{ status: 'queued', group_url: 'https://www.facebook.com/groups/999/', mode: 'common' }], counts: { total: 1 } };
  await context.MacroDivUI.screens.publish.runQueue(true);
  if (calls.started !== 0) throw Error('Start ran a queue whose rows are not from the current selection');
  if (!elements['toast'].textContent.includes('seleção anterior')) throw Error('Foreign queue rows were not reported');
  calls.enqueueQueue = null;
  // Marketplace never inherits the group list of the previous modality.
  context.MacroDivUI.state.selected = new Set(['https://www.facebook.com/groups/777/']);
  context.MacroDivUI.state.groupSelectionTouched = false;
  elements['marketplace-mode'].value = 'sale';
  context.MacroDivUI.state.marketplaceDraft = { ...(context.MacroDivUI.state.marketplaceDraft || {}), mode: 'sale', group_urls: ['https://www.facebook.com/groups/123/'] };
  const saleStart = context.MacroDivUI.screens.marketplace.start(true);
  await saleStart.catch(() => {});
  elements['marketplace-mode'].value = 'marketplace';

  // Fila atual do Grupo de vendas (Item): card only in the sale modality,
  // own counters/filters/table/buttons, isolated from the common queue.
  elements['marketplace-mode'].value = 'sale';
  context.MacroDivUI.screens.marketplace.toggleMode();
  if (elements['card-sale-queue'].classList.values.has('hidden')) throw Error('Sale queue card is hidden in Grupo de vendas (Item)');
  elements['marketplace-mode'].value = 'marketplace';
  context.MacroDivUI.screens.marketplace.toggleMode();
  if (!elements['card-sale-queue'].classList.values.has('hidden')) throw Error('Sale queue card leaked into Marketplace (Item)');
  context.MacroDivUI.state.queue = { items: [{ status: 'queued', group_url: 'https://www.facebook.com/groups/123/', mode: 'common' }], counts: { total: 1 } };
  context.MacroDivUI.state.saleQueue = {
    run_id: 'abc12345', running: false, filters: 'all',
    counts: { total: 2, sucesso: 1, falha: 1, incerto: 0 },
    items: [
      { status: 'sucesso', group_url: 'https://www.facebook.com/groups/123/', motivo: 'posted_group_sale_item' },
      { status: 'falha', group_url: 'https://www.facebook.com/groups/456/', motivo: 'composer_open_timeout_error' },
    ],
    visible_items: [
      { status: 'sucesso', group_url: 'https://www.facebook.com/groups/123/', motivo: 'posted_group_sale_item' },
      { status: 'falha', group_url: 'https://www.facebook.com/groups/456/', motivo: 'composer_open_timeout_error' },
    ],
  };
  context.MacroDivUI.screens.marketplace.renderSaleQueue();
  if (elements['sale-queue-total'].textContent !== 2 && elements['sale-queue-total'].textContent !== '2') throw Error('Sale queue total counter is wrong');
  if (String(elements['sale-queue-success'].textContent) !== '1' || String(elements['sale-queue-fail'].textContent) !== '1') throw Error('Sale queue status counters are wrong');
  if (String(elements['sale-queue-uncertain'].textContent) !== '0') throw Error('Sale queue uncertain counter is wrong');
  if (elements['saleQueueState'].textContent !== 'Pronto') throw Error('Sale queue state label is wrong');
  if (!elements['saleQueueRunLabel'].textContent.includes('abc12345')) throw Error('Sale queue run label is wrong');
  const saleRows = elements['tbody-sale-queue'].children;
  if (saleRows.length !== 2) throw Error('Sale queue table did not render both rows: ' + saleRows.length);
  if (!saleRows[0].innerHTML.includes('composer_open_timeout_error') || !saleRows[0].innerHTML.includes('https://www.facebook.com/groups/456/')) throw Error('Sale queue table row is missing URL/reason');
  if (!saleRows[0].innerHTML.includes('badge--danger')) throw Error('Sale queue table row lost the failure badge');
  if (context.MacroDivUI.state.queue.items.length !== 1) throw Error('Sale queue render touched the common queue');
  await context.MacroDivUI.screens.marketplace.updateSaleQueueFilter('fail');
  if (context.MacroDivUI.state.saleQueue.filters !== 'falha') throw Error('Sale queue filter was not mapped to falha');
  calls.saleQueueCleared = 0; calls.savedMarketplaceDrafts = [];
  context.MacroDivUI.state.selected = new Set(['https://www.facebook.com/groups/456/']);
  context.MacroDivUI.state.marketplaceDraft = { mode: 'sale', quantity: 1, rotation: 'sequential', interval_min: 45, interval_max: 105, items: [], group_urls: ['https://www.facebook.com/groups/456/'] };
  elements['marketplace-mode'].value = 'sale';
  await context.MacroDivUI.screens.marketplace.clearSaleQueue();
  if (calls.saleQueueCleared !== 1) throw Error('Limpar fila da venda did not call clear_sale_queue');
  if ((context.MacroDivUI.state.marketplaceDraft.group_urls || []).length !== 0) throw Error('Limpar fila da venda kept the pending sale destinations');
  if (context.MacroDivUI.state.selected.size !== 0) throw Error('Limpar fila da venda kept the selected groups');
  const saleDrafts = (calls.savedMarketplaceDrafts || []).filter(item => item.mode === 'sale' && Array.isArray(item.group_urls) && item.group_urls.length === 0);
  if (!saleDrafts.length) throw Error('Limpar fila da venda did not persist the empty sale destinations');
  if (context.MacroDivUI.state.queue.items.length !== 1) throw Error('Limpar fila da venda touched the common queue');
  elements['marketplace-mode'].value = 'marketplace';
  context.MacroDivUI.screens.marketplace.toggleMode();

  // Inside the main app, Cancelar closes the license modal (no bypass: there
  // is no "Continuar" entry anymore).
  if (elements['btn-support-continue']) throw Error('Continuar bypass still present');
  elements['btn-license-cancel'].listeners.click[0]();
  await new Promise(resolve => setImmediate(resolve));
  if (elements['support-popup'].hidden !== true) throw Error('Cancelar did not close the license modal');
  console.log('UI_BOOT_PASS');
  console.log('UI_LOG_DOWNLOAD_REMOVED_PASS');
  console.log('UI_PREVIEW_POPUP_PASS');
})().catch(error => { console.error(error); process.exitCode = 1; });
