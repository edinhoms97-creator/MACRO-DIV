/* Pure confirmation rules. The reader supplies observations; no rule clicks or submits. */
(() => {
  'use strict';
  const reasons={
    not_submitted:'O envio ainda não foi acionado.',
    editor_open:'O editor ainda está aberto.',
    wrong_group:'A página não corresponde ao grupo escolhido.',
    identity_missing:'Não foi possível identificar o autor no editor.',
    no_cards:'Não foi encontrado um cartão de publicação com a mensagem enviada.',
    author_mismatch:'O autor do cartão não corresponde ao autor capturado no editor.',
    text_mismatch:'O texto completo não corresponde à mensagem enviada.',
    time_missing:'Não foi possível conferir o horário da publicação.',
    old_card:'O cartão já existia antes do envio.',
    old_link:'O link da publicação já existia antes do envio.',
    no_new_occurrence:'Não apareceu uma ocorrência adicional da mensagem; o cartão pode ser uma atualização de um post antigo.',
    incomplete_baseline:'A leitura anterior ao envio ficou incompleta.',
    media_missing:'As mídias esperadas ainda não apareceram no post.',
    confirmed:'Autor, mensagem, horário e publicação nova confirmados.'
  };
  function decide({armed,editorOpen,sameGroup,identityReady,baseline,current,card,expectedPhotos=0,expectedVideos=0,requireIdentity=true}) {
    const checks={
      envio:!!armed,editorFechado:!editorOpen,grupo:!!sameGroup,identidade:requireIdentity?!!identityReady:null,
      autor:requireIdentity?!!card?.authorMatch:null,texto:!!card?.textMatch,horario:!!card?.timeMatch,
      midia:!expectedPhotos && !expectedVideos?null:(card?.photos || 0)>=expectedPhotos && (card?.videos || 0)>=expectedVideos,
      novo:false
    };
    const fail=reason=>({ok:false,reason,checks});
    if(!armed)return fail('not_submitted');
    if(editorOpen)return fail('editor_open');
    if(!sameGroup)return fail('wrong_group');
    if(requireIdentity&&!identityReady)return fail('identity_missing');
    if(!card)return fail('no_cards');
    if(requireIdentity&&!card.authorMatch)return fail('author_mismatch');
    if(!card.textMatch)return fail('text_mismatch');
    if(!card.timeMatch)return fail('time_missing');
    if(!baseline || !Array.isArray(baseline.links) || !baseline.complete || !current?.complete)return fail('incomplete_baseline');
    if(card.postUrl && baseline.links.includes(card.postUrl))return fail('old_link');
    // A distinct permalink is stronger than the text signature, but only when
    // the pre-submit feed was read completely enough to rule out an old post.
    if(card.postUrl)checks.novo=true;
    else {
      if(card.existedBefore)return fail('old_card');
      const freshIncrease=Number.isInteger(current.freshMatchingCount) && Number.isInteger(baseline.freshMatchingCount) && current.freshMatchingCount>baseline.freshMatchingCount;
      if(current.matchingCount<=baseline.matchingCount && !freshIncrease)return fail('no_new_occurrence');
      checks.novo=true;
    }
    if(checks.midia===false)return fail('media_missing');
    return {ok:true,reason:'confirmed',checks};
  }
  const api={decide,reasons};
  globalThis.IIVerification=api;
  if(typeof module!=='undefined')module.exports=api;
})();
