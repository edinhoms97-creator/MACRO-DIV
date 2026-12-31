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
if (context.MacroDiv.runtimeVersion !== 'active-dialog-v2' || context.IIEvidence.runtimeVersion !== 'identity-active-dialog-v2') {
  throw Error('runtime contract version mismatch');
}
for (const name of ['findComposer', 'findSaleRoot', 'findPublish', 'mediaCounts', 'preflight', 'modalDiagnostics', 'isActiveComposerRoot', 'isActiveComposerEditor', 'isActiveComposerControl']) {
  if (typeof context.MacroDiv[name] !== 'function') throw Error('missing MacroDiv.' + name);
}
const monitorOptions = {
  message: 'mensagem', destination: 'https://www.facebook.com/groups/1/',
  composerOpen: () => false, requireIdentity: true,
};
let fallbackMonitorRejected = false;
try {
  context.IIEvidence.createMonitor({ ...monitorOptions, allowMissingIdentity: true });
} catch {
  fallbackMonitorRejected = true;
}
if (!fallbackMonitorRejected) throw Error('missing-identity fallback was accepted');
let strictMonitorRejected = false;
try {
  context.IIEvidence.createMonitor(monitorOptions);
} catch {
  strictMonitorRejected = true;
}
if (!strictMonitorRejected) throw Error('strict identity barrier was removed');
const commonMonitor = context.IIEvidence.createMonitor({
  ...monitorOptions, kind: 'common', authorUrl: 'https://www.facebook.com/profile.php?id=123456',
});
const commonContext = commonMonitor.context();
if (commonContext.kind !== 'common' || commonContext.requireIdentity !== true) throw Error('common verification context lost identity rules');
const saleMonitor = context.IIEvidence.createMonitor({ ...monitorOptions, kind: 'sale', requireIdentity: false });
const saleContext = saleMonitor.context();
if (saleContext.kind !== 'sale' || saleContext.requireIdentity !== false) throw Error('sale verification context changed');
console.log('RUNTIME_GLOBALS_PASS');
console.log('RUNTIME_IDENTITY_STRICT_PASS');

(async () => {
  const unknown = await context.IIEvidence.recheck({
    message: 'mensagem', destination: 'https://www.facebook.com/groups/1/',
    verification: { schema: 1, baseline: { complete: true }, submittedAt: Date.now() },
  });
  if (unknown.status !== 'incerto') throw Error('ambiguous verification context was accepted');
  console.log('RUNTIME_RECHECK_STRICT_PASS');
})().catch(error => { console.error(error); process.exitCode = 1; });
