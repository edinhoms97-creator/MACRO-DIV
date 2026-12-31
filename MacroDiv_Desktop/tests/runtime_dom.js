/* Behavioral smoke for active-dialog composer detection (no Facebook required). */
const fs = require('fs');
const vm = require('vm');

class Element {
  constructor(label = '', kind = '') {
    this.innerText = label;
    this.textContent = label;
    this.kind = kind;
    this.disabled = false;
    this.isConnected = true;
    this.parentElement = null;
  }
  getClientRects() { return [{}]; }
  getAttribute(name) { return name === 'aria-label' ? this.innerText : null; }
  closest(selector) {
    if (selector.includes('button,a[href]') && this.kind === 'opener') return this;
    if (selector === '[role="dialog"]') return this.kind === 'dialogEditor' ? this.dialog : null;
    return null;
  }
  matches(selector) {
    if (selector === '[contenteditable="true"],textarea') return this.kind === 'dialogEditor' || this.kind === 'backgroundEditor';
    if (selector === '[contenteditable="true"][role="textbox"]') return this.kind === 'dialogEditor';
    if (selector === 'main,[role="main"]') return this.kind === 'main';
    return false;
  }
  querySelectorAll(selector) {
    if (this.kind === 'dialog' && selector === '[contenteditable="true"],textarea') return [this.editor];
    if (this.kind === 'main' && selector.includes('button,[role="button"]')) return [this.opener];
    return [];
  }
  querySelector(selector) {
    if (this.kind === 'dialog' && selector === '[contenteditable="true"],textarea') return this.editor;
    return null;
  }
  contains(other) {
    return this.kind === 'main' ? other === this.editor || other === this.opener : this.kind === 'dialog' ? other === this.editor : false;
  }
}

const main = new Element('Grupo', 'main');
const opener = new Element('Criar post', 'opener');
main.opener = opener;
const dialog = new Element('Criar post', 'dialog');
const background = new Element('Escreva algo', 'backgroundEditor');
background.parentElement = main;
main.editor = background;
const active = new Element('', 'dialogEditor');
active.dialog = dialog;
dialog.editor = active;
const document = {
  body: {},
  querySelectorAll(selector) {
    if (selector === '[contenteditable="true"],textarea,input[type="text"]') return [background, active];
    if (selector === '[role="dialog"]') return [dialog];
    return [];
  },
  querySelector: () => main,
};
const context = {
  document,
  location: { href: 'https://www.facebook.com/groups/1/', pathname: '/groups/1/' },
  getComputedStyle: () => ({ display: 'block', visibility: 'visible', opacity: '1' }),
  URL, console,
};
context.globalThis = context;
context.window = context;
vm.createContext(context);
vm.runInContext(fs.readFileSync(require('path').join(__dirname, '..', 'macrodiv', 'page', 'dom.js'), 'utf8'), context);

if (context.MacroDiv.findOpener(main) !== opener) throw Error('Criar post opener was not recognized');
const found = context.MacroDiv.findComposer();
if (!found || found.editor !== active || found.root !== dialog) throw Error('active dialog composer was not selected');
if (context.MacroDiv.composerRoot(active) !== dialog) throw Error('composer root changed');
const state = context.MacroDiv.dialogState();
if (state.count !== 1 || !state.open || state.closed || state.reason !== 'dialog_open' || !state.composer) {
  throw Error('bad dialog state ' + JSON.stringify(state));
}
console.log('DOM_ACTIVE_DIALOG_PASS');
