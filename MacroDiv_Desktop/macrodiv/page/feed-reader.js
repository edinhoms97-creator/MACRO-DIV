/* Reads only rendered composer/feed content. No network interception or hidden React data. */
(() => {
  'use strict';
  const version='9.5.0';
  const E=globalThis.IIEvidence, n=E.norm, text=E.textOf;
  const messageSelector='[data-ad-preview="message"],[data-ad-comet-preview="message"],[data-testid="post_message"]';
  const cardSelector='[role="article"],[data-pagelet^="FeedUnit_"]';
  const excluded='[role="dialog"],[role="comment"],[data-testid*="comment" i],[aria-label^="Comentário de" i],[aria-label^="Comment by" i],[contenteditable="true"],nav,[role="navigation"]';
  const q=(root,selector)=>[...(root?.querySelectorAll(selector) || [])];
  const exactText=value=>String(value ?? '').replace(/\r\n?/g,'\n');
  const rawText=el=>String(typeof el?.innerText==='string'?el.innerText:(el?.textContent || '')).replace(/\r\n?/g,'\n');
  function messageMatches(el,wanted) {
    // innerText is the rendered text. textContent is only a fallback for DOM
    // implementations that do not expose innerText; it must not mask a different
    // paragraph layout in a real browser.
    return exactText(rawText(el))===exactText(wanted);
  }
  // aria-hidden controls accessibility, not rendering. Facebook uses it on
  // decorative avatars and on the feed behind the open composer. Reading that
  // same feed before and after submission is essential to an honest baseline.
  const shown=el=>{
    if(!el?.isConnected || !el.getClientRects().length || el.closest('[hidden]'))return false;
    const style=getComputedStyle(el);
    return style.display!=='none' && !['hidden','collapse'].includes(style.visibility) && style.opacity!=='0';
  };
  const own=(el,card)=>!el.closest(excluded) && (!el.closest(cardSelector) || el.closest(cardSelector)===card);
  function profile(value) {
    try {
      const u=new URL(value,location.href);
      if(!/^(www\.|m\.)?facebook\.com$/.test(u.hostname))return null;
      const user=u.pathname.match(/^\/groups\/[^/]+\/user\/(\d+)\/?$/);
      if(user)return 'id:'+user[1];
      if(u.pathname==='/profile.php')return /^\d+$/.test(u.searchParams.get('id') || '')?'id:'+u.searchParams.get('id'):null;
      const path=u.pathname.replace(/\/$/,'');
      if(/^\/\d+$/.test(path))return 'id:'+path.slice(1);
      return /^\/[\w.]+$/.test(path) && !/^\/(groups|marketplace|photo|photos|reel|reels|watch|stories|story.php|permalink.php|help|settings|notifications|me|share|login|search|friends)$/.test(path)?path:null;
    }catch{return null;}
  }
  const avatarSelector='img,image,[role="img"]';
  function avatar(el) {
    try {
      let src=el?.currentSrc || (typeof el?.src==='string'?el.src:'') || el?.getAttribute('href') || el?.getAttribute('xlink:href');
      if(!src && el?.matches('[role="img"]')){
        const bg=getComputedStyle(el).backgroundImage || '';
        src=bg.match(/^url\(["']?(.*?)["']?\)$/)?.[1];
      }
      if(!src)return null;
      const u=new URL(src,location.href);
      if(/(?:^|\.)fbcdn\.net$/.test(u.hostname))return u.pathname.split('/').pop() || null;
      // Alternative rendered avatar sources: keep their path, never access tokens/query strings.
      if(/^(www\.|m\.)?facebook\.com$/.test(u.hostname))return 'facebook:'+u.pathname;
      return null;
    }catch{return null;}
  }
  function before(el,boundary,ordered) {
    if(!el || !boundary || el===boundary || el.contains(boundary) || boundary.contains(el))return false;
    if(typeof el.compareDocumentPosition==='function')return !!(el.compareDocumentPosition(boundary)&4);
    return ordered.indexOf(el)>=0 && ordered.indexOf(el)<ordered.indexOf(boundary);
  }
  function identityReady(value) {
    return !!value && !value.ambiguous && (!!profile(value.authorUrl) || !!(value.authorName && value.authorAvatar));
  }
  function identity(root) {
    const diagnostic={version,reader:'composer_header_v4',editorFound:false,headerElements:0,profileLinks:0,avatarElements:0,audienceLabels:0,candidateNames:[],reason:'editor_missing'};
    const unavailable=reason=>({source:'unavailable',ambiguous:reason==='ambiguous_author',diagnostic:{...diagnostic,reason}});
    if(!root)return unavailable('dialog_missing');
    const dialog=root.matches?.('[role="dialog"]')?root:root.closest?.('[role="dialog"]');
    const active=globalThis.MacroDiv?.activeComposerDialog?.();
    // Identity is composer evidence, never feed/comment evidence. Fail closed
    // when the caller did not provide the exact active Criar post dialog.
    if(!dialog || active!==dialog)return unavailable('dialog_missing');
    root=dialog;
    const api=globalThis.MacroDiv;
    const composer=api?.findComposer?.();
    const editor=composer?.editor;
    // Use the same validated editor as Python. A second, broader DOM scan here
    // could read a comment/caption field and associate its header incorrectly.
    if(!composer || composer.root!==dialog || !editor)return unavailable('editor_missing');
    if(typeof api.isActiveComposerEditor==='function' && !api.isActiveComposerEditor(editor))return unavailable('editor_missing');
    diagnostic.editorFound=true;
    const ordered=q(root,'*');
    // Author content precedes the textbox in DOM order. No fixed pixels, CDN dimensions,
    // or assumptions that the name must be a span positioned right of the avatar.
    const header=ordered.filter(el=>before(el,editor,ordered) && shown(el) && !el.closest('[contenteditable="true"],textarea,[hidden]'));
    diagnostic.headerElements=header.length;
    const rawImages=header.filter(el=>el.matches(avatarSelector) && avatar(el));
    diagnostic.avatarElements=rawImages.length;
    const ui=/criar post|criar publicacao|create post|novo post|grupo publico|grupo privado|public group|private group|postar anonimamente|publicar anonimamente|post anonymously|anonymous post|adicionar grupos|add groups|adicionar ao post|add to (?:your )?post|foto (?:do|de) perfil|profile (?:picture|photo)|escreva algo|write something|no que voce esta pensando|what's on your mind/;
    const plausible=value=>{
      const t=n(value);
      return t.length>=2 && t.length<=100 && /[a-z]/i.test(t) && !ui.test(t) && !/^(publico|public|privado|private|amigos|friends|so eu|only me|editar|edit|postar|publicar|post|publish|fechar|close|cancelar|cancel|anonimo|anonymous|selecionar|select|testar|test|adicionar|add|novo|new|mais|more|voltar|back)$/.test(t);
    };
    const candidates=header.filter(el=>el.matches('span,strong,h2,h3,a,div,b,p') && !el.querySelector('input,textarea,[contenteditable="true"]') && plausible(text(el)))
      .map(el=>({el,name:text(el)}));
    // Prefer full names wrapped around multiple spans over their individual fragments.
    const namesIn=(container)=>{
      const within=candidates.filter(c=>container===c.el || container.contains(c.el));
      return [...new Map(within.filter(c=>!within.some(parent=>parent!==c && parent.el.contains(c.el) && n(parent.name).includes(n(c.name)))).map(c=>[n(c.name),c])).values()];
    };
    const allNames=namesIn(root);diagnostic.candidateNames=allNames.slice(0,6).map(c=>c.name);
    const audience=/^(grupo publico|grupo privado|public group|private group|publico|public|amigos|friends|so eu|only me)$/;
    const audienceNodes=header.filter(el=>audience.test(n(text(el))) || audience.test(n(el.getAttribute('aria-label'))));
    diagnostic.audienceLabels=audienceNodes.length;
    // Public/private badges use CDN images too. They are not profile pictures.
    const decoration=/^(grupo publico|grupo privado|public group|private group|publico|public|amigos|friends|so eu|only me|adicionar grupos|add groups|postar anonimamente|publicar anonimamente|post anonymously|anonymous post)$/;
    const decorativeNodes=header.filter(el=>decoration.test(n(text(el))) || decoration.test(n(el.getAttribute('aria-label'))));
    const images=rawImages.filter(img=>!decorativeNodes.some(node=>node.contains(img)));
    diagnostic.decorativeImagesIgnored=rawImages.length-images.length;
    diagnostic.avatarCandidates=images.length;
    const associations=[];
    // Find the smallest bounded author row containing an avatar and a unique name.
    for(const img of images){
      for(let parent=img.parentElement;parent && root.contains(parent);parent=parent.parentElement){
        if(parent===root || parent.contains(editor))break;
        const rowNames=namesIn(parent);
        if(rowNames.length===1){associations.push({name:rowNames[0].name,img,source:'composer_avatar_row'});break;}
        if(rowNames.length>1)break;
      }
    }
    // Some layouts put the avatar and author/audience column in separate wrappers.
    // A unique header name plus the audience label and a single avatar is equivalent evidence.
    const imageKeys=[...new Set(images.map(avatar))];
    if(!associations.length && allNames.length===1 && audienceNodes.length && imageKeys.length===1){associations.push({name:allNames[0].name,img:images[0],source:'composer_audience_header'});}
    // Accessible avatar labels explicitly naming the profile are another independent source.
    for(const img of images){
      const values=[img.getAttribute('aria-label'),img.getAttribute('alt'),img.closest('[role="img"]')?.getAttribute('aria-label')].filter(Boolean);
      for(const value of values){
        const named=value.match(/^(?:foto (?:do|de) perfil de|profile (?:picture|photo) of)\s+(.+)$/i)?.[1];
        if(named && plausible(named))associations.push({name:named,img,source:'composer_avatar_label'});
      }
    }
    const pairs=[...new Map(associations.map(a=>[n(a.name)+'|'+avatar(a.img),a])).values()];
    const links=header.filter(el=>el.matches('a[href]') && profile(el.href));
    diagnostic.profileLinks=links.length;
    const explicit=links.filter(el=>/^(seu perfil|your profile)$/.test(n(el.getAttribute('aria-label'))));
    const namedLinks=links.filter(el=>plausible(text(el)) && (!pairs.length || pairs.some(a=>n(a.name)===n(text(el)))));
    // The avatar is often the profile link; the author's name is a separate DIV.
    // An image-only link has no innerText, but still identifies that profile.
    const avatarLinks=links.filter(link=>images.some(img=>link.contains(img)));
    const usableLinks=[...new Set([...explicit,...namedLinks,...avatarLinks])];
    const keys=[...new Set(usableLinks.map(el=>profile(el.href)).filter(Boolean))];
    const allProfileKeys=[...new Set(links.map(el=>profile(el.href)).filter(Boolean))];
    const explicitKeys=[...new Set(explicit.map(el=>profile(el.href)).filter(Boolean))];
    // An explicit, unique "Seu perfil" link is strong identity evidence even
    // when the header also contains unrelated UI labels. Never use that
    // exception when another profile link or another usable profile exists.
    const explicitLink=explicitKeys.length===1 && allProfileKeys.length===1 ? explicit.find(el=>profile(el.href)===explicitKeys[0]) : null;
    const names=[...new Set([...allNames.map(c=>n(c.name)),...pairs.map(p=>n(p.name))])];
    diagnostic.distinctNames=names.length;diagnostic.distinctProfiles=allProfileKeys.length;
    // Count people, not images: a single profile may render more than one image.
    if(allProfileKeys.length>1 || keys.length>1 || (names.length>1 && !explicitLink))return unavailable('ambiguous_author');
    const link=explicitLink || (keys.length===1 && names.length<=1 ? usableLinks[0] : null);
    const authorName=names.length===1 ? (allNames[0]?.name || pairs[0]?.name || (link && plausible(text(link))?text(link):undefined)) : (names.length===0 && link && plausible(text(link))?text(link):undefined);
    const linkedImages=link?images.filter(img=>usableLinks.some(a=>profile(a.href)===keys[0] && a.contains(img))):[];
    const namedImages=pairs.filter(p=>p.source==='composer_avatar_label').map(p=>p.img);
    const pairImages=pairs.map(p=>p.img),pairKeys=[...new Set(pairImages.map(avatar))];
    // Without a profile link or explicit avatar label, do not promote an arbitrary
    // second image to the author's photo. A linked profile can confirm on its own.
    const selectedImages=linkedImages.length?linkedImages:namedImages.length?namedImages:pairKeys.length===1?pairImages:[];
    const authorAvatars=[...new Set(selectedImages.map(avatar))];
    const pair=pairs.find(p=>selectedImages.includes(p.img));
    const reason=link || authorName && authorAvatars.length?'identified':authorName?(pairKeys.length>1?'avatar_ambiguous':'avatar_missing'):'name_missing';
    const result={authorUrl:link?.href,authorName,authorAvatar:authorAvatars[0],authorAvatars,source:link?'composer_profile':pair?.source || 'unavailable',diagnostic:{...diagnostic,reason}};
    if(!result.ambiguous && !identityReady(result)){
      // Facebook occasionally moves the author header after the textbox or
      // portals it outside the first expected wrapper. Use only strong,
      // visible profile evidence inside this same root; never borrow a profile
      // from the feed or from another dialog.
      const outsideEditor=element=>!element.closest('[contenteditable="true"],textarea,[role="article"],[role="comment"],[data-testid*="comment" i],[data-ad-preview="message"],[data-ad-comet-preview="message"],[data-testid="post_message"],nav,[role="navigation"]');
      const fallbackLinks=q(root,'a[href]').filter(link=>shown(link) && outsideEditor(link) && !!profile(link.href));
      const fallbackKeys=[...new Set(fallbackLinks.map(link=>profile(link.href)).filter(Boolean))];
      const explicitFallback=fallbackLinks.filter(link=>/^(seu perfil|your profile)$/.test(n(link.getAttribute('aria-label'))));
      const avatarFallback=fallbackLinks.filter(link=>q(link,avatarSelector).some(img=>shown(img) && outsideEditor(img) && !!avatar(img)));
      const usableFallback=[...new Set([...explicitFallback,...avatarFallback])];
      if(fallbackKeys.length===1 && usableFallback.length){
        const fallbackLink=usableFallback[0];
        const fallbackImages=q(fallbackLink,avatarSelector).filter(img=>shown(img) && outsideEditor(img) && !!avatar(img));
        const fallbackAvatars=[...new Set(fallbackImages.map(avatar).filter(Boolean))];
        return {authorUrl:fallbackLink.href,authorName:plausible(text(fallbackLink))?text(fallbackLink):undefined,authorAvatar:fallbackAvatars[0],authorAvatars:fallbackAvatars,source:'composer_profile_fallback',diagnostic:{...diagnostic,reason:'identified_fallback',profileLinks:fallbackLinks.length}};
      }
      const named=[];
      for(const img of q(root,avatarSelector)){
        if(!shown(img) || !outsideEditor(img))continue;
        const values=[img.getAttribute('aria-label'),img.getAttribute('alt'),img.closest('[role="img"]')?.getAttribute('aria-label')].filter(Boolean);
        for(const value of values){
          const namedAuthor=value.match(/^(?:foto (?:do|de) perfil de|profile (?:picture|photo) of)\s+(.+)$/i)?.[1];
          if(namedAuthor && plausible(namedAuthor))named.push({name:namedAuthor,img});
        }
      }
      const names=[...new Set(named.map(item=>n(item.name)))];
      const images=[...new Set(named.map(item=>avatar(item.img)).filter(Boolean))];
      if(names.length===1 && images.length===1){
        const pair=named.find(item=>n(item.name)===names[0] && avatar(item.img)===images[0]);
        return {authorUrl:undefined,authorName:pair.name,authorAvatar:images[0],authorAvatars:images,source:'composer_avatar_label_fallback',diagnostic:{...diagnostic,reason:'identified_fallback'}};
      }
    }
    return result;
  }
  function exactMessages(wanted) {
    if(!wanted)return {nodes:[],complete:true};
    const normalizedWanted=n(wanted);
    const nodes=new Set(q(document,messageSelector).filter(e=>shown(e) && !e.closest(excluded) && messageMatches(e,wanted)));
    const scopes=q(document,'[role="main"],main');
    const roots=scopes.length?scopes:[document.body];
    let visited=0,complete=true;
    // Read rendered text even when Facebook removes its data-ad-* attributes.
    for(const root of roots){
      for(const el of q(root,'div,span,p')){
        if(++visited>15000){complete=false;break;}
        // The normalized prefilter is only a candidate filter. The final match
        // keeps spaces and paragraph breaks significant.
        if(n(el.textContent)!==normalizedWanted && n(text(el))!==normalizedWanted && n(rawText(el))!==normalizedWanted)continue;
        if(!el.closest(excluded) && shown(el) && messageMatches(el,wanted))nodes.add(el);
      }
      if(!complete)break;
    }
    return {nodes:[...nodes].filter(e=>![...nodes].some(other=>other!==e && e.contains(other))).slice(0,80),complete:complete && nodes.size<=80,visited};
  }
  const timePattern=/^(agora|agora mesmo|just now|a moment ago|\d+\s*(?:s|seg|segundos?|seconds?|min|minutos?|minutes?))\s*[·•.]?$/;
  function timeMatch(value,startedAt,now) {
    const t=n(value).replace(/\s+/g,' ');
    if(/^(agora|agora mesmo|just now|a moment ago)\s*[·•.]?$/.test(t))return now-startedAt<=90000;
    const m=t.match(/^(\d+)\s*(s|seg|segundos?|seconds?|min|minutos?|minutes?)\s*[·•.]?$/);
    if(!m)return false;
    const unit=/^min/.test(m[2])?60000:1000,age=Number(m[1])*unit;
    return now-age>=startedAt-5000 && now-age-unit<=startedAt+30000;
  }
  function landmarks(card,message) {
    const ordered=q(card,'*');
    const header=ordered.filter(e=>before(e,message,ordered) && own(e,card) && shown(e) && !e.closest(messageSelector));
    const head=header.find(e=>e.matches('h2,h3,header,[data-testid="post-author"],[role="heading"]'));
    const links=header.filter(e=>e.matches('a[href]'));
    const authorLinks=links.filter(e=>profile(e.href));
    const avatars=header.filter(e=>e.matches(avatarSelector) && avatar(e));
    const lineElements=header.filter(e=>e.matches('span,time,abbr,a,strong,div,b,p'));
    const times=lineElements.filter(e=>timePattern.test(n(text(e))) || timePattern.test(n(e.getAttribute('aria-label'))));
    return {head,links,authorLinks,avatars,times,lineElements};
  }
  function cardFor(message) {
    const semantic=message.closest(cardSelector);
    if(semantic && !semantic.closest(excluded))return semantic;
    for(let parent=message.parentElement,depth=0;parent && depth<16;parent=parent.parentElement,depth++){
      if(parent.matches('main,[role="main"],[role="feed"],body') || parent.closest(excluded))break;
      const marks=landmarks(parent,message);
      if((marks.head || marks.authorLinks.length || marks.avatars.length) && marks.times.length){
        // A feed container with multiple posts is not an individual post.
        if(q(parent,cardSelector).length>1)return null;
        return parent;
      }
    }
    return null;
  }
  function read({message,authorUrl,authorName,authorAvatar,authorAvatars=[],startedAt,destination,now=Date.now(),baselineNodes,requireIdentity=true}) {
    const wanted=exactText(message),matches=exactMessages(wanted),cards=new Map();
    for(const msg of matches.nodes){const card=cardFor(msg);if(card && !cards.has(card))cards.set(card,msg);}
    const rows=[];
    for(const [card,msg] of cards){
      const marks=landmarks(card,msg),expectedProfile=profile(authorUrl);
      const hasUrl=!!expectedProfile && marks.authorLinks.some(a=>profile(a.href)===expectedProfile);
      const authorParts=marks.head?[marks.head,...q(marks.head,'a,span,strong,div,b,p')]:marks.lineElements;
      const hasName=!!authorName && authorParts.some(e=>own(e,card) && n(text(e))===n(authorName));
      const expectedAvatars=new Set([authorAvatar,...authorAvatars].filter(Boolean));
      const avatarMatch=!!expectedAvatars.size && marks.avatars.some(e=>expectedAvatars.has(avatar(e)));
      const postUrl=marks.links.map(a=>globalThis.II.postUrl(a.href,destination)).find(Boolean) || null;
      const stamp=marks.lineElements.find(e=>e.hasAttribute('datetime') || e.hasAttribute('data-utime'));
      const ts=stamp?(stamp.hasAttribute('data-utime')?Number(stamp.getAttribute('data-utime'))*1000:Date.parse(stamp.getAttribute('datetime'))):NaN;
      const time=marks.times.flatMap(e=>[text(e),e.getAttribute('aria-label')]).find(t=>timeMatch(t,startedAt,now));
      const recent=!!time || (Number.isFinite(ts) && ts>=startedAt-5000 && ts<=startedAt+30000);
      const pending=marks.lineElements.some(e=>/^(aguardando aprovacao|pendente de aprovacao|pending approval)[.!]?$/.test(n(text(e))));
      const photos=q(card,'img').filter(e=>{
        if(!own(e,card) || !shown(e) || !e.complete || e.naturalWidth<=0 || e.getBoundingClientRect().width<100 || e.getBoundingClientRect().top<msg.getBoundingClientRect().top)return false;
        const label=n([e.alt,e.getAttribute('aria-label'),e.currentSrc || e.src].join(' '));
        return !/perfil|profile|avatar|emoji|smiley/.test(label);
      }).length;
      const videos=q(card,'video').filter(e=>own(e,card) && shown(e) && e.getBoundingClientRect().width>=100 && e.getBoundingClientRect().top>=msg.getBoundingClientRect().top).length;
      const authorMatch=requireIdentity?(hasUrl || (hasName && avatarMatch)):true;
      rows.push({node:card,postUrl,textMatch:messageMatches(msg,wanted),authorMatch,timeMatch:recent,photos,videos,pending,existedBefore:!!baselineNodes?.has(card),
        authorMethod:hasUrl?'profile_link':hasName && avatarMatch?'name_and_avatar':'unmatched',timeText:time || (Number.isFinite(ts)?new Date(ts).toISOString():null),
        structure:{cardTag:card.tagName,role:card.getAttribute('role'),pagelet:card.getAttribute('data-pagelet'),messageTag:msg.tagName,messageAttribute:msg.hasAttribute('data-ad-preview') || msg.hasAttribute('data-ad-comet-preview'),headerFound:!!marks.head,profileLinks:marks.authorLinks.length,timeElements:marks.times.length,avatarMatched:avatarMatch,nameMatched:hasName}});
    }
    const shapes=matches.nodes.slice(0,3).map(msg=>{
      const path=[];for(let el=msg,depth=0;el && depth<10;el=el.parentElement,depth++)path.push({tag:el.tagName,role:el.getAttribute('role'),pagelet:el.getAttribute('data-pagelet'),headings:q(el,'h2,h3,[role="heading"]').length});return path;
    });
    return {rows,matchingCount:rows.filter(r=>r.textMatch && r.authorMatch).length,freshMatchingCount:rows.filter(r=>r.textMatch && r.authorMatch && r.timeMatch).length,complete:matches.complete,exactTextElements:matches.nodes.length,readerStats:{elementsExamined:matches.visited || 0,semanticCards:q(document,cardSelector).length,messageAncestors:shapes}};
  }
  globalThis.IIFeedReader={version,identity,identityReady,read,profile,avatar,timeMatch};
})();
