// A public link carries a video ID. Only the owner's private Telegram chat can request it.
const commandPattern = /^\/(?:start(?:@\w+)?\s+vorrat_|abruf(?:@\w+)?\s+)([1-9]\d{0,15})$/i;

async function control(env, path, command) {
  const url = 'https://api.github.com/repos/' + env.GITHUB_REPOSITORY + '/' + path;
  const response = await fetch(url, {
    method: command ? 'POST' : 'GET',
    headers: {
      Authorization: 'Bearer ' + env.GITHUB_TOKEN,
      Accept: command ? 'application/vnd.github+json' : 'application/vnd.github.raw+json',
      'Content-Type': 'application/json',
      'User-Agent': 'tayvoriq-telegram-portfolio'
    },
    signal: AbortSignal.timeout(8000),
    ...(command ? {body: JSON.stringify(command)} : {cache: 'no-store'})
  });
  if (command) {
    if (response.status !== 204) throw Error('PORTFOLIO_RECALL_NOT_QUEUED');
    return;
  }
  if (response.status === 404) return null;
  if (!response.ok) throw Error('PORTFOLIO_STATE_UNAVAILABLE');
  return response.json();
}

async function requestVideo(env, run) {
  const [inventory, decision, publication, archive] = await Promise.all([
    control(env, 'contents/state/tayvoriq-ready-portfolio.json?ref=main'),
    control(env, 'contents/.automation/tayvoriq-artifact-decisions/' + run + '.json?ref=main'),
    control(env, 'contents/.automation/tayvoriq-publications/' + run + '.json?ref=main'),
    control(env, 'contents/state/tayvoriq-video-archive.json?ref=main')
  ]);
  if (publication || archive?.records?.some(item => Number(item.run_id) === run
      && item.kind !== 'rejected_version' && item.platforms?.youtube?.status === 'PUBLISHED')) {
    return 'Diese Fassung hat den Videovorrat bereits verlassen. Den Stand findest du im Control Center.';
  }
  const video = inventory?.schema === 'tayvoriq-ready-portfolio-v1'
    && inventory.videos?.find(item => item.run_id === run);
  if (!video || video.publish_allowed !== false
      || !/^[A-Za-z0-9_-]{4,80}$/.test(video.request_id || '')
      || !/^[a-f0-9]{64}$/.test(video.source_context_sha256 || '')
      || decision?.schema !== 'tayvoriq-artifact-approval' || Number(decision.review_id) !== run
      || decision.request_id !== video.request_id || decision.source_context_sha256 !== video.source_context_sha256) {
    return 'Diese Fassung ist nicht zum Abruf im Videovorrat verfügbar.';
  }
  const held = video.status === 'HELD' && decision.state === 'HELD';
  const pending = video.status === 'AWAITING_TELEGRAM' && decision.state === 'PENDING';
  if (!held && !pending) return 'Diese Fassung ist nicht mehr zum Abruf verfügbar.';
  const key = held ? 'telegram-stock-' + run + '-' + Date.parse(video.parked_at) : video.recall_key;
  if (held && !Number.isFinite(Date.parse(video.parked_at))) throw Error('PORTFOLIO_HOLD_UNVERIFIED');
  if (!key || !/^[A-Za-z0-9._:-]{1,100}$/.test(key)) throw Error('PORTFOLIO_RECALL_UNVERIFIED');
  const delivered = pending && decision.telegram_review_copies?.find(copy => copy.request_key === key
    && copy.status === 'DELIVERED' && copy.buttons_confirmed === true && Number.isSafeInteger(copy.message_id));
  if (delivered) return 'Das Video wurde bereits zur Freigabe in diesen Chat geschickt.';

  await control(env, 'dispatches', {
    event_type: 'tayvoriq_ready_portfolio',
    client_payload: {id: key, operation: 'resume', request_id: video.request_id, run_id: run, actor: 'telegram'}
  });
  return 'Abruf angefordert. Das Video kommt zur Freigabe in diesen Chat.';
}

