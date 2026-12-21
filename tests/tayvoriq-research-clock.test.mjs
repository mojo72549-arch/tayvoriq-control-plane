import assert from 'node:assert/strict';
import test from 'node:test';
import { requestResearchTick, requestShortsTick } from '../infra/tayvoriq-research-clock.js';

const env = {GITHUB_REPOSITORY:'example/automation', GITHUB_TOKEN:'fixture'};
const now = Date.parse('2026-11-23T12:30:00Z');
const retry = {state:'WAITING', slot:'morning', berlin_date:'2026-11-23',
  retry_at_epoch:now/1000 - 10, valid_until_epoch:now/1000 + 900};

function github(queue, receipt, files = {}) {
  const posts = [];
  const fetcher = async (url, request) => {
    if (url.endsWith('/dispatches')) {
      posts.push(JSON.parse(request.body));
      return new Response(null, {status:204});
    }
    const path = url.split('/contents/')[1].split('?')[0];
    const data = files[path] ?? (path.endsWith('/research-retry.json') ? queue :
      path.includes('/deliveries/') ? receipt : null);
    return data ? Response.json({encoding:'base64',content:btoa(JSON.stringify(data))}) :
      new Response(null, {status:404});
  };
  return {fetcher, posts};
}

test('an overdue retry wakes the original slot without a GitHub schedule event', async () => {
  const {fetcher, posts} = github(retry, null);
  assert.equal(await requestResearchTick(now, env, now, fetcher), true);
  assert.deepEqual(posts[0], {event_type:'tayvoriq_research_tick',client_payload:{
    berlin_date:'2026-11-23',slot:'morning',mode:'retry',scheduled_epoch:now/1000,
  }});
});

test('expired, delivered and not-yet-due work does not dispatch', async () => {
  for (const [queue, receipt] of [
    [{...retry,valid_until_epoch:now/1000}, null],
    [{...retry,retry_at_epoch:now/1000+10}, null],
    [retry,{selection_id:'20261123-morning-agentv2',telegram_delivery_verified:true,telegram_message_id:48}],
  ]) {
    const {fetcher,posts} = github(queue,receipt);
    assert.equal(await requestResearchTick(now,env,now,fetcher), false);
    assert.equal(posts.length,0);
  }
});

test('catch-up follows Berlin summer time and targets the evening slot', async () => {
  const summer = Date.parse('2026-08-23T17:05:00Z');
  const {fetcher, posts} = github(null, null);
  assert.equal(await requestResearchTick(summer,env,summer,fetcher), true);
  assert.equal(posts[0].client_payload.slot,'evening');
  assert.equal(posts[0].client_payload.mode,'catchup');
});

const pointer = '.github/state/tayvoriq-active-production-request.json';
const decision = '.automation/tayvoriq-artifact-decisions/123.json';
const status = '.automation/tayvoriq-agent-v2/review-trend-status/review-evening-123.json';
const boundReview = {
  [pointer]: {state:'COMPLETED', golden_path_run_id:123, selection_id:'20261122-evening-agentv2',
    request_id:'telegram-123-trend-1', source_context_sha256:'verified-context'},
  [decision]: {state:'REJECTED', review_id:'123', request_id:'telegram-123-trend-1',
    source_context_sha256:'verified-context', rejection_reason:'Original-Aufnahmen nötig', followup_action:'new_trends'},
};

test('a rejected review wakes the same bound replacement selection outside ordinary research hours', async () => {
  const {fetcher, posts} = github(null, null, boundReview);
  assert.equal(await requestResearchTick(now, env, now, fetcher), true);
  assert.deepEqual(posts[0].client_payload, {berlin_date:'2026-11-23', mode:'review', slot:'evening',
    selection_id:'review-evening-123', scheduled_epoch:now/1000});
});

test('a replacement is not woken after a verified result or when the decision is for a different review', async () => {
  const delivered = {selection_id:'review-evening-123', telegram_delivery_verified:true, telegram_message_id:8};
  for (const [receipt, files] of [
    [delivered, boundReview],
    [null, {...boundReview, [status]:{selection_id:'review-evening-123', state:'BLOCKED', telegram_notices:{BLOCKED:9}}}],
    [null, {...boundReview, [decision]:{...boundReview[decision], request_id:'different-request'}}],
  ]) {
    const {fetcher,posts} = github(null,receipt,files);
    assert.equal(await requestResearchTick(now,env,now,fetcher), false);
    assert.equal(posts.length,0);
  }
});

test('a failed bound repair wakes replacement research, while an ongoing repair does not', async () => {
  const choices = {...boundReview, [decision]:{...boundReview[decision],followup_action:'auto'}};
  const repair = '.github/state/rejected-review-repairs/123.json';
  for (const state of ['FAILED','RUNNING']) {
    const {fetcher,posts} = github(null,null,{...choices,[repair]:{state,rejected_run_id:123,
      request_id:'telegram-123-trend-1',source_context_sha256:'verified-context'}});
    assert.equal(await requestResearchTick(now,env,now,fetcher), state === 'FAILED');
    assert.equal(posts.length, Number(state === 'FAILED'));
  }
});

