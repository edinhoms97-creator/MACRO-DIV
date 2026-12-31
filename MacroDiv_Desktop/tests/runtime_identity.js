/* Identity fallback smoke: a visible profile link may be mounted after the editor. */
const fs = require('fs');
const vm = require('vm');

function element(extra = {}) {
  return {
    isConnected: true,
    innerText: '',
    textContent: '',
    getClientRects: () => [{}],
    closest: () => null,
    getAttribute: () => null,
    querySelectorAll: () => [],
    matches: () => false,
    ...extra,
  };
}

const editor = element({
  innerText: 'Escreva algo',
  getAttribute: name => name === 'aria-label' ? 'Escreva algo' : null,
  matches: selector => selector === '[contenteditable="true"][role="textbox"]',
});
const image = element({ src: 'https://scontent.fbcdn.net/v/profile.jpg' });
const profileLink = element({
  href: 'https://www.facebook.com/profile.php?id=123456',
  getAttribute: name => name === 'aria-label' ? 'seu perfil' : null,
  querySelectorAll: selector => selector === 'img,image,[role="img"]' ? [image] : [],
});
const root = element({
  querySelectorAll: selector => {
    if (selector === '[contenteditable="true"],textarea,input[type="text"]') return [editor];
    if (selector === '*') return [editor]; // no author header before the editor
    if (selector === 'a[href]') return [profileLink];
    if (selector === 'img,image,[role="img"]') return [image];
    return [];
  },
});

const dialog = root;
dialog.matches = selector => selector === '[role="dialog"]';
dialog.closest = selector => selector === '[role="dialog"]' ? dialog : null;

const context = {
  console, URL, Date, Set, Map, Math, JSON, String, Number, Boolean, Array, Object,
  location: { href: 'https://www.facebook.com/groups/1/' },
  document: {},
  MacroDiv: {
    activeComposerDialog: () => dialog,
    findComposer: () => ({ editor, root: dialog }),
    isActiveComposerEditor: element => element === editor,
  },
  getComputedStyle: () => ({ display: 'block', visibility: 'visible', opacity: '1' }),
  IIEvidence: {
    norm: value => String(value ?? '').normalize('NFD').replace(/[\u0300-\u036f\u200B-\u200D\uFEFF]/g, '').replace(/\s+/g, ' ').trim().toLowerCase(),
    textOf: element => String(element?.innerText || element?.textContent || ''),
  },
};
context.globalThis = context;
context.window = context;
vm.createContext(context);
vm.runInContext(fs.readFileSync(require('path').join(__dirname, '..', 'macrodiv', 'page', 'feed-reader.js'), 'utf8'), context);

const identity = context.IIFeedReader.identity(root);
if (!context.IIFeedReader.identityReady(identity)) throw Error('profile fallback was not accepted: ' + JSON.stringify(identity));
if (identity.source !== 'composer_profile_fallback' || !identity.authorUrl.includes('123456')) {
  throw Error('wrong fallback identity ' + JSON.stringify(identity));
}
const outsideIdentity = context.IIFeedReader.identity(element());
if (!outsideIdentity.diagnostic || outsideIdentity.diagnostic.reason !== 'dialog_missing') {
  throw Error('identity escaped the active dialog ' + JSON.stringify(outsideIdentity));
}
context.MacroDiv.findComposer = () => null;
const unvalidatedIdentity = context.IIFeedReader.identity(root);
if (!unvalidatedIdentity.diagnostic || unvalidatedIdentity.diagnostic.reason !== 'editor_missing') {
  throw Error('identity bypassed the validated composer ' + JSON.stringify(unvalidatedIdentity));
}
context.MacroDiv.findComposer = () => ({ editor, root: dialog });
console.log('IDENTITY_DIALOG_FALLBACK_PASS');
console.log('IDENTITY_OUTSIDE_DIALOG_BLOCKED_PASS');
console.log('IDENTITY_VALIDATED_EDITOR_REQUIRED_PASS');
