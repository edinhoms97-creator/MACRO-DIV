/* Read-only group type inspection, based on visible Facebook controls. */
async function inspectGroupType(expectedUrl) {
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const norm = value => String(value || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/\s+/g, ' ').trim().toLowerCase();
  const visible = element => !!element?.getClientRects().length && !element.closest('[hidden],[aria-hidden="true"]');
  const ignored = '[role="article"],[role="feed"],[role="comment"],[contenteditable="true"],[role="dialog"],[data-ad-preview="message"],[data-ad-comet-preview="message"]';
  const groupId = value => { try { return new URL(value).pathname.match(/^\/groups\/([\w.-]+)(?:\/|$)/)?.[1] || null; } catch { return null; } };
  const expected = groupId(expectedUrl), started = Date.now();
  const sale = /^(vender algo|vender item|vender um item|sell something|sell an item|grupo de compra e venda|grupo de compras e vendas|buy and sell group|compra e venda|comprar e vender|buy and sell|itens a venda|items for sale)(?:\.\.\.|…)?$/;
  const composer = /^(escreva algo|write something|crie(?: uma)? publicacao|criar (?:uma )?(?:publicacao|post)|create post|no que voce esta pensando\??|what's on your mind\??)(?:\.\.\.|…)?$/;
  const normal = /^(tipo de grupo[: ]+)?(grupo geral|general group)$/;
  let stableNormal = 0, stableDiscussion = 0, lastNormal = '', lastDiscussion = '';
  function memberNumber(raw, suffix, word) {
    let value = String(raw || '').replace(/\s/g, ''); const portuguese = /membros/i.test(word), unit = String(suffix || '').toLowerCase();
    if (unit) { if (portuguese) value = value.replace(/\./g, '').replace(',', '.'); else value = value.replace(/,/g, ''); const number = Number(value), multiplier = unit.startsWith('mil') ? 1000 : unit.startsWith('milh') || unit === 'million' ? 1000000 : 1000; return Number.isFinite(number) && number >= 0 ? Math.round(number * multiplier) : null; }
    if (portuguese) value = value.replace(/\./g, '').replace(',', '.'); else value = value.replace(/,/g, ''); const number = Number(value); return Number.isFinite(number) && number >= 0 ? Math.round(number) : null;
  }
  function readMetadata(root) {
    if (!root) return { members: null, memberLabel: null, postableNow: null };
    const texts = []; const add = value => { const text = String(value || '').replace(/\s+/g, ' ').trim(); if (text && text.length <= 350 && !texts.includes(text)) texts.push(text); };
    const header = [...root.querySelectorAll('h1,[role="heading"][aria-level="1"]')].find(visible); if (header) add(header.innerText);
    for (const element of root.querySelectorAll('[role="listitem"],li,span,p,div')) { if (!visible(element) || element.closest(ignored)) continue; add(element.innerText); if (texts.length >= 100) break; }
    let members = null, memberLabel = null;
    for (const text of texts) { const match = text.match(/(\d[\d.,]*)\s*(mil|milh\w*|million|thousand)?\s*(membros|members)\b/i); if (!match) continue; const value = memberNumber(match[1], match[2], match[3]); if (value !== null) { members = value; memberLabel = match[0]; break; } }
    const controls = [...root.querySelectorAll('button,[role="button"],[role="tab"],a')].filter(element => visible(element) && !element.closest(ignored));
    const labels = element => [element.getAttribute('aria-label'), element.innerText].filter(Boolean).map(value => String(value).trim()).filter(value => value.length < 180);
    const write = controls.some(element => labels(element).some(value => composer.test(norm(value))));
    const selling = controls.some(element => labels(element).some(value => sale.test(norm(value))));
    const fieldLabels = [...root.querySelectorAll('input,textarea,select')].filter(visible).flatMap(element => [element.getAttribute('aria-label'), element.getAttribute('placeholder'), element.labels?.length ? [...element.labels].map(label => label.textContent).join(' ') : ''].filter(Boolean).map(norm));
    const saleForm = fieldLabels.some(value => /^(titulo|title|o que voce esta vendendo)\??$/.test(value)) && fieldLabels.some(value => /^(preco|price)\b/.test(value));
    const editorVisible = [...root.querySelectorAll('[contenteditable="true"],textarea')].some(element => visible(element) && !element.closest('[role="article"],[role="feed"],[role="comment"],[role="dialog"]'));
    const postableNow = (write || editorVisible) && !selling && !saleForm ? true : selling || saleForm ? false : null;
    let privacy = null;
    for (const text of texts) {
      const normalized = norm(text);
      if (/\bgrupo privado\b|\bprivate group\b|\bgrupo fechado\b/.test(normalized)) { privacy = 'private'; break; }
      if (/\bgrupo publico\b|\bpublic group\b|\bgrupo aberto\b/.test(normalized)) { privacy = 'public'; break; }
    }
    return { members, memberLabel, postableNow, privacy };
  }
  function result(type, reason, signals = [], basis = 'explicit', extra = {}) {
    const root = document.querySelector('[role="main"],main'); return { schema: 1, type, reason, basis, signals: signals.slice(0, 4).map(signal => String(signal).slice(0, 180)), checkedAt: Date.now(), url: expectedUrl, ...readMetadata(root), ...extra };
  }
  for (let attempt = 0; attempt < 18; attempt++) {
    if (/\/(login|checkpoint|two_step_verification)(?:\/|$)/.test(location.pathname) || document.querySelector('input[type="password"]')) return { ...result('unknown', 'O Facebook pediu login ou verificação. A leitura foi interrompida.'), stop: true };
    if (groupId(location.href) !== expected) return result('unknown', 'A página abriu em um endereço diferente do grupo solicitado.');
    const root = document.querySelector('[role="main"],main'); if (!root) { await sleep(650); continue; }
    const header = [...root.querySelectorAll('h1,[role="heading"][aria-level="1"]')].find(visible);
    const notices = [...root.querySelectorAll('[role="alert"],[role="status"]')].filter(element => visible(element) && !element.closest(ignored)).map(element => norm(element.innerText));
    if (notices.some(text => /temporariamente bloquead|temporarily blocked|limitamos a frequencia|we limit how often/.test(text))) return { ...result('unknown', 'Facebook exibiu uma restrição. A verificação foi interrompida.'), stop: true };
    if (header) {
      const controls = [...root.querySelectorAll('button,[role="button"],[role="tab"],a')].filter(element => visible(element) && !element.closest(ignored));
      const labels = element => [element.getAttribute('aria-label'), element.innerText].filter(Boolean).map(value => String(value).trim()).filter(value => value.length < 180);
      const selling = controls.flatMap(labels).find(value => sale.test(norm(value)));
      const metadata = [...root.querySelectorAll('[role="listitem"],li')].filter(element => visible(element) && !element.closest(ignored) && !element.querySelector('h1,a[href*="/groups/"]')).map(element => (element.innerText || '').trim()).filter(value => value.length < 100);
      const saleMeta = metadata.find(value => sale.test(norm(value)));
      if (selling || saleMeta) return result('sale', 'O Facebook exibiu um recurso de compra e venda neste grupo.', [selling || saleMeta]);
      const normalMeta = metadata.find(value => normal.test(norm(value))); if (normalMeta) return result('normal', 'O Facebook identificou o grupo como geral.', [normalMeta]);
      const write = controls.flatMap(labels).find(value => composer.test(norm(value)));
      const discussionControl = controls.find(element => { const exact = labels(element).some(value => /^(discussao|discussion)(?:\s+\d+)?(?:\s*(?:\.\.\.|…))?$/.test(norm(value))); const href = element.getAttribute('href') || ''; if (element.tagName === 'A' && href && groupId(element.href) !== expected) return false; return exact && (element.getAttribute('role') === 'tab' || element.closest('[role="tablist"]') || element.tagName === 'A' || /\/groups\/[^/]+\/(?:discussion|discussions)(?:\/|$|\?)/.test(href)); });
      const discussion = discussionControl ? labels(discussionControl).find(value => /^(discussao|discussion)(?:\s+\d+)?(?:\s*(?:\.\.\.|…))?$/.test(norm(value))) : null;
      const busy = [...root.querySelectorAll('[role="progressbar"],[aria-busy="true"]')].some(element => visible(element) && !element.closest(ignored));
      const discussionKey = [write, discussion].join('|'), normalKey = [write].join('|');
      if (write && discussion && !busy) { stableDiscussion = discussionKey === lastDiscussion ? stableDiscussion + 1 : 1; lastDiscussion = discussionKey; stableNormal = 0; }
      else if (write && !discussion && !busy) { stableNormal = normalKey === lastNormal ? stableNormal + 1 : 1; lastNormal = normalKey; stableDiscussion = 0; }
      else { stableNormal = 0; stableDiscussion = 0; }
      if (stableDiscussion >= 6 && Date.now() - started >= 6500) return result('discussion', 'Aba Discussão e editor comum disponíveis; nenhum recurso de venda apareceu durante a leitura.', [write, discussion], 'observed');
      if (stableNormal >= 6 && Date.now() - started >= 6500) return result('normal', 'Editor ou botão de publicação comum visível, mas a aba Discussão não foi confirmada durante a leitura. Nenhum recurso de venda apareceu.', [write], 'observed');
    }
    await sleep(650);
  }
  return result('unknown', 'Não houve sinais suficientes para identificar o formato. Grupo privado, avisos ou variações do Facebook podem ocultar os controles.');
}
globalThis.MacroDivGroupType = { inspectGroupType };
