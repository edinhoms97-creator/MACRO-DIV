/* Read-only group collection adapted for a Playwright-controlled tab.
   New candidates with a known filter contradiction are not added to the raw
   library.  Missing metadata remains pending so inspection can classify it. */
(() => {
  'use strict';
  function collectedGroupUrl(value) {
    try {
      const url = new URL(value), match = url.pathname.match(/^\/groups\/([\w.-]+)\/?$/);
      if (url.protocol !== 'https:' || !['www.facebook.com', 'facebook.com', 'm.facebook.com'].includes(url.hostname) || !match || ['joins', 'feed', 'discover', 'search', 'create', 'your_groups', 'notifications'].includes(match[1])) return null;
      return 'https://www.facebook.com/groups/' + match[1] + '/';
    } catch { return null; }
  }
  function filterNorm(value) {
    return String(value ?? '').normalize('NFD').replace(/\p{M}/gu, '').replace(/[\u200B-\u200D\uFEFF]/g, '').replace(/\s+/g, ' ').trim().toLowerCase();
  }
  function privacyValue(value) {
    const text = filterNorm(value);
    if (['public', 'publico', 'aberto', 'open'].includes(text)) return 'public';
    if (['private', 'privado', 'fechado', 'closed'].includes(text)) return 'private';
    return 'unknown';
  }
  function rawPrivacy(group) {
    for (const key of ['privacy', 'privacy_status', 'visibility', 'group_privacy', 'access']) {
      if (group?.[key] !== null && group?.[key] !== undefined && group?.[key] !== '') return group[key];
    }
    return null;
  }
  function privacyOf(group) {
    const raw = rawPrivacy(group);
    return raw === null ? 'unknown' : privacyValue(raw);
  }
  function typeFilter(value) {
    return ({ vendas: 'sale', comum: 'normal', comuns: 'normal', discussao: 'discussion' })[value] || value;
  }
  function privacyFilter(value) {
    const aliases = {
      public: 'public', publico: 'public', aberto: 'public', open: 'public',
      private: 'private', privado: 'private', fechado: 'private', closed: 'private',
      unknown: 'unknown', 'nao informado': 'unknown',
    };
    return aliases[filterNorm(value)] || value;
  }
  function criteriaOf(options) {
    return options?.filters || options?.criteria || {};
  }
  function termsOf(filters) {
    return String(filters?.keyword || '').split(',').map(filterNorm).filter(Boolean);
  }
  function strictMatch(group, filters = {}) {
    const terms = termsOf(filters), match = filters.match || 'all';
    const name = filterNorm(group?.name);
    if (terms.length && ((match === 'any' && !terms.some(term => name.includes(term))) || (match !== 'any' && !terms.every(term => name.includes(term))))) return false;
    const minimum = filters.min_members === undefined || filters.min_members === null || filters.min_members === '' ? null : Number(filters.min_members);
    if (minimum !== null && (typeof group?.members !== 'number' || !Number.isFinite(group.members) || group.members < minimum)) return false;
    if (filters.postable_only === true && group?.postableNow !== true) return false;
    const wantedType = typeFilter(filters.type_filter || 'all');
    if (wantedType !== 'all' && (group?.type || 'unknown') !== wantedType) return false;
    const wantedPrivacy = privacyFilter(filters.privacy_filter || 'all');
    if (wantedPrivacy !== 'all' && privacyOf(group) !== wantedPrivacy) return false;
    return true;
  }
  function collectionDecision(group, filters = {}) {
    // false = known contradiction; null = pending metadata; true = visible now.
    const terms = termsOf(filters);
    if (!terms.length && (filters.min_members === undefined || filters.min_members === null || filters.min_members === '') && filters.postable_only !== true && (filters.type_filter || 'all') === 'all' && (filters.privacy_filter || 'all') === 'all') return true;
    if (terms.length) {
      const name = filterNorm(group?.name), match = filters.match || 'all';
      if ((match === 'any' && !terms.some(term => name.includes(term))) || (match !== 'any' && !terms.every(term => name.includes(term)))) return false;
    }
    const minimum = filters.min_members === undefined || filters.min_members === null || filters.min_members === '' ? null : Number(filters.min_members);
    if (minimum !== null) {
      if (typeof group?.members !== 'number' || !Number.isFinite(group.members)) return null;
      if (group.members < minimum) return false;
    }
    if (filters.postable_only === true) {
      if (group?.postableNow === null || group?.postableNow === undefined) return null;
      if (group.postableNow !== true) return false;
    }
    const wantedType = typeFilter(filters.type_filter || 'all');
    if (wantedType !== 'all') {
      const actual = group?.type || 'unknown';
      if (wantedType === 'unknown' && actual === 'unknown') return true;
      if (actual === 'unknown') return null;
      if (actual !== wantedType) return false;
    }
    const wantedPrivacy = privacyFilter(filters.privacy_filter || 'all');
    if (wantedPrivacy !== 'all') {
      const actual = privacyOf(group);
      if (wantedPrivacy === 'unknown' && actual === 'unknown') return true;
      if (actual === 'unknown') return null;
      if (actual !== wantedPrivacy) return false;
    }
    return strictMatch(group, filters) ? true : null;
  }
  async function collectGroupsStep(previous = [], options = {}) {
    const found = new Map();
    for (const group of Array.isArray(previous) ? previous : []) {
      const url = collectedGroupUrl(group?.url); if (url && group) found.set(url, group);
    }
    const filters = criteriaOf(options);
    const rawLimit = options.limit === undefined || options.limit === null || options.limit === '' ? 0 : Number(options.limit);
    if (!Number.isInteger(rawLimit) || rawLimit < 0) throw Error('A quantidade deve ser um inteiro positivo ou vazia.');
    const limit = rawLimit;
    const visible = () => [...found.values()].filter(group => strictMatch(group, filters));
    let limitReached = !!limit && visible().length >= limit;
    const stopped = () => !!options.signal?.aborted || (typeof options.shouldStop === 'function' && !!options.shouldStop());
    const root = document.querySelector('[role="main"]') || document.body;
    const visibleElement = element => !!element?.getClientRects().length && !element.closest('[hidden],[aria-hidden="true"]');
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
        const controls = [...card.querySelectorAll('button,[role="button"],a')].filter(visibleElement);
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
          const existing = found.get(groupUrl);
          if (!existing && limit && visible().length >= limit) { limitReached = true; break; }
          const name = nameFor(anchor, match), details = metadata(anchor);
          if (existing) {
            if (/^Grupo [\w.-]+$/.test(existing.name) && !/^Grupo [\w.-]+$/.test(name)) existing.name = name;
            for (const key of ['members', 'memberLabel', 'postableNow', 'privacy']) if (details[key] !== null) existing[key] = details[key];
          } else {
            const candidate = { url: groupUrl, name, ...details };
            // Do not add a candidate with a known contradiction.  Pending
            // candidates stay raw and can become visible after inspection.
            if (collectionDecision(candidate, filters) === false) continue;
            found.set(groupUrl, candidate);
          }
          if (limit && visible().length >= limit) { limitReached = true; break; }
        } catch {}
      }
    }
    const beforeRaw = found.size;
    scan();
    if (!limitReached && !stopped() && options.scroll !== false) {
      try { window.scrollBy?.(0, 800); } catch {}
      const delay = Number.isFinite(Number(options.delay)) ? Math.max(0, Number(options.delay)) : 1000;
      await new Promise(resolve => setTimeout(resolve, delay)); scan();
    }
    const libraryItems = [...found.values()];
    const groups = libraryItems.filter(group => strictMatch(group, filters));
    return {
      groups, libraryItems, limitReached: limitReached || (!!limit && groups.length >= limit),
      added: Math.max(0, libraryItems.length - beforeRaw),
      stopped: stopped(), filters,
    };
  }
  globalThis.MacroDivCollector = { collectGroupsStep, collectedGroupUrl, matchesFilters: strictMatch, collectionDecision };
})();
