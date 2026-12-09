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

async function requestCut(env, id, updateId) {
  const backlog = await control(env, 'contents/state/tayvoriq-portfolio-backlog.json?ref=main');
  const previews = backlog?.schema === 'tayvoriq-portfolio-backlog-v1'
    ? backlog.batches.flatMap(batch => batch.items)
      .filter(item => item.state === 'CUT_READY' && item.placement === 'VIDEOVORRAT' && item.telegram_preview?.id === id)
    : [];
  const preview = previews.length === 1 ? previews[0].telegram_preview : null;
  if (!preview || !/^[a-f0-9]{64}$/.test(preview.sha256 || '')
      || !/^[a-f0-9]{40}$/.test(preview.studio_commit || '')) {
    return 'Diese Schnittfassung ist gerade nicht im Videovorrat abrufbar.';
  }
  await control(env, 'dispatches', {
    event_type: 'tayvoriq_telegram_cut',
    client_payload: {id, sha256: preview.sha256, update_id: updateId}
  });
  return 'Abruf angefordert. Die Schnittfassung kommt in diesen Chat.';
}

export async function portfolioTelegram(request, env) {
  if (request.method !== 'POST') return null;
  let update;
  try { update = await request.clone().json(); } catch { return null; }
  const {message} = update;
  const command = String(message?.text || '').trim();
  const match = commandPattern.exec(command);
  const cut = /^\/start(?:@\w+)?\s+schnitt_([a-z0-9][a-z0-9-]{2,43})$/.exec(command);
  if (!match && !cut) return null;

  if (!env.TELEGRAM_WEBHOOK_SECRET
      || request.headers.get('X-Telegram-Bot-Api-Secret-Token') !== env.TELEGRAM_WEBHOOK_SECRET) {
    return new Response('unauthorized', {status: 401});
  }
  const owner = String(env.TELEGRAM_CHAT_ID || '');
  if (!owner || message.chat?.type !== 'private' || message.from?.is_bot !== false
      || String(message.chat.id) !== owner || String(message.from.id) !== owner) {
    return new Response('ignored');
  }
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
