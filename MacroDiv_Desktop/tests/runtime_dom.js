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

// Regression for the real log shape: an inert dialog precedes the visible
// "Criar post" dialog. DOM order must not choose the empty editor.
const emptyDialog = new Element('', 'dialog');
const emptyEditor = new Element('', 'dialogEditor');
emptyEditor.dialog = emptyDialog;
emptyDialog.editor = emptyEditor;
const originalQuerySelectorAll = document.querySelectorAll;
document.querySelectorAll = selector => {
  if (selector === '[role="dialog"]') return [emptyDialog, dialog];
  if (selector === '[contenteditable="true"],textarea,input[type="text"]') return [background, emptyEditor, active];
  return originalQuerySelectorAll(selector);
};
const scoped = context.MacroDiv.findComposer();
if (!scoped || scoped.editor !== active || scoped.root !== dialog) throw Error('inert dialog captured the composer scope');
if (context.MacroDiv.activeComposerDialog() !== dialog) throw Error('active Composer dialog is not Criar post');
const multipleState = context.MacroDiv.dialogState();
if (multipleState.count !== 2 || multipleState.composerCount !== 1 || !multipleState.activeComposer || !multipleState.composer) {
  throw Error('bad multiple-dialog state ' + JSON.stringify(multipleState));
}
if (multipleState.urls.join('|') !== '|Criar post') throw Error('dialog diagnostics changed');
console.log('DOM_MULTIPLE_DIALOGS_PASS');

// A plain text title is also valid; it must not depend on aria-label.
const plainTitle = new Element('Criar post', 'plainTitle');
plainTitle.getAttribute = () => null;
const originalDialogQuery = dialog.querySelectorAll.bind(dialog);
dialog.innerText = '';
dialog.textContent = '';
dialog.querySelectorAll = selector => {
  if (selector === 'div,span,p,h1,h2,h3,[role="heading"]') return [plainTitle];
  return originalDialogQuery(selector);
};
const plainTitleComposer = context.MacroDiv.findComposer();
if (!plainTitleComposer || plainTitleComposer.root !== dialog) throw Error('plain dialog title was not recognized');
console.log('DOM_PLAIN_TITLE_PASS');
