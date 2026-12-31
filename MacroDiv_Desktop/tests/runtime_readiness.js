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
  vm.runInContext('if (globalThis.__macroDivPageReadiness) globalThis.__macroDivPageReadiness.since -= 600', context);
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

// A long message must not hide an explicit accessible dialog title.
const labelledDialog = element('x'.repeat(220), {
  querySelectorAll: () => [], querySelector: () => null,
  getAttribute: name => name === 'aria-label' ? 'Criar post' : null,
});
const labelledEditor = element('texto', { closest: selector => selector === '[role="dialog"]' ? labelledDialog : null });
context = contextFor(null, [labelledDialog], [], [labelledEditor]);
if (context.ready({ mode: 'composer' }) !== false) throw Error('labelled dialog first snapshot should be pending');
age(context);
if (context.ready({ mode: 'composer' }) !== true) throw Error('explicit dialog title was hidden by long content');

// A feed editor is not a composer-ready signal, even without any dialog.
main = element('Grupo', { querySelectorAll: () => [], querySelector: () => null });
const inlineEditor = element('Escreva algo');
context = contextFor(main, [], [], [inlineEditor]);
age(context);
if (context.ready({ mode: 'composer' }) !== false) throw Error('inline feed editor was accepted as ready');

// A comment inside a titled dialog must not satisfy the composer barrier.
const commentDialog = element('Criar post', { querySelectorAll: () => [], querySelector: () => null });
const commentEditor = element('Comentar', {
  closest: selector => selector === '[role="dialog"]' ? commentDialog :
    selector.includes('[role="comment"]') ? { role: 'comment' } : null,
});
context = contextFor(null, [commentDialog], [], [commentEditor]);
age(context);
if (context.ready({ mode: 'composer' }) !== false) throw Error('comment editor was accepted as ready');
console.log('READINESS_DOM_PASS');
