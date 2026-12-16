import test from 'node:test';
import assert from 'node:assert/strict';
import {portfolioReleaseReview} from '../infra/telegram-portfolio-release.js';

const env = {TELEGRAM_CHAT_ID: '42', TELEGRAM_WEBHOOK_SECRET: 'test-secret',
  TELEGRAM_BOT_TOKEN: 'test-bot', GITHUB_TOKEN: 'test-gh', GITHUB_REPOSITORY: 'test/owner'};
const review = {schema: 'tayvoriq-artifact-approval', state: 'PENDING', review_channel: 'portfolio_telegram',
  review_id: 123, portfolio_release_id: 'chiba-v3', telegram_message_id: 24,
  files_sha256: {'short_youtube.mp4': 'a'.repeat(64)},
  portfolio_delivery: {state: 'READY', message_id: 24, buttons_confirmed: true, id: 'button-click'}};

function callback({action = 'approve', messageId = 24, actor = 42, secret = 'test-secret'} = {}) {
  return new Request('https://worker.invalid', {method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-Telegram-Bot-Api-Secret-Token': secret},
    body: JSON.stringify({callback_query: {id: 'callback-123', data: 'tayvoriq:portfolio:' + action + ':123',
      from: {id: actor, is_bot: false}, message: {message_id: messageId, chat: {id: 42, type: 'private'},
        from: {id: 1234, is_bot: true}}}})});
}

function configure(t, initial) {
  let decision = structuredClone(initial);
  const changes = [];
  const telegram = [];
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    if (url.startsWith('https://api.telegram.org/')) {
      telegram.push({method: url.split('/').at(-1), body: JSON.parse(options.body)});
      return Response.json({ok: true});
    }
    assert.match(url, /\/contents\/.automation\/tayvoriq-artifact-decisions\/123\.json/);
    if (options.method === 'PUT') {
      const body = JSON.parse(options.body);
      assert.equal(body.sha, 'current-sha');
      decision = JSON.parse(Buffer.from(body.content, 'base64'));
      changes.push(decision);
      return Response.json({ok: true});
    }
    return Response.json({sha: 'current-sha', encoding: 'base64',
      content: Buffer.from(JSON.stringify(decision)).toString('base64')});
  });
  return {changes, telegram};
}

test('wrong webhook, wrong owner and stale review cannot authorize a publication', async t => {
  const {changes} = configure(t, review);
  assert.equal((await portfolioReleaseReview(callback({secret: 'bad'}), env)).status, 401);
  assert.equal(await (await portfolioReleaseReview(callback({actor: 99}), env)).text(), 'ignored');
  assert.equal(await (await portfolioReleaseReview(callback({messageId: 25}), env)).text(), 'stale review');
  assert.equal(changes.length, 0);
});

test('one click approves the exact review and a duplicate callback has no effect', async t => {
  const {changes, telegram} = configure(t, review);
  assert.equal((await portfolioReleaseReview(callback(), env)).status, 200);
  assert.equal(changes[0].state, 'APPROVED');
  assert.equal(changes[0].decided_via, 'telegram_callback');
  assert.equal(changes[0].telegram_message_id, 24);
  assert.equal(changes[0].decision_id, 'callback-123');
  assert.equal(telegram[0].method, 'answerCallbackQuery');
  await portfolioReleaseReview(callback(), env);
  assert.equal(changes.length, 1);
});

test('reject asks for a reason and only the reason saves a decision', async t => {
  const {changes, telegram} = configure(t, review);
  await portfolioReleaseReview(callback({action: 'reject'}), env);
  assert.equal(changes.length, 0);
  assert.equal(telegram[0].body.reply_markup.inline_keyboard[0][0].callback_data, 'tayvoriq:portfolio:voice:123');
  await portfolioReleaseReview(callback({action: 'voice'}), env);
  assert.equal(changes[0].state, 'REJECTED');
  assert.equal(changes[0].rejection_reason, 'Stimme oder Ton');
});

test('dated release is held on the first rejection tap, even before a reason is selected', async t => {
  const {changes} = configure(t, {...review, target_date: '2026-12-16'});
  await portfolioReleaseReview(callback({action:'reject'}), env);
  assert.equal(changes[0].state, 'PENDING');
  assert.equal(changes[0].daily_hold, true);
  assert.equal(await (await portfolioReleaseReview(callback(), env)).text(), 'held');
  await portfolioReleaseReview(callback({action:'cancel'}), env);
  assert.equal(changes[1].daily_hold, undefined);
  await portfolioReleaseReview(callback({action:'reject'}), env);
  await portfolioReleaseReview(callback({action:'voice'}), env);
  assert.equal(changes[3].state, 'REJECTED');
});