async function availableCut(env, id) {
  const backlog = await control(env, 'contents/state/tayvoriq-portfolio-backlog.json?ref=main');
  const previews = backlog?.schema === 'tayvoriq-portfolio-backlog-v1'
    ? backlog.batches.flatMap(batch => batch.items)
      .filter(item => item.state === 'CUT_READY' && item.placement === 'VIDEOVORRAT' && !item.control_center_release && item.telegram_preview?.id === id)
    : [];
  const preview = previews.length === 1 ? previews[0].telegram_preview : null;
  return preview && /^[a-f0-9]{64}$/.test(preview.sha256 || '')
    && /^[a-f0-9]{40}$/.test(preview.studio_commit || '') ? preview : null;
}

async function requestCut(env, id, updateId) {
  const preview = await availableCut(env, id);
  if (!preview) return 'Diese Schnittfassung ist gerade nicht im Videovorrat abrufbar.';
  await control(env, 'dispatches', {
    event_type: 'tayvoriq_telegram_cut',
    client_payload: {id, sha256: preview.sha256, update_id: updateId}
  });
  return 'Abruf angefordert. Die Schnittfassung kommt in diesen Chat.';
}

const cutReviewActions = /^tcut:(ok|no|cancel|voice|visuals|content):([a-z0-9][a-z0-9-]{2,43})$/;
const cutReasons = {voice:'Stimme oder Ton',visuals:'Bildmaterial',content:'Inhalt oder Text'};

function cutKeyboard(id, needsReason = false) {
  const button = (text, action) => ({text,callback_data:'tcut:'+action+':'+id});
  return {inline_keyboard: needsReason
    ? [...Object.entries(cutReasons).map(([action,text])=>[button(text,action)]),[button('Zurück','cancel')]]
    : [[button('✅ Schnitt freigeben','ok'),button('❌ Ablehnen','no')]]};
}

async function telegramCutAction(env, method, body) {
  const response = await fetch('https://api.telegram.org/bot'+env.TELEGRAM_BOT_TOKEN+'/'+method, {
    method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),
    signal:AbortSignal.timeout(8000)
  });
  const result = await response.json();
  if (method === 'editMessageReplyMarkup' && response.status === 400
      && String(result.description || '').toLowerCase().startsWith('bad request: message is not modified')) return;
  if (!response.ok || result.ok !== true) throw Error('TELEGRAM_CUT_ACTION_UNCONFIRMED');
}

async function decideCut(env, preview, action, previous) {
  const file = 'contents/state/tayvoriq-portfolio-cut-decisions/'+preview.id+'.json';
  if (previous) return previous;
  const decision = {
    schema:'tayvoriq-portfolio-cut-decision-v1',id:preview.id,sha256:preview.sha256,
    state:action === 'ok' ? 'APPROVED' : 'REJECTED',
    ...(action === 'ok' ? {} : {reason:action}),
    publication_authorized:false,decided_at:new Date().toISOString()
  };
  const response = await fetch('https://api.github.com/repos/'+env.GITHUB_REPOSITORY+'/'+file, {
    method:'PUT',headers:{Authorization:'Bearer '+env.GITHUB_TOKEN,Accept:'application/vnd.github+json',
      'Content-Type':'application/json','User-Agent':'tayvoriq-telegram-cut-review'},
    body:JSON.stringify({branch:'main',message:'Record decision on portfolio cut '+preview.id,
      content:btoa(JSON.stringify(decision,null,2)+'\n')}),
    signal:AbortSignal.timeout(8000)
  });
  if (response.status === 201) return decision;
  if (response.status === 409 || response.status === 422) {
    const saved = await control(env,file+'?ref=main');
    if (saved?.id === preview.id && saved.sha256 === preview.sha256) return saved;
  }
  throw Error('PORTFOLIO_CUT_DECISION_UNCONFIRMED');
}

