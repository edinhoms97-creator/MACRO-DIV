(() => {
/* Shared, deterministic matching and URL validation. */
const II = {
  MARKETPLACE_URL: 'https://www.facebook.com/marketplace/create/item/',
  modes: ['common', 'sale', 'marketplace'],
  legacyModes: ['groups', 'discussion'],
  // Old saved drafts used separate modes. They now share the single Comum flow.
  normalizeMode(value) {
    const mode=String(value || 'common');
    if (mode==='groups' || mode==='discussion') return 'common';
    if (II.modes.includes(mode)) return mode;
    throw Error('Modo de publicação inválido. Escolha Grupos e Discussão, Grupos de Vendas ou Marketplace.');
  },
  // Randomly choose a variation without an immediate repeat when possible.
  variationIndex(count, previous = -1, random = Math.random) {
    if (!Number.isInteger(count) || count <= 0) return -1;
    if (!Number.isInteger(previous)) previous=-1;
    const first = Math.min(count - 1, Math.max(0, Math.floor(random() * count)));
    if (count === 1 || previous < 0 || previous >= count) return first;
    const offset = 1 + Math.min(count - 2, Math.max(0, Math.floor(random() * (count - 1))));
    return (previous + offset) % count;
  },
  normalize: s => String(s || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim(),
  price(value) {
    let s = String(value ?? '').trim().replace(/^R\$\s*/i, '').replace(/\s/g, '');
    if (/^\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?$/.test(s)) s = s.replace(/\./g, '').replace(',', '.');
    else if (/^\d+(?:,\d{1,2})?$/.test(s)) s = s.replace(',', '.');
    else if (!/^\d+(?:\.\d{1,2})?$/.test(s)) return null;
    const n = Number(s);
    return Number.isFinite(n) && n >= 0 && n <= 999999999.99 ? n.toFixed(2) : null;
  },
  listing(value = {}, mode = 'sale') {
    const kind=value.kind || 'item';
    if(!['item','vehicle','property','event'].includes(kind))throw Error('Tipo de classificado inválido.');
    if(mode==='marketplace' && kind!=='item')throw Error('O modo Marketplace automático aceita Item para venda.');
    if(kind!=='item')return {kind};
    const out = {title:String(value.title || '').trim(),price:II.price(value.price),category:String(value.category || '').trim(),condition:String(value.condition || ''),location:String(value.location || '').trim()};
    if (!out.title || out.title.length > 100) throw Error('Informe um título de até 100 caracteres.');
    if (out.price === null) throw Error('Informe um preço válido (ex.: 150,00). Use 0 para grátis.');
    if (!['new','like_new','good','fair'].includes(out.condition)) throw Error('Selecione o estado do item.');
    if (!out.location || out.location.length > 150) throw Error('Informe a cidade e o estado do item.');
    if (mode === 'marketplace' && !out.category) throw Error('Informe a categoria do Marketplace.');
    if (out.category.length > 150) throw Error('Categoria muito longa.');
    const preferences=Object.fromEntries(['public','pickup','delivery'].map(key=>[key,value.preferences?.[key]===true]));
    return {...out,kind,preferences};
  },
  destinationUrl(value) {
    return value === II.MARKETPLACE_URL ? value : II.groupUrl(value);
  },
  postUrl(value, destination) {
    try {
      const u = new URL(value);
      if (u.origin !== 'https://www.facebook.com' || u.username || u.password) return null;
      if (destination === II.MARKETPLACE_URL && /^\/marketplace\/item\/\d+\/?$/.test(u.pathname)) return u.origin + u.pathname;
      const group = II.groupUrl(destination);
      if (group && /^\/groups\/[^/]+\/(?:posts|permalink)\/(?:\d+|pfbid[A-Za-z0-9]{15,250})\/?$/.test(u.pathname) && u.pathname.startsWith(new URL(group).pathname)) return u.origin + u.pathname;
    } catch {}
    return null;
  },
  matches(name, query, mode = 'all') {
    const terms = query.split(',').map(II.normalize).filter(Boolean);
    return !terms.length || (mode === 'any' ? terms.some(t => II.normalize(name).includes(t)) : terms.every(t => II.normalize(name).includes(t)));
  },
  groupUrl(value) {
    try {
      const u = new URL(value), m = u.pathname.match(/^\/groups\/([\w.-]+)\/?$/);
      if (u.protocol !== 'https:' || !['www.facebook.com','facebook.com','m.facebook.com'].includes(u.hostname) || u.port || u.username || u.password || !m || ['feed','joins','discover','search','create','notifications','your_groups'].includes(m[1])) return null;
      return 'https://www.facebook.com/groups/' + m[1] + '/';
    } catch { return null; }
  },
  // Discussion can use SPA navigation or a full page load. Compare the group
  // identity without weakening the strict validation used for user-supplied URLs.
  groupBaseUrl(value) {
    try {
      const u = new URL(value), m = u.pathname.match(/^\/groups\/([\w.-]+)(?:\/|$)/);
      if (u.protocol !== 'https:' || !['www.facebook.com','facebook.com','m.facebook.com'].includes(u.hostname) || u.port || u.username || u.password || !m || ['feed','joins','discover','search','create','notifications','your_groups'].includes(m[1])) return null;
      return 'https://www.facebook.com/groups/' + m[1] + '/';
    } catch { return null; }
  },
  // Resolve the interactive control, not a nested span or decorative label.
  publishTarget(element, root) {
    if(!element?.closest)return null;
    const target=element.closest('button,a[href],[role="button"],[role="link"],[tabindex="0"]');
    if(!target || target===root || (root && !root.contains(target)))return null;
    if(target.closest('[role="article"],[role="comment"],nav,[role="navigation"],[contenteditable="true"],textarea'))return null;
    return target;
  },
  preferredActivation(target, preference=null) {
    if(preference==='native' || preference==='pointer')return preference;
    // A native button/anchor has a reliable click API. A custom role=button
    // gets the pointer sequence as its initial strategy, not as a retry.
    return target?.matches('button,a[href],input[type="submit"]')?'native':'pointer';
  },
  // Legacy single-activation helper for inline composers. Dialog posts use
  // publish-catalog.js, which owns the modal submission lock.
  activatePublish(target, method='native') {
    const result={method,attempted:false,activated:false};
    if(!target?.isConnected)return result;
    const dispatch=(type,EventType,init={})=>{
      if(!target.isConnected)return false;
      let event;
      try{event=new EventType(type,{bubbles:true,cancelable:true,...init});}
      catch(error){result.error=String(error.message || error).slice(0,180);return false;}
      result.attempted=true;
      try{target.dispatchEvent(event);result.activated=true;}
      catch(error){result.error=String(error.message || error).slice(0,180);return false;}
      return target.isConnected;
    };
    if(method!=='pointer') {
      if(typeof target.click!=='function') {
        result.error='O controle não oferece click nativo; nenhuma ativacao alternativa foi tentada.';
        return result;
      }
      result.attempted=true;
      try{target.click();result.activated=true;}
      catch(error){result.error=String(error.message || error).slice(0,180);}
      return result;
    }
    const Mouse=globalThis.MouseEvent,Pointer=globalThis.PointerEvent,view=globalThis.window || null;
    if(!Mouse)return {...result,error:'MouseEvent indisponivel; nenhuma ativacao foi tentada.'};
    const rect=target.getBoundingClientRect?.() || {};
    const x=(Number.isFinite(rect.left)?rect.left:0)+(Number.isFinite(rect.width)?rect.width/2:0);
    const y=(Number.isFinite(rect.top)?rect.top:0)+(Number.isFinite(rect.height)?rect.height/2:0);
    const init={view,button:0,detail:1,clientX:x,clientY:y};
    const events=[['pointerdown',Pointer || Mouse,{buttons:1}],['mousedown',Mouse,{buttons:1}],['pointerup',Pointer || Mouse,{buttons:0}],['mouseup',Mouse,{buttons:0}]];
    for(const [type,EventType,extra] of events)if(!dispatch(type,EventType,{...init,...extra}))break;
    if(target.isConnected && !result.error)dispatch('click',Mouse,{...init,buttons:0,detail:1});
    return result;
  },
  sameGroupUrl(value, destination) {
    if (destination === II.MARKETPLACE_URL) {
      try {
        const url = new URL(value);
        return url.origin === 'https://www.facebook.com' && url.pathname.startsWith('/marketplace/');
      } catch { return false; }
    }
    const base = II.groupBaseUrl(value), expected = II.groupUrl(destination);
    return !!base && !!expected && base === expected;
  }
};
globalThis.II = II;
if (typeof module !== 'undefined') module.exports = II;

})();
