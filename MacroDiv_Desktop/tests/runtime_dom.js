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
    if (selector.includes('button,a[href]') && (this.kind === 'opener' || this.kind === 'publish')) return this;
    if (selector === '[role="dialog"]') return (this.kind === 'dialogEditor' || this.kind === 'publish') ? this.dialog : null;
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
    if (this.kind === 'dialog' && selector.includes('button,[role="button"]')) return this.publish ? [this.publish] : [];
    if (this.kind === 'main' && selector.includes('button,[role="button"]')) return [this.opener];
    return [];
  }
  querySelector(selector) {
    if (this.kind === 'dialog' && selector === '[contenteditable="true"],textarea') return this.editor;
    return null;
  }
  contains(other) {
    if (this.kind === 'main') return other === this.editor || other === this.opener;
    if (this.kind === 'dialog') return other === this.editor || other === this.publish;
    return false;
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
  if (selector === 'div,span,p,h1,h2,h3,[role="heading"]' || selector === '[aria-label],[role="heading"],h1,h2,h3') return [plainTitle];
  return originalDialogQuery(selector);
};
const plainTitleComposer = context.MacroDiv.findComposer();
if (!plainTitleComposer || plainTitleComposer.root !== dialog) throw Error('plain dialog title was not recognized');
console.log('DOM_PLAIN_TITLE_PASS');

// A visible but empty overlay with Postar must not outrank the filled composer.
const postButton = new Element('Postar', 'publish');
postButton.dialog = dialog;
dialog.publish = postButton;
const emptyPostButton = new Element('Postar', 'publish');
emptyPostButton.dialog = emptyDialog;
emptyDialog.publish = emptyPostButton;
emptyDialog.innerText = 'Criar post';
emptyDialog.textContent = 'Criar post';
active.innerText = 'mensagem';
active.textContent = 'mensagem';
const recoveryComposer = context.MacroDiv.findComposer();
if (!recoveryComposer || recoveryComposer.root !== dialog || recoveryComposer.editor !== active) {
  throw Error('filled composer did not outrank empty overlay');
}
const recoveryState = context.MacroDiv.dialogState();
if (recoveryState.count !== 2 || recoveryState.blockingComposerCount !== 1 || !recoveryState.activeComposer) {
  throw Error('empty overlay was counted as a blocking composer ' + JSON.stringify(recoveryState));
}
const diagnostics = context.MacroDiv.modalDiagnostics();
if (diagnostics.modal_count !== 2 || !diagnostics.composer_found || !diagnostics.post_btn_enabled ||
    !diagnostics.editor_filled || !diagnostics.active_composer || !diagnostics.create_post_dialog ||
    !diagnostics.dialog_labels.includes('criar post')) {
  throw Error('bad modal diagnostics ' + JSON.stringify(diagnostics));
}
console.log('DOM_MODAL_RECOVERY_PASS');

// Two filled composers are not resolved by DOM order or by a ready button.
emptyEditor.innerText = 'outro rascunho';
emptyEditor.textContent = 'outro rascunho';
if (context.MacroDiv.findComposer() !== null) throw Error('two filled composers were guessed');
if (context.MacroDiv.dialogState().blockingComposerCount !== 2) {
  throw Error('two filled composers were not kept as a safety barrier');
}
console.log('DOM_TWO_FILLED_COMPOSERS_PASS');

// Without an active dialog composer, never fall back to the feed behind even
// an empty visible dialog.
const inertOnlyDialog = new Element('', 'dialog');
document.querySelectorAll = selector => {
  if (selector === '[role="dialog"]') return [inertOnlyDialog];
  if (selector === '[contenteditable="true"],textarea,input[type="text"]') return [background];
  return originalQuerySelectorAll(selector);
};
if (context.MacroDiv.findComposer() !== null) throw Error('inline composer was selected behind a visible dialog');
console.log('DOM_INLINE_BEHIND_DIALOG_PASS');

// No dialog means no composer at all: a feed contenteditable is not a fallback.
document.querySelectorAll = selector => {
  if (selector === '[role="dialog"]') return [];
  if (selector === '[contenteditable="true"],textarea,input[type="text"]') return [background];
  return [];
};
if (context.MacroDiv.findComposer() !== null) throw Error('feed editor became a composer without a dialog');
if (context.MacroDiv.composerRoot(background) !== null) throw Error('feed editor root escaped the dialog barrier');
console.log('DOM_FEED_WITHOUT_DIALOG_BLOCKED_PASS');

// A titled dialog must not promote a comment editor as its post composer.
const commentDialog = new Element('Criar post', 'dialog');
const commentEditor = new Element('Comentar', 'backgroundEditor');
commentEditor.closest = selector => {
  if (selector === '[role="dialog"]') return commentDialog;
  if (selector.includes('[role="comment"]')) return { role: 'comment' };
  return null;
};
commentDialog.querySelectorAll = selector => {
  if (selector === '[contenteditable="true"],textarea') return [commentEditor];
  return [];
};
document.querySelectorAll = selector => {
  if (selector === '[role="dialog"]') return [commentDialog];
  if (selector === '[contenteditable="true"],textarea,input[type="text"]') return [background, commentEditor];
  return [];
};
if (context.MacroDiv.findComposer() !== null) throw Error('comment editor became a post composer');
if (context.MacroDiv.composerRoot(commentEditor) !== null) throw Error('comment root escaped the dialog barrier');
console.log('DOM_COMMENT_EDITOR_BLOCKED_PASS');

// Attachment inputs follow the same active-dialog boundary.
const fileDialog = new Element('Criar post', 'dialog');
const fileEditor = new Element('mensagem', 'dialogEditor');
const filePublish = new Element('Postar', 'publish');
fileEditor.dialog = fileDialog;
fileDialog.editor = fileEditor;
filePublish.dialog = fileDialog;
fileDialog.publish = filePublish;
fileDialog.matches = selector => selector === '[role="dialog"]';
fileDialog.closest = selector => selector === '[role="dialog"]' ? fileDialog : null;
fileDialog.querySelectorAll = selector => {
  if (selector === '[contenteditable="true"],textarea') return [fileEditor];
  if (selector.includes('button,[role="button"]')) return [filePublish];
  return [];
};
fileEditor.closest = selector => selector === '[role="dialog"]' ? fileDialog : null;
filePublish.closest = selector => {
  if (selector === '[role="dialog"]') return fileDialog;
  if (selector.includes('button,a[href]')) return filePublish;
  return null;
};
const makeFileInput = target => {
  const input = new Element('', 'fileInput');
  input.type = 'file'; input.accept = 'image/*'; input.disabled = false;
  input.closest = selector => selector === '[role="dialog"]' ? target : null;
  input.getAttribute = name => name === 'aria-label' ? '' : null;
  return input;
};
const insideInput = makeFileInput(fileDialog);
const feedInput = makeFileInput(null);
document.querySelectorAll = selector => {
  if (selector === '[role="dialog"]') return [fileDialog];
  if (selector === '[contenteditable="true"],textarea,input[type="text"]') return [fileEditor];
  if (selector === 'input[type="file"]') return [insideInput, feedInput];
  return [];
};
const allowedInputs = context.MacroDiv.fileInputs('image', fileDialog, true);
if (allowedInputs.length !== 1 || allowedInputs[0].input !== insideInput) {
  throw Error('attachment input escaped the active dialog ' + JSON.stringify(allowedInputs));
}
if (context.MacroDiv.fileInputs('image', background, true).length !== 0) {
  throw Error('feed attachment input was accepted without a dialog');
}
console.log('DOM_ATTACHMENT_DIALOG_BOUNDARY_PASS');
