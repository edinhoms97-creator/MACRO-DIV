/* Visible Facebook feedback for the feed monitor. The modal catalog records its own explicit submissionId confirmation separately. */
(() => {
  'use strict';
  const runtimeVersion = 'identity-active-dialog-v2';
  const norm = s => String(s || '').normalize('NFD').replace(/[\u0300-\u036f\u200B-\u200D\uFEFF]/g, '').replace(/\s+/g, ' ').trim().toLowerCase();
  const visible = el => !!el?.isConnected && !!el.getClientRects().length && !el.closest('[hidden], [aria-hidden="true"]') && getComputedStyle(el).visibility !== 'hidden';
  const textOf = el => (el.innerText || '').replace(/\s+/g, ' ').trim();
  const excluded = '[role="article"], [data-ad-preview="message"], [data-ad-comet-preview="message"], [contenteditable="true"], [role="navigation"], nav, [role="comment"], [aria-label="Notificações"], [aria-label="Notifications"], [aria-label="Prévia"], [aria-label="Preview"]';
  const regions = '[role="alert"], [role="status"], [aria-live="polite"], [aria-live="assertive"], [role="dialog"]';

  function classify(value, submitted = false) {
    const t = norm(value);
    // A group requirement describes future moderation, not the result of our action.
    if (/^(?:todas as publicacoes|all posts).*(?:aprov|approv)/.test(t)) return null;
    if (/(?:sua conta|your account).{0,60}(?:suspens|suspend|restrit|restricted)|(?:voce (?:foi |esta )?)?temporariamente bloquead|you(?:'re| are| have been) temporarily blocked|we limit how often|limitamos a frequencia|confirme sua identidade|confirm your identity/.test(t)) return {status:'restrito',pause:true};
    if (/(?:voce|sua participacao).{0,80}(?:suspens|suspens[oa])|you(?: have been|'ve been| are|'re| were).{0,40}(?:suspended|muted)|(?:voce|you).{0,30}(?:suspens|suspended).{0,40}(?:grupo|group)/.test(t)) return {status:'suspenso'};
    if (/voce nao pode (?:publicar|postar|comentar|participar)|you (?:can't|cannot|can no longer) post|apenas (?:os )?administradores podem publicar|only admins can post|(?:grupo|group).{0,35}(?:foi pausado|esta pausado|has been paused|is paused)|(?:marketplace).{0,40}(?:nao esta disponivel|isn't available|is not available)|este conteudo nao esta disponivel|this content isn't available/.test(t)) return {status:'indisponivel'};
    if (/nao foi possivel (?:publicar|enviar|criar (?:o )?anuncio)|erro ao publicar|could(?: not|n't) (?:publish|post|create your listing)|failed to (?:publish|post)|(?:sua publicacao|seu anuncio|your (?:post|listing)).{0,40}(?:removid|recusad|rejeitad|removed|declined|rejected)|(?:publicacao|anuncio) (?:foi )?(?:removid[oa]|recusad[oa]|rejeitad[oa])/.test(t)) return {status:'falha'};
    if (!submitted) return null;
    if (/(?:seu anuncio|your listing|anuncio).{0,60}(?:em analise|sendo analisad|esta pendente|is pending|under review|being reviewed)|(?:estamos analisando|we(?:'re| are) reviewing).{0,30}(?:seu anuncio|your listing)/.test(t)) return {status:'analise'};
    if (/(?:sua publicacao|sua postagem|seu post|your post|publicacao|postagem).{0,60}(?:aguardando (?:aprovacao|analise)|pendente de aprovacao|foi enviad[oa] para (?:analise|aprovacao)|is pending|pending approval|awaiting approval|submitted for approval)|(?:publicacao|postagem) enviada.{0,40}(?:administrad|aprovacao|analise)|(?:your post).{0,50}(?:sent|submitted).{0,30}(?:admins|approval)|(?:sua publicacao|seu post).{0,60}(?:sera analisad|precisa ser aprovad)/.test(t)) return {status:'pendente'};
    // Deliberately avoid bare "Publicado", "Concluído", "Enviado" and "Sucesso".
    if (/^classificado publicado(?: com sucesso)?[.!]?$/.test(t)) return {status:'sucesso'};
    if (/^(?:(?:sua (?:publicacao|postagem)|seu (?:post|anuncio)) (?:foi |esta |esta agora )?(?:publicad[oa]|ativo)(?: com sucesso)?|(?:publicacao|postagem|anuncio) publicad[oa](?: com sucesso)?|(?:your (?:post|listing)|post|listing) (?:was |has been |is now |is )?(?:published|posted|live)(?: successfully)?|successfully (?:posted|published))[.!]?(?:\s+(?:ver|view|see) (?:publicacao|postagem|anuncio|post|listing)[.!]?)?$/.test(t)) return {status:'sucesso'};
    return null;
  }
  function candidates(root = document) {
    // Small visible notices outside feeds, comments and editable content are also read.
    const all = new Set(root.querySelectorAll(`${regions}, main p, [role="main"] p, main span, [role="main"] span, main h2, [role="main"] h2, [role="dialog"] h1, [role="dialog"] h2, [role="dialog"] [role="heading"]`));
    // Portal dialogs may live outside main. Read their title separately from upsell content.
    for(const dialog of root.querySelectorAll('[role="dialog"][aria-labelledby]')){
      if(!visible(dialog))continue;
      for(const id of (dialog.getAttribute('aria-labelledby') || '').split(/\s+/)){
        const title=document.getElementById(id);
        if(title && dialog.contains(title))all.add(title);
      }
    }
    if (root.matches?.(regions)) all.add(root);
    return [...all].filter(el => visible(el) && !el.closest(excluded) && !el.querySelector('[role="article"], [contenteditable="true"], input:not([type="button"]), textarea') && textOf(el).length <= 700);
  }
  function evidence(el, kind = 'facebook_message', stage = 'resultado') {
    return {kind,stage,text:textOf(el).slice(0,700),url:location.href,observedAt:Date.now()};
  }
  function outcome(match, ev) {
    const labels = {sucesso:'Facebook confirmou a publicação.',pendente:'Facebook informou que a publicação aguarda aprovação da administração.',analise:'Facebook informou que o anúncio está em análise.',suspenso:'Facebook informou suspensão da participação.',restrito:'Facebook informou uma restrição. A fila foi interrompida.',indisponivel:'Facebook informou que a postagem está indisponível.',falha:'Facebook informou falha na publicação.'};
    return {status:match.status,motivo:labels[match.status],restricao:!!match.pause,evidence:ev,keepTab:['restrito','suspenso','falha'].includes(match.status)};
  }
  function preflight(ignoreTexts = []) {
    if (/\/(?:login|checkpoint|two_step_verification)(?:\/|$)/.test(location.pathname) || document.querySelector('input[type="password"]')) {
      return {status:'restrito',restricao:true,keepTab:true,motivo:'Facebook abriu uma tela de login ou verificação. A fila foi interrompida.',evidence:{kind:'login_screen',stage:'antes do envio',text:'Tela de login/verificação',url:location.href,observedAt:Date.now()}};
    }
    for (const el of candidates()) {
      if(ignoreTexts.some(value=>norm(value).length>3 && norm(textOf(el)).includes(norm(value))))continue;
      const match = classify(textOf(el));
      if (match) return outcome(match, evidence(el,'facebook_message','antes do envio'));
    }
    return null;
  }
  function observation(status, reason, stage = 'preenchimento') {
    return {status,motivo:reason,keepTab:['manual','incerto','sem_editor'].includes(status),evidence:{kind:'observation',stage,text:reason,url:location.href,observedAt:Date.now()}};
  }
  function composerIdentity(root) {
    return globalThis.IIFeedReader?.identity(root) || {};
  }
  function identityReady(value) {
    return globalThis.IIFeedReader?.identityReady(value) || false;
  }
  function createMonitor({message,destination,kind,composerOpen,authorUrl,authorName,authorAvatar,authorAvatars,source,diagnostic:identityDiagnostic,requireIdentity=false,ignoreTexts=[],resumeContext=null,expectedPhotos=0,expectedVideos=0}) {
    const rules=globalThis.IIVerification,reader=globalThis.IIFeedReader;
    if(!rules || !reader)throw Error('Atualização incompleta: copie também verification.js e feed-reader.js e recarregue a extensão.');
    const startedAt=resumeContext?.submittedAt || Date.now();
    const identity=resumeContext?.identity || {authorUrl,authorName,authorAvatar,authorAvatars,source,diagnostic:identityDiagnostic};
    const oldNodes=new WeakSet(),found=new Map();
    let beforeNotices=new Set(resumeContext?.beforeNotices || []),baseline=resumeContext?.baseline || null;
    let armed=false,observer,dirty=true,lastSample=0,report=null,lastReason='not_submitted',best=null;
    const ready=requireIdentity?(reader.identityReady?reader.identityReady(identity):!!(identity.authorUrl || (identity.authorName && identity.authorAvatar))):true;
    // Common posts require a verified author in the active composer. There is
    // no missing-identity fallback that could authorize a publication.
    if(requireIdentity && !ready)throw Error('Autor não identificado antes do envio. Nenhuma publicação foi acionada.');
    const scan=()=>reader.read({message,destination,...identity,startedAt,baselineNodes:oldNodes,requireIdentity});
    function captureBaseline() {
      beforeNotices=new Set(candidates().map(textOf).filter(value=>classify(value,true)));
      const snapshot=scan();snapshot.rows.forEach(r=>oldNodes.add(r.node));
      baseline={matchingCount:snapshot.matchingCount,freshMatchingCount:snapshot.freshMatchingCount,complete:snapshot.complete,links:[...new Set(snapshot.rows.map(r=>r.postUrl).filter(Boolean))]};
    }
    function context() {
      return {schema:1,submittedAt:startedAt,kind:kind || (requireIdentity?'common':'sale'),requireIdentity:!!requireIdentity,identity,baseline,beforeNotices:[...beforeNotices].slice(0,100),expectedPhotos,expectedVideos};
    }
    function readNotice(el) {
      const value=textOf(el);
      if(!armed || beforeNotices.has(value) || !value || nContainsMessage(value))return;
      const match=classify(value,true);
      if(match && !found.has(match.status))found.set(match.status,outcome(match,evidence(el)));
    }
    function nContainsMessage(value) {
      return (norm(message) && norm(value).includes(norm(message))) || ignoreTexts.some(t=>norm(t).length>3 && norm(value).includes(norm(t)));
    }
    function sample(force=false) {
      if(!armed)return;
      const now=Date.now();if(!force && now-lastSample<800)return;
      lastSample=now;dirty=false;candidates().forEach(readNotice);
      const open=!!composerOpen(),sameGroup=globalThis.II.sameGroupUrl(location.href,destination);
      let snapshot;
      try{snapshot=scan();}catch(error){
        for(const status of ['sucesso','pendente'])if(found.get(status)?.evidence?.kind==='own_post')found.delete(status);
        lastReason='reader_error';
        report={schema:1,version:reader.version,reader:'visible_feed_v3',observedAt:now,reason:lastReason,summary:'Falha ao ler a estrutura da página: '+String(error.message || error).slice(0,180),checks:{envio:armed,editorFechado:!open,grupo:sameGroup,identidade:ready}};
        return;
      }
      const decisions=snapshot.rows.map(card=>({card,decision:rules.decide({armed,editorOpen:open,sameGroup,identityReady:ready,baseline,current:snapshot,card,expectedPhotos,expectedVideos,requireIdentity})}));
      const winner=decisions.find(r=>r.decision.ok);
      const ranked=decisions.slice().sort((a,b)=>Object.values(b.decision.checks).filter(Boolean).length-Object.values(a.decision.checks).filter(Boolean).length);
      best=winner || ranked[0] || {card:null,decision:rules.decide({armed,editorOpen:open,sameGroup,identityReady:ready,baseline,current:snapshot,card:null,expectedPhotos,expectedVideos,requireIdentity})};
      lastReason=best.decision.reason;
      report={schema:1,version:reader.version,reader:'visible_feed_v3',observedAt:now,reason:lastReason,summary:rules.reasons[lastReason],identity:{profile:!!identity.authorUrl,name:!!identity.authorName,avatar:!!identity.authorAvatar,source:identity.source,capture:identity.diagnostic},baseline:{...baseline,links:baseline.links.length},current:{matchingCount:snapshot.matchingCount,freshMatchingCount:snapshot.freshMatchingCount,exactTextElements:snapshot.exactTextElements,complete:snapshot.complete},checks:best.decision.checks,readerStats:snapshot.readerStats,
        candidates:ranked.slice(0,5).map(({card,decision})=>({reason:decision.reason,checks:decision.checks,authorMethod:card.authorMethod,timeText:card.timeText,postUrl:card.postUrl,photos:card.photos,structure:card.structure}))};
      if(winner){
        const c=winner.card,status=c.pending?'pendente':'sucesso';
        found.set(status,{status,postUrl:c.postUrl,motivo:c.pending?'Sua publicação aparece aguardando aprovação.':'Publicação nova confirmada pelo autor, mensagem, horário e comparação com o feed anterior.',evidence:{kind:'own_post',stage:'resultado',text:`Autor: ${identity.authorName || 'perfil correspondente'}. Mensagem: ${message}. Horário: ${c.timeText || 'recente'}. ${c.postUrl?'Link novo da publicação.':'Nova ocorrência no grupo, ausente antes do envio.'}`.slice(0,700),url:c.postUrl || destination,observedAt:now}});
      }else {
        // A transient card must remain valid until confirmation settles.
        for(const status of ['sucesso','pendente'])if(found.get(status)?.evidence?.kind==='own_post')found.delete(status);
      }
    }
    function finish(result) {
      const diagnostic=result.evidence?.kind==='facebook_message'?{schema:1,version:reader.version,reader:'facebook_message',observedAt:Date.now(),reason:'explicit_response',summary:result.motivo,checks:{envio:armed}}:report;
      return {...result,verification:context(),evidence:{...result.evidence,diagnostic}};
    }
    return {
      // The composer needs the same baseline/context that arm() captured before
      // authorizing the single submit click. Keep this API explicit; a missing
      // context must not be hidden by a mock or by an optional call.
      context:()=>context(),
      arm() {
        if(armed)return;
        if(!resumeContext)captureBaseline();
        if(!baseline)throw Error('A comparação anterior ao envio não foi registrada.');
        armed=true;observer=new MutationObserver(()=>{dirty=true;});
        observer.observe(document.body,{childList:true,subtree:true,characterData:true,attributes:true,attributeFilter:['aria-hidden','role','href','aria-label']});
      },
      stop(){observer?.disconnect();},
      async wait(timeout=45000){
        const deadline=Date.now()+timeout;let successSince=null;
        try {
          while(Date.now()<deadline){
            if(dirty || Date.now()-lastSample>=1500)sample();
            for(const status of ['restrito','suspenso','indisponivel','falha','pendente','analise'])if(found.has(status))return finish(found.get(status));
            if(found.has('sucesso')){
              successSince ??= Date.now();
              if(Date.now()-successSince>=2500 && !composerOpen()){
                sample(true);
                for(const status of ['restrito','suspenso','indisponivel','falha','pendente','analise'])if(found.has(status))return finish(found.get(status));
                if(found.has('sucesso'))return finish(found.get('sucesso'));
                successSince=null;
              }
            }else successSince=null;
            await new Promise(resolve=>setTimeout(resolve,250));
          }
          sample(true);
          return finish(observation('incerto','Envio acionado, mas falta confirmar: '+(rules.reasons[lastReason] || report?.summary || 'Leitura da página incompleta.')+' Confira o grupo antes de repetir.','após o clique'));
        } finally {observer?.disconnect();}
      }
    };
  }
  async function recheck({message,destination,verification}) {
    if(!verification || verification.schema!==1 || !verification.baseline || !Number.isFinite(verification.submittedAt))return observation('incerto','Esta tentativa não tem uma comparação anterior ao envio. Não é seguro confirmá-la automaticamente. Nenhum post foi reenviado.');
    const savedIdentity=verification.identity || {};
    const hasIdentity=!!(savedIdentity.authorUrl || (savedIdentity.authorName && savedIdentity.authorAvatar));
    const common=verification.kind==='common' || verification.requireIdentity===true || hasIdentity;
    const sale=verification.kind==='sale' || verification.requireIdentity===false;
    // Old contexts without a kind/identity requirement are not safe to guess.
    if(!common && !sale)return observation('incerto','O contexto da publicação não informa uma regra segura de identidade. A confirmação manual é necessária; nenhum post foi reenviado.');
    const kind=common?'common':'sale';
    const requireIdentity=common || verification.requireIdentity===true;
    const composerOpen=()=>{
      const api=globalThis.MacroDiv;
      const finder=kind==='sale'?api?.findSaleRoot:api?.findComposer;
      // Unknown composer state must not become evidence that the editor closed.
      return typeof finder==='function'?!!finder.call(api):true;
    };
    const monitor=createMonitor({message,destination,kind,composerOpen,resumeContext:verification,requireIdentity,expectedPhotos:verification.expectedPhotos || 0,expectedVideos:verification.expectedVideos || 0});
    monitor.arm();return monitor.wait(8000);
  }
  globalThis.IIEvidence={runtimeVersion,norm,visible,textOf,classify,preflight,observation,createMonitor,composerIdentity,identityReady,recheck};
})();
