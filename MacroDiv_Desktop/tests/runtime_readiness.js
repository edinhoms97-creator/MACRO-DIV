/* Behavioral smoke for the Python-supplied page readiness function. */
const fs = require('fs');
const vm = require('vm');
const source = fs.readFileSync(require('path').join(__dirname, '..', 'macrodiv', 'readiness.py'), 'utf8');
const script = source.match(/PAGE_READY_SCRIPT = r"""([\s\S]*?)"""/)[1];

function element(label = '', extra = {}) {
  return {
    isConnected: true, innerText: label, textContent: label,
    getClientRects: () => [{}], closest: () => null, getAttribute: () => null,
    querySelectorAll: () => [], querySelector: () => null, ...extra,
  };
}
function contextFor(main, dialogs, controls, editors) {
  const document = {
    readyState: 'complete', body: {},
    querySelector: selector => selector.includes('main') ? main : null,
    querySelectorAll(selector) {
      if (selector === '[role="dialog"]') return dialogs;
      if (selector.includes('button,a[href]')) return controls;
      if (selector === '[contenteditable="true"],textarea') return editors;
      return [];
    },
  };
  const context = {
    document, location: { href: 'https://www.facebook.com/groups/1/' },
    getComputedStyle: () => ({ display: 'block', visibility: 'visible', opacity: '1' }),
    Date, JSON, console,
  };
  vm.createContext(context);
  context.ready = vm.runInContext('(' + script + ')', context);
  return context;
}
function age(context) {
  vm.runInContext('globalThis.__macroDivPageReadiness.since -= 600', context);
}

let main = element('Grupo', { querySelectorAll: () => [], querySelector: () => null });
const opener = element('Criar post');
let context = contextFor(main, [], [opener], []);
if (context.ready({ mode: 'composer' }) !== false) throw Error('first snapshot should be pending');
age(context);
if (context.ready({ mode: 'composer' }) !== true) throw Error('stable Criar post trigger was not accepted');

const spinner = element();
main = element('Grupo', {
  querySelectorAll: selector => selector.includes('progressbar') ? [spinner] : [],
  querySelector: () => null,
});
context = contextFor(main, [], [opener], []);
if (context.ready({ mode: 'composer' }) !== false) throw Error('skeleton/spinner did not block');

const dialog = element('Criar post', { querySelectorAll: () => [], querySelector: () => null });
const editor = element('texto', { closest: selector => selector === '[role="dialog"]' ? dialog : null });
context = contextFor(null, [dialog], [], [editor]);
if (context.ready({ mode: 'composer' }) !== false) throw Error('dialog first snapshot should be pending');
age(context);
if (context.ready({ mode: 'composer' }) !== true) throw Error('active dialog composer was not accepted');
console.log('READINESS_DOM_PASS');
