/* Optional Node smoke test; the desktop itself does not require Node. */
const fs = require('fs');
const vm = require('vm');
const path = require('path');
const dir = path.join(__dirname, '..', 'macrodiv', 'page');
const context = {
  console, URL, setTimeout, clearTimeout,
  Event: function () {}, InputEvent: function () {}, MouseEvent: function () {}, PointerEvent: function () {},
  document: { querySelector: () => null, querySelectorAll: () => [], body: {} },
  location: { href: 'https://www.facebook.com/groups/1/', pathname: '/groups/1/' },
  getComputedStyle: () => ({ display: 'block', visibility: 'visible', opacity: '1' }),
};
context.globalThis = context;
context.window = context;
vm.createContext(context);
for (const name of ['shared.js', 'verification.js', 'evidence.js', 'feed-reader.js', 'dom.js', 'collector_runtime.js', 'group_type.js']) {
  vm.runInContext(fs.readFileSync(path.join(dir, name), 'utf8'), context, { filename: name });
}
for (const name of ['II', 'IIVerification', 'IIEvidence', 'IIFeedReader', 'MacroDiv', 'MacroDivCollector', 'MacroDivGroupType']) {
  if (!context[name]) throw Error('missing global ' + name);
}
for (const name of ['findComposer', 'findSaleRoot', 'findPublish', 'mediaCounts', 'preflight']) {
  if (typeof context.MacroDiv[name] !== 'function') throw Error('missing MacroDiv.' + name);
}
console.log('RUNTIME_GLOBALS_PASS');