async function reviewCut(env, callback, action, id) {
  const messageId = callback.message?.message_id;
  if (!Number.isSafeInteger(messageId) || messageId <= 0 || !callback.id
      || callback.message.from?.is_bot !== true) return new Response('ignored');
  const answer = (text,alert=false) => telegramCutAction(env,'answerCallbackQuery',{
    callback_query_id:callback.id,text,show_alert:alert});
  const edit = (reply_markup) => telegramCutAction(env,'editMessageReplyMarkup',{
    chat_id:env.TELEGRAM_CHAT_ID,message_id:messageId,reply_markup});
  try {
    const preview = await availableCut(env,id);
    if (!preview) {
      await answer('Diese Schnittfassung ist nicht mehr aktuell.',true);
      return new Response('stale cut');
    }
    const previous = await control(env,'contents/state/tayvoriq-portfolio-cut-decisions/'+id+'.json?ref=main');
    if (previous && (previous.schema !== 'tayvoriq-portfolio-cut-decision-v1'
      || previous.id !== id || previous.sha256 !== preview.sha256
      || !['APPROVED','REJECTED'].includes(previous.state))) throw Error('CUT_DECISION_BINDING_CHANGED');
    if (!previous && (action === 'no' || action === 'cancel')) {
      await edit(cutKeyboard(id,action === 'no'));
      await answer(action === 'no' ? 'Wähle den Ablehnungsgrund.' : 'Entscheidung offen.');
      return new Response('ok');
    }
    const decision = await decideCut(env,preview,action,previous);
    await answer(decision.state === 'APPROVED' ? 'Schnittfreigabe gespeichert.' : 'Ablehnung und Grund gespeichert.');
    await edit({inline_keyboard:[]}).catch(()=>{});
  } catch {
    await answer('Die Entscheidung konnte gerade nicht bestätigt werden.',true).catch(()=>{});
  }
  return new Response('ok');
}

export async function portfolioTelegram(request, env) {
  if (request.method !== 'POST') return null;
  let update;
  try { update = await request.clone().json(); } catch { return null; }
  const {message,callback_query:callback} = update;
  const command = String(message?.text || '').trim();
  const match = commandPattern.exec(command);
  const cut = /^\/start(?:@\w+)?\s+schnitt_([a-z0-9][a-z0-9-]{2,43})$/.exec(command);
  const review = cutReviewActions.exec(String(callback?.data || ''));
  if (!match && !cut && !review) return null;

  if (!env.TELEGRAM_WEBHOOK_SECRET
      || request.headers.get('X-Telegram-Bot-Api-Secret-Token') !== env.TELEGRAM_WEBHOOK_SECRET) {
    return new Response('unauthorized', {status: 401});
  }
  const owner = String(env.TELEGRAM_CHAT_ID || '');
  const chat = review ? callback.message?.chat : message?.chat;
  const from = review ? callback.from : message?.from;
  if (!owner || chat?.type !== 'private' || from?.is_bot !== false
      || String(chat.id) !== owner || String(from.id) !== owner) {
    return new Response('ignored');
  }
  if (review) return reviewCut(env,callback,review[1],review[2]);
  const run = match ? Number(match[1]) : null;
  if (match && !Number.isSafeInteger(run)) return new Response('invalid video', {status: 400});
  if (cut && (!Number.isSafeInteger(update.update_id) || update.update_id <= 0)) {
    return new Response('invalid update', {status: 400});
  }

  let reply;
  try {
    reply = cut ? await requestCut(env, cut[1], update.update_id) : await requestVideo(env, run);
  } catch {
    reply = cut
      ? 'Der Abruf der Schnittfassung konnte gerade nicht bestätigt werden. Öffne den Abruflink erneut.'
      : 'Der Videoabruf konnte gerade nicht bestätigt werden. Öffne den Link erneut oder sende /abruf ' + run + '.';
  }
  // A reply failure must not cause another dispatch of an already accepted recall.
  await fetch('https://api.telegram.org/bot' + env.TELEGRAM_BOT_TOKEN + '/sendMessage', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({chat_id: owner, text: reply, reply_parameters: {message_id: message.message_id, allow_sending_without_reply: true}}),
    signal: AbortSignal.timeout(8000)
  }).catch(() => {});
  return new Response('ok');
}
