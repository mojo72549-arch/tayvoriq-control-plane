// Only the delivered portfolio master in the owner's private bot chat can be decided here.
const actionPattern = /^tayvoriq:portfolio:(approve|reject|cancel|voice|visuals|content):([1-9]\d{0,15})$/;
const reasons = {voice: 'Stimme oder Ton', visuals: 'Bildmaterial oder Schnitt', content: 'Inhalt oder Text'};
const approveButton = '✅ Freigeben';
const rejectButton = '❌ Ablehnen';

function keyboard(id, showReasons = false) {
  const button = (text, action) => ({text, callback_data: 'tayvoriq:portfolio:' + action + ':' + id});
  return {inline_keyboard: showReasons
    ? [...Object.entries(reasons).map(([action, text]) => [button(text, action)]), [button('Zurück', 'cancel')]]
    : [[button(approveButton, 'approve'), button(rejectButton, 'reject')]]};
}

async function repository(env, path, body) {
  const response = await fetch('https://api.github.com/repos/' + env.GITHUB_REPOSITORY + '/contents/' + path,
    {method: body ? 'PUT' : 'GET', cache: 'no-store', signal: AbortSignal.timeout(8000),
      headers: {Authorization: 'Bearer ' + env.GITHUB_TOKEN, Accept: 'application/vnd.github+json',
        'Content-Type': 'application/json', 'User-Agent': 'tayvoriq-portfolio-review'},
      ...(body ? {body: JSON.stringify(body)} : {})});
  if (!response.ok) throw Error('PORTFOLIO_DECISION_UNCONFIRMED');
  return response.json();
}

async function telegram(env, method, data) {
  const response = await fetch('https://api.telegram.org/bot' + env.TELEGRAM_BOT_TOKEN + '/' + method, {
    method: 'POST', headers: {'Content-Type': 'application/json'}, signal: AbortSignal.timeout(8000),
    body: JSON.stringify(data)});
  const result = await response.json();
  if (method === 'editMessageReplyMarkup' && response.status === 400
      && String(result.description || '').toLowerCase().includes('message is not modified')) return;
  if (!response.ok || result.ok !== true) throw Error('TELEGRAM_PORTFOLIO_CALLBACK_UNCONFIRMED');
}

function pendingMessage(binding, reviewId, callback) {
  const delivery = binding?.portfolio_delivery;
  const messageId = callback.message.message_id;
  // A signed Telegram callback is proof that the keyboard was already visible if
  // the delivery worker is between editing the message and recording READY.
  return binding?.schema === 'tayvoriq-artifact-approval' && binding.review_channel === 'portfolio_telegram'
    && String(binding.review_id) === reviewId && /^[a-z0-9-]{3,60}$/.test(binding.portfolio_release_id || '')
    && /^[a-f0-9]{64}$/.test(binding.files_sha256?.['short_youtube.mp4'] || '')
    && delivery?.message_id === messageId && binding.telegram_message_id === messageId
    && (delivery.state === 'SENT' || (delivery.state === 'READY' && delivery.buttons_confirmed === true));
}

export async function portfolioReleaseReview(request, env) {
  if (request.method !== 'POST') return null;
  let update;
  try { update = await request.clone().json(); } catch { return null; }
  const callback = update?.callback_query;
  const match = actionPattern.exec(callback?.data || '');
  if (!match) return null;
  if (!env.TELEGRAM_WEBHOOK_SECRET || request.headers.get('X-Telegram-Bot-Api-Secret-Token') !== env.TELEGRAM_WEBHOOK_SECRET) {
    return new Response('unauthorized', {status: 401});
  }
  const owner = String(env.TELEGRAM_CHAT_ID || '');
  const source = callback.message;
  if (!owner || String(callback.from?.id) !== owner || callback.from?.is_bot !== false
      || source?.chat?.type !== 'private' || String(source.chat.id) !== owner || source.from?.is_bot !== true
      || !Number.isSafeInteger(source.message_id) || source.message_id <= 0
      || typeof callback.id !== 'string' || !callback.id) return new Response('ignored');

  const [, action, reviewId] = match;
  const path = '.automation/tayvoriq-artifact-decisions/' + reviewId + '.json';
  const answer = (text, show_alert = false) => telegram(env, 'answerCallbackQuery', {callback_query_id: callback.id, text, show_alert});
  const edit = reply_markup => telegram(env, 'editMessageReplyMarkup', {chat_id: owner, message_id: source.message_id, reply_markup});
  try {
    const file = await repository(env, path + '?ref=main');
    if (!file.sha || file.encoding !== 'base64') throw Error('PORTFOLIO_DECISION_UNREADABLE');
    const binding = JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(file.content.replace(/\s/g, '')), c => c.charCodeAt(0))));
    if (!pendingMessage(binding, reviewId, callback) || binding.state !== 'PENDING') {
      await answer('Für diese Nachricht ist die Entscheidung bereits abgeschlossen oder die Fassung wurde erneut abgerufen.', true);
      return new Response('stale review');
    }
    if (action === 'reject' || action === 'cancel') {
      if (binding.target_date) {
        const updated = {...binding};
        if (action === 'reject') updated.daily_hold = true;
        else delete updated.daily_hold;
        const bytes = new TextEncoder().encode(JSON.stringify(updated, null, 2) + '\n');
        await repository(env, path, {branch: 'main', sha: file.sha,
          message: 'Save Telegram schedule hold for ' + reviewId,
          content: btoa(Array.from(bytes, byte => String.fromCharCode(byte)).join(''))});
      }
      await edit(keyboard(reviewId, action === 'reject'));
      await answer(action === 'reject' ? 'Wähle einen Ablehnungsgrund.' : 'Freigabe offen.');
      return new Response('ok');
    }
    const approved = action === 'approve';
    if (approved && binding.daily_hold) {
      await answer('Die Fassung ist angehalten. Wähle einen Grund oder gehe zurück.', true);
      return new Response('held');
    }
    const decision = {...binding, state: approved ? 'APPROVED' : 'REJECTED',
      decided_via: 'telegram_callback', decided_at: new Date().toISOString(), decision_id: callback.id,
      portfolio_delivery: {...binding.portfolio_delivery, state: 'READY', buttons_confirmed: true},
      ...(approved ? {} : {rejection_reason: reasons[action]})};
    const bytes = new TextEncoder().encode(JSON.stringify(decision, null, 2) + '\n');
    await repository(env, path, {branch: 'main', sha: file.sha,
      message: 'Record Telegram portfolio decision ' + reviewId,
      content: btoa(Array.from(bytes, byte => String.fromCharCode(byte)).join(''))});
    await answer(approved ? 'Freigabe gespeichert. Der YouTube-Upload startet.' : 'Ablehnung und Grund gespeichert.').catch(() => {});
    await edit({inline_keyboard: []}).catch(() => {});
    return new Response('ok');
  } catch {
    await answer('Die Entscheidung konnte gerade nicht bestätigt werden. Tippe erneut auf den aktuellen Button.', true).catch(() => {});
    return new Response('portfolio decision unavailable', {status: 503});
  }
}
