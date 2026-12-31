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
if (context.MacroDiv.runtimeVersion !== 'modal-recovery-v1' || context.IIEvidence.runtimeVersion !== 'identity-fallback-v1') {
  throw Error('runtime contract version mismatch');
}
for (const name of ['findComposer', 'findSaleRoot', 'findPublish', 'mediaCounts', 'preflight', 'modalDiagnostics']) {
  if (typeof context.MacroDiv[name] !== 'function') throw Error('missing MacroDiv.' + name);
}
const monitorOptions = {
  message: 'mensagem', destination: 'https://www.facebook.com/groups/1/',
  composerOpen: () => false, requireIdentity: true,
};
context.IIEvidence.createMonitor({ ...monitorOptions, allowMissingIdentity: true });
let strictMonitorRejected = false;
try {
  context.IIEvidence.createMonitor(monitorOptions);
} catch {
  strictMonitorRejected = true;
}
if (!strictMonitorRejected) throw Error('strict identity barrier was removed');
console.log('RUNTIME_GLOBALS_PASS');
console.log('RUNTIME_IDENTITY_FALLBACK_PASS');