test('the existing clock reconciles only a live due hearing case, including outside research windows', async () => {
  const at = Date.parse('2026-11-29T19:25:00Z');
  const key = 'a'.repeat(64);
  const owner = {state:'ACTIVE', execution_backend:'contabo_private_runner', request_id:'voice-1',
    golden_path_run_id:51,execution_run_id:53,source_context_sha256:'b'.repeat(64)};
  const job = {decision_key:key,request_id:owner.request_id,controller_run_id:51,worker_run_id:53,
    source_context_sha256:owner.source_context_sha256};
  const path = '.github/state/tayvoriq-lifecycle-decision.json';
  const live = {state:'AWAITING_SPEECH_REVIEW',decision_owner:'tayvoriq-agent-orchestrator-v2',
    checked_at:'2026-11-29T19:21:12Z',next_check_at:'2026-11-29T19:25:00Z',request_id:owner.request_id,
    run_id:'51',decision_key:key,native_voice_adjudication_job:job,
    native_voice_adjudication:{decision_key:key,queue_verified:true,automatic_diagnostic_budget_exhausted:true}};
  for (const [caseState, expected] of [[live, true], [{...live, request_id:'different'}, false],
    [{...live, next_check_at:'2026-11-29T19:30:00Z'}, false], [{...live, state:'REVIEW_READY'}, false]]) {
    const {fetcher, posts} = github(null, null, {[pointer]:owner,[path]:caseState});
    assert.equal(await requestResearchTick(at, env, at, fetcher), expected);
    assert.deepEqual(posts,expected?[{event_type:'tayvoriq_voice_case_due',client_payload:{
      request_id:owner.request_id,controller_run_id:51,worker_run_id:53,decision_key:key,scheduled_epoch:at/1000,
    }}]:[]);
  }
});

test('a minute deadline wakes only the bound production monitor without creating a research slot', async () => {
  const at=Date.parse('2026-11-30T04:36:00Z');
  const path='.github/state/tayvoriq-lifecycle-decision.json';
  const owner={state:'ACTIVE',execution_backend:'contabo_private_runner',request_id:'approved',golden_path_run_id:61,source_context_sha256:'a'.repeat(64)};
  const health={decision_owner:'tayvoriq-agent-orchestrator-v2',request_id:'approved',run_id:'61',
    production_watchdog:{state:'WAITING'},checked_at:'2026-11-30T04:35:30Z',next_check_at:'2026-11-30T04:35:59Z'};
  const {fetcher,posts}=github(null,null,{[pointer]:owner,[path]:health});
  assert.equal(await requestResearchTick(at,env,at,fetcher),true);
  assert.deepEqual(posts.map(x=>x.event_type),['tayvoriq_production_health_due']);
  assert.equal(posts[0].client_payload.request_id,owner.request_id);
});

test('Shorts clock uses Berlin time in summer and winter without granting upload rights', async () => {
  const events = [];
  const send = async (url, opts) => {
    assert.equal(url, 'https://api.github.com/repos/example/automation/dispatches');
    events.push(JSON.parse(opts.body));
    return new Response(null, {status:204});
  };
  for (const stamp of ['2026-12-17T05:00:00Z', '2027-07-12T05:00:00Z', '2026-12-17T16:00:00Z',
      '2026-12-17T16:30:00Z', '2027-07-12T15:00:00Z', '2027-07-12T16:30:00Z']) {
    const time = Date.parse(stamp);
    assert.equal(await requestShortsTick(time, env, time, send), true);
    assert.deepEqual(events.at(-1), {event_type:'tayvoriq_daily_shorts_tick', client_payload:{scheduled_epoch:time/1000}});
    assert.equal(await requestShortsTick(time, env, time+360000, send), false);
    assert.equal(await requestShortsTick(time+60000, env, time+60000, send), false);
  }
  for (const stamp of ['2026-12-17T18:00:00Z', '2027-07-12T17:00:00Z', '2026-12-17T19:30:00Z']) {
    const time = Date.parse(stamp);
    assert.equal(await requestShortsTick(time, env, time, send), false);
  }
  assert.equal(events.length, 6);
});

test('one-off eclipse wake-ups follow Berlin time only on 21 December 2026', async () => {
  const sent = [];
  const send = async (url, opts) => {
    sent.push(JSON.parse(opts.body).event_type);
    return new Response(null, {status:204});
  };
  for (const [iso, expected] of [
    ['2026-12-21T11:59Z', false], ['2026-12-21T12:00Z', true],
    ['2026-12-21T12:01Z', false], ['2026-12-21T12:30Z', true],
    ['2026-12-21T13:00Z', true], ['2026-12-21T13:30Z', true],
    ['2026-12-21T14:00Z', false], ['2026-12-22T12:00Z', false],
    ['2027-12-21T12:00Z', false],
  ]) {
    const time = Date.parse(iso);
    assert.equal(await requestShortsTick(time, env, time, send), expected, iso);
  }
  assert.deepEqual(sent, Array(4).fill('tayvoriq_daily_shorts_tick'));
});
