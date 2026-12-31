/* Optional Node regression test for filtering during the DOM scan. */
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

function anchor(id, name, members, privacy, postable = true) {
  const controls = postable ? [{
    getClientRects: () => [1], closest: () => null,
    getAttribute: () => null, innerText: 'Escreva algo',
  }] : [];
  const card = {
    innerText: `${name}\n${members == null ? 'sem contagem' : `${members} membros`}\n${privacy || ''}`,
    querySelectorAll: selector => selector.startsWith('button') ? controls : [],
  };
  return {
    href: `https://www.facebook.com/groups/${id}/`, innerText: name, textContent: name,
    parentElement: card, closest: selector => selector.includes('li') ? card : null,
    getAttribute: () => null,
  };
}

const anchors = [
  anchor('match', 'Vendas match', 500, 'Grupo público'),
  anchor('small', 'Vendas small', 2, 'Grupo público'),
  anchor('pending', 'Vendas pending', null, 'Grupo público'),
  anchor('wrong', 'Outra coisa', 500, 'Grupo público'),
];
const root = { querySelectorAll: () => anchors };
const context = {
  console, URL, setTimeout, clearTimeout,
  document: { querySelector: () => root, body: root },
  window: { scrollBy() {} }, getComputedStyle: () => ({}),
};
context.globalThis = context;
vm.createContext(context);
const runtime = path.join(__dirname, '..', 'macrodiv', 'page', 'collector_runtime.js');
vm.runInContext(fs.readFileSync(runtime, 'utf8'), context, { filename: runtime });

(async () => {
  const result = await context.MacroDivCollector.collectGroupsStep([], {
    scroll: false,
    filters: { keyword: 'vendas', min_members: 100, postable_only: true, privacy_filter: 'public' },
  });
  assert.deepStrictEqual(
    Array.from(result.libraryItems, item => item.url),
    ['https://www.facebook.com/groups/match/', 'https://www.facebook.com/groups/pending/'],
  );
  assert.deepStrictEqual(
    Array.from(result.groups, item => item.url),
    ['https://www.facebook.com/groups/match/'],
  );
  assert.strictEqual(context.MacroDivCollector.collectionDecision(
    { name: 'Vendas', members: null, postableNow: null, privacy: 'public' },
    { min_members: 100, postable_only: true },
  ), null);
  console.log('COLLECTOR_FILTER_PASS');
})().catch(error => { console.error(error); process.exitCode = 1; });
