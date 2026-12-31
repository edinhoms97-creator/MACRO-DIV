/* Read-only group collection adapted for a Playwright-controlled tab. */
(() => {
  'use strict';
  function collectedGroupUrl(value) {
    try {
      const url = new URL(value), match = url.pathname.match(/^\/groups\/([\w.-]+)\/?$/);
      if (url.protocol !== 'https:' || !['www.facebook.com', 'facebook.com', 'm.facebook.com'].includes(url.hostname) || !match || ['joins', 'feed', 'discover', 'search', 'create', 'your_groups', 'notifications'].includes(match[1])) return null;
      return 'https://www.facebook.com/groups/' + match[1] + '/';
    } catch { return null; }
  }
  async function collectGroupsStep(previous = [], options = {}) {
    const found = new Map();
    for (const group of Array.isArray(previous) ? previous : []) {
      const url = collectedGroupUrl(group?.url); if (url && group) found.set(url, group);
    }
    const rawLimit = options.limit === undefined || options.limit === null || options.limit === '' ? 0 : Number(options.limit);
    if (!Number.isInteger(rawLimit) || rawLimit < 0) throw Error('A quantidade deve ser um inteiro positivo ou vazia.');
    const limit = rawLimit;
    let limitReached = !!limit && found.size >= limit;
    const stopped = () => !!options.signal?.aborted || (typeof options.shouldStop === 'function' && !!options.shouldStop());
    const root = document.querySelector('[role="main"]') || document.body;
    const visible = element => !!element?.getClientRects().length && !element.closest('[hidden],[aria-hidden="true"]');
    function memberNumber(raw, suffix, word) {
      let value = String(raw || '').replace(/\s/g, '');
      const portuguese = /membros/i.test(word), unit = String(suffix || '').toLowerCase();
      if (unit) {
        if (portuguese) value = value.replace(/\./g, '').replace(',', '.'); else value = value.replace(/,/g, '');
        const number = Number(value), multiplier = unit.startsWith('mil') ? 1000 : unit.startsWith('milh') || unit === 'million' ? 1000000 : 1000;
        return Number.isFinite(number) && number >= 0 ? Math.round(number * multiplier) : null;
      }
      if (portuguese) value = value.replace(/\./g, '').replace(',', '.'); else value = value.replace(/,/g, '');
      const number = Number(value); return Number.isFinite(number) && number >= 0 ? Math.round(number) : null;
    }
    function metadata(anchor) {
      const card = anchor.closest('li,[role="listitem"],[role="article"]') || anchor.parentElement?.parentElement || anchor.parentElement;
      const texts = [];
      for (let node = card, depth = 0; node && depth < 3; node = node.parentElement, depth++) {
        const text = (node.innerText || '').replace(/\s+/g, ' ').trim(); if (text && text.length < 700) texts.push(text);
      }
      let members = null, memberLabel = null;
      for (const text of texts) {
        const match = text.match(/(\d[\d.,]*)\s*(mil|milh\w*|million|thousand)?\s*(membros|members)\b/i);
        if (!match) continue;
        const value = memberNumber(match[1], match[2], match[3]); if (value !== null) { members = value; memberLabel = match[0]; break; }
      }
      let privacy = null;
      for (const text of texts) {
        const normalized = text.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
        if (/\bgrupo privado\b|\bprivate group\b|\bgrupo fechado\b/.test(normalized)) { privacy = 'private'; break; }
        if (/\bgrupo publico\b|\bpublic group\b|\bgrupo aberto\b/.test(normalized)) { privacy = 'public'; break; }
      }
      let postableNow = null;
      if (card) {
        const controls = [...card.querySelectorAll('button,[role="button"],a')].filter(visible);
        const labels = controls.flatMap(element => [element.getAttribute('aria-label'), element.innerText].filter(Boolean).map(value => String(value).normalize('NFD').replace(/[\u0300-\u036f]/g, '').trim().toLowerCase()));
        if (labels.some(value => /^(escreva algo|write something|no que voce esta pensando|what's on your mind|pode postar|disponivel para postar)(?:\s*\.\.\.)?$/.test(value))) postableNow = true;
      }
      return { members, memberLabel, postableNow, privacy };
    }
    function nameFor(anchor, match) {
      const card = anchor.closest('li,[role="listitem"],[role="article"]') || anchor.parentElement?.parentElement || anchor.parentElement;
      const candidates = [anchor.innerText, anchor.textContent, anchor.getAttribute('aria-label')];
      if (card) candidates.push(...[...card.querySelectorAll('h1,h2,h3,strong,img[alt]')].map(element => element.tagName === 'IMG' ? element.getAttribute('alt') : element.innerText || element.textContent));
      for (const value of candidates) {
        let name = String(value || '').split('\n')[0].replace(/\s+/g, ' ').trim();
        if (!name || /^(ver grupo|view group|visitar|visit|join|participar|entrar|abrir grupo|grupo|group|membros|members|participando|joined|request to join|solicitar entrada)$/i.test(name)) continue;
        if (name.length > 120) name = name.slice(0, 120).trim(); return name;
      }
      return `Grupo ${match[1]}`;
    }
    function scan() {
      if (limitReached || stopped()) return;
      for (const anchor of root.querySelectorAll('a[href*="/groups/"]')) {
        try {
          const url = new URL(anchor.href), match = url.pathname.match(/^\/groups\/([\w.-]+)\/?$/);
          if (!match || ['joins', 'feed', 'discover', 'search', 'create', 'your_groups', 'notifications'].includes(match[1])) continue;
          const groupUrl = collectedGroupUrl(url.href); if (!groupUrl) continue;
          if (!found.has(groupUrl) && limit && found.size >= limit) { limitReached = true; break; }
          const name = nameFor(anchor, match), details = metadata(anchor), existing = found.get(groupUrl);
          if (!existing) found.set(groupUrl, { url: groupUrl, name, ...details });
          else {
            if (/^Grupo [\w.-]+$/.test(existing.name) && !/^Grupo [\w.-]+$/.test(name)) existing.name = name;
            for (const key of ['members', 'memberLabel', 'postableNow', 'privacy']) if (details[key] !== null) existing[key] = details[key];
          }
          if (limit && found.size >= limit) { limitReached = true; break; }
        } catch {}
      }
    }
    const before = found.size; scan();
    if (!limitReached && !stopped() && options.scroll !== false) {
      try { window.scrollBy?.(0, 800); } catch {}
      const delay = Number.isFinite(Number(options.delay)) ? Math.max(0, Number(options.delay)) : 1000;
      await new Promise(resolve => setTimeout(resolve, delay)); scan();
    }
    const groups = [...found.values()];
    return { groups, limitReached: limitReached || (!!limit && groups.length >= limit), added: Math.max(0, groups.length - before), stopped: stopped() };
  }
  globalThis.MacroDivCollector = { collectGroupsStep, collectedGroupUrl };
})();
