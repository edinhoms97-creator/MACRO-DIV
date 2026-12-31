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
  cookies: { count: 0 }, group_scan: { running: false, message: 'ok' },
};
const api = {
  get_boot_state: async () => ({ ok: true, settings: fixture.settings, draft: fixture.draft }),
  get_state: async () => ({ ok: true, ...fixture }),
  get_queue: async filters => ({
    ok: true,
    queue: { ...fixture.queue, items: fixture.queue.items.filter(item => filters.status === 'all' || item.status === filters.status) },
  }),
  filter_groups: async items => ({ ok: true, items }),
  get_log_entries: async () => ({ ok: true, items: [], txt: '', jsonl: '' }),
  get_preview_media: async reference => ({ ok: true, preview: { kind: 'image', name: reference.name, src: 'data:image/png;base64,AA==' } }),
  get_link_thumbnail: async () => ({ ok: true, thumbnail: null }),
};
const context = {
  console, document, URL, Set, Map, Date, Math, JSON, String, Number, Boolean, Array, Object, Promise, Error, TypeError,
  FileReader: function () {}, navigator: { clipboard: { writeText: async value => { context.copiedText = value; } } }, setTimeout: () => 1, clearTimeout: () => {}, setInterval: () => 1, confirm: () => true,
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
  if (elements['support-popup'].hidden !== false) throw Error('initial support popup was not shown');
  context.MacroDivUI.state.draftMedia = { photos: [{ id: 'preview-test', name: 'foto.png', kind: 'image' }], video: null };
  context.MacroDivUI.screens.publish.updatePreview();
  await new Promise(resolve => setImmediate(resolve));
  if (!elements['fb-preview-media'].innerHTML.includes('<img')) throw Error('attachment was not rendered in preview');
  context.MacroDivUI.screens.publish.renderMediaPreview();
  context.MacroDivUI.screens.publish.removeMedia('photo', 0);
  if (context.MacroDivUI.state.draftMedia.photos.length !== 0) throw Error('attachment removal did not clear the draft photo');
  await context.MacroDivUI.screens.settings.openSupportFromPopup();
  if (!elements['mp-popup-feedback'].textContent.includes('Mercado Pago')) throw Error('Mercado Pago popup action missing');
  await context.MacroDivUI.screens.settings.copyPixKey();
  if (context.copiedText !== '11913028882') throw Error('PIX copy action was not preserved');
  if (!elements['pix-copy-feedback'].textContent.includes('11913028882')) throw Error('PIX feedback missing');
  if (!context.MacroDivUI.screens.marketplace || typeof context.MacroDivUI.screens.marketplace.start !== 'function') throw Error('Marketplace screen missing');
  context.MacroDivUI.state.selected = new Set(['https://www.facebook.com/groups/123/']);
  elements['textarea-manual-links'].value = 'https://www.facebook.com/groups/999/';
  elements['dest-group-list'].value = 'all';
  elements['marketplace-mode'].value = 'sale';
  const salePayload = context.MacroDivUI.screens.marketplace.payload();
  if (JSON.stringify(salePayload.group_urls) !== JSON.stringify(['https://www.facebook.com/groups/123/'])) throw Error('Sale inherited a non-selected group destination');
  if (salePayload.items[0].encontro_publico !== true || salePayload.items[0].retirada !== true || salePayload.items[0].entrega !== true) throw Error('Meeting preferences did not default to checked');
  elements['marketplace-mode'].value = 'marketplace';
  if (context.MacroDivUI.screens.marketplace.payload().group_urls.length !== 0) throw Error('Marketplace payload inherited group destinations');
  elements['btn-support-continue'].listeners.click[0]();
  if (elements['support-popup'].hidden !== true) throw Error('Continue did not close popup');
  console.log('UI_BOOT_PASS');
  console.log('UI_LOG_DOWNLOAD_REMOVED_PASS');
  console.log('UI_PREVIEW_POPUP_PASS');
})().catch(error => { console.error(error); process.exitCode = 1; });
