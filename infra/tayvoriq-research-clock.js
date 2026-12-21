const ROOT = '.automation/tayvoriq-agent-v2';
const ZONE = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'Europe/Berlin', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
});

function clockParts(timestamp) {
  const parts = Object.fromEntries(ZONE.formatToParts(timestamp).map(({type,value}) => [type,value]));
  return { day: `${parts.year}-${parts.month}-${parts.day}`, minute: Number(parts.hour) * 60 + Number(parts.minute) };
}

function deliveryConfirmed(receipt, selection) {
  return receipt?.selection_id === selection && receipt.telegram_delivery_verified === true
    && Number.isSafeInteger(receipt.telegram_message_id) && receipt.telegram_message_id > 0;
}

async function replacementWakeup(read, timestamp, pointer) {
  const run = pointer?.golden_path_run_id;
  const slot = String(pointer?.selection_id || '').match(/(?:^|-)(morning|evening)(?:-|$)/)?.[1];
  if (pointer?.state !== 'COMPLETED' || !Number.isSafeInteger(run) || run <= 0 || !slot) return null;

  const decision = await read(`.automation/tayvoriq-artifact-decisions/${run}.json`);
  if (decision?.state !== 'REJECTED' || String(decision.review_id) !== String(run) ||
      decision.request_id !== pointer.request_id || !decision.source_context_sha256 ||
      decision.source_context_sha256 !== pointer.source_context_sha256 ||
      !String(decision.rejection_reason || '').trim() || !['new_trends', 'auto', 'repair'].includes(decision.followup_action)) return null;

  const selection = `review-${slot}-${run}`;
  const [delivery, status, plan] = await Promise.all([
    read(`${ROOT}/deliveries/${selection}.json`),
    read(`${ROOT}/review-trend-status/${selection}.json`),
    decision.followup_action === 'new_trends' ? null : read(`.github/state/rejected-review-followups/${run}.json`),
  ]);
  if (deliveryConfirmed(delivery, selection)) return null;
  if (status?.selection_id === selection && status.state === 'BLOCKED' &&
      Number.isSafeInteger(status.telegram_notices?.BLOCKED) && status.telegram_notices.BLOCKED > 0) return null;
  const planBound = plan?.selection_id === selection && plan.request_id === pointer.request_id &&
    plan.source_context_sha256 === pointer.source_context_sha256;
  if (decision.followup_action !== 'new_trends' && !(planBound && plan.new_trends_requested === true)) {
    const repair = await read(`.github/state/rejected-review-repairs/${run}.json`);
    const repairFailed = repair?.state === 'FAILED' && repair.rejected_run_id === run &&
      repair.request_id === pointer.request_id && repair.source_context_sha256 === pointer.source_context_sha256;
    const requested = Date.parse(decision.followup_requested_at || '');
    if (!repairFailed && (planBound || !Number.isFinite(requested) || timestamp - requested >= 15 * 60_000)) return null;
  }
  return {slot, mode:'review', selection_id:selection};
}

async function voiceCaseDue(read, pointer, scheduledTime) {
  if (pointer?.state !== 'ACTIVE' || pointer.execution_backend !== 'contabo_private_runner') return false;
  const state = await read('.github/state/tayvoriq-lifecycle-decision.json');
  const states = ['VOICE_ENGINEERING_AWAITING_RECEIPT', 'VOICE_ENGINEERING_HANDOFF_FAILED',
    'AWAITING_SPEECH_REVIEW', 'VOICE_ENGINEERING_FOLLOWUP_READY', 'AUDIT_REPAIR_RUNNING',
    'LOCAL_REPAIR_PENDING', 'EXTERNAL_BLOCKER', 'DETERMINISTIC_STOP'];
  if (!states.includes(state?.state) || state.decision_owner !== 'tayvoriq-agent-orchestrator-v2') return false;
  const job = state.native_voice_adjudication_job;
  const result = state.native_voice_adjudication;
  if (!job || typeof pointer.request_id !== 'string' || !Number.isSafeInteger(pointer.golden_path_run_id)
      || !Number.isSafeInteger(pointer.execution_run_id)) return false;
  const due = Date.parse(state.next_check_at);
  const bound = Number.isFinite(due) && due <= scheduledTime && Date.parse(state.checked_at) < scheduledTime
    && job.request_id === pointer.request_id && state.request_id === pointer.request_id
    && job.controller_run_id === pointer.golden_path_run_id && String(job.controller_run_id) === state.run_id
    && job.worker_run_id === pointer.execution_run_id && job.source_context_sha256 === pointer.source_context_sha256
    && /^[a-f0-9]{64}$/.test(job.decision_key) && state.decision_key === job.decision_key
    && result?.decision_key === job.decision_key && result.queue_verified === true
    && result.automatic_diagnostic_budget_exhausted === true;
  return bound && {request_id:job.request_id, controller_run_id:job.controller_run_id,
    worker_run_id:job.worker_run_id, decision_key:job.decision_key, scheduled_epoch:Math.floor(scheduledTime/1000)};
}

export async function requestResearchTick(scheduledTime, env, timestamp = Date.now(), fetcher = fetch) {
  if (!Number.isFinite(scheduledTime) || scheduledTime > timestamp || timestamp - scheduledTime >= 20 * 60_000) return false;
  const {day, minute} = clockParts(timestamp);
  const api = `https://api.github.com/repos/${env.GITHUB_REPOSITORY}`;
  const headers = {
    Authorization: `Bearer ${env.GITHUB_TOKEN}`, Accept: 'application/vnd.github+json',
    'User-Agent': 'tayvoriq-research-clock', 'X-GitHub-Api-Version': '2022-11-28',
  };
  async function read(path) {
    const response = await fetcher(`${api}/contents/${path}?ref=main`, {headers, cache:'no-store'});
    if (response.status === 404) return null;
    if (!response.ok) throw Error(`TAYVORIQ research state unreadable (${response.status})`);
    const file = await response.json();
    if (file.encoding !== 'base64') throw Error('TAYVORIQ research state unreadable');
    return JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(file.content), char => char.charCodeAt(0))));
  }

  const healthOnly = Math.floor(scheduledTime / 60000) % 5 !== 0;
  const retry = healthOnly ? null : await read(`${ROOT}/research-retry.json`);
  const epoch = timestamp / 1000;
  const sameDay = retry?.berlin_date === day;
  const retryDue = sameDay && retry.state === 'WAITING' && ['morning','evening'].includes(retry.slot)
    && Number.isFinite(retry.retry_at_epoch) && retry.retry_at_epoch <= epoch && epoch < retry.valid_until_epoch;
  const catchup = minute >= 335 && minute < 365 ? 'morning'
    : minute >= 1145 && minute < 1175 ? 'evening' : '';
  const slot = retryDue ? retry.slot : catchup;
  let target = null;
  if (!healthOnly && slot && (retryDue || !sameDay || retry.slot !== slot)) {
    const selection = `${day.replaceAll('-', '')}-${slot}-agentv2`;
    const receipt = await read(`${ROOT}/deliveries/${selection}.json`);
    if (!deliveryConfirmed(receipt, selection)) target = {slot, mode:retryDue?'retry':'catchup'};
  }
  if (!target) {
    const pointer = await read('.github/state/tayvoriq-active-production-request.json');
    target = healthOnly ? null : await replacementWakeup(read, timestamp, pointer);
    if (!target && pointer?.state === 'ACTIVE' && pointer.execution_backend === 'contabo_private_runner') {
      const state=await read('.github/state/tayvoriq-lifecycle-decision.json');
      if ((state?.production_watchdog || state?.review_delivery_only) && state.decision_owner==='tayvoriq-agent-orchestrator-v2'
          && state.request_id===pointer.request_id && String(pointer.golden_path_run_id)===state.run_id
          && /^[a-f0-9]{64}$/.test(pointer.source_context_sha256) && Date.parse(state.next_check_at)<=scheduledTime
          && Date.parse(state.checked_at)<scheduledTime) {
        const client_payload={request_id:pointer.request_id,controller_run_id:pointer.golden_path_run_id,
          source_context_sha256:pointer.source_context_sha256,scheduled_epoch:Math.floor(scheduledTime/1000)};
        const response=await fetcher(api+'/dispatches',{method:'POST',headers:{...headers,'Content-Type':'application/json'},
          body:JSON.stringify({event_type:'tayvoriq_production_health_due',client_payload})});
        if(response.status!==204)throw Error('Production health wakeup failed '+response.status);
        return true;
      }
    }
    const due = !target && await voiceCaseDue(read, pointer, scheduledTime);
    if (due) {
      const response = await fetcher(api + '/dispatches', {
        method: 'POST', headers: {...headers, 'Content-Type':'application/json'},
        body: JSON.stringify({event_type:'tayvoriq_voice_case_due', client_payload:due}),
      });
      if (response.status !== 204) throw Error(`TAYVORIQ voice case reconciliation failed (${response.status})`);
      return true;
    }
  }
  if (!target) return false;
  const response = await fetcher(`${api}/dispatches`, {
    method:'POST', headers:{...headers,'Content-Type':'application/json'},
    body:JSON.stringify({event_type:'tayvoriq_research_tick',client_payload:{
      berlin_date:day, ...target, scheduled_epoch:Math.floor(scheduledTime / 1000),
    }}),
  });
  if (!response.ok) throw Error(`TAYVORIQ research tick dispatch failed (${response.status})`);
  return true;
}

// A wake-up only. The publisher independently checks current Berlin time,
// dated stock, owner policy, veto, verified bytes and the one-shot ledger.
export async function requestShortsTick(scheduledTime, env, timestamp = Date.now(), fetcher = fetch) {
  if (!Number.isFinite(scheduledTime) || scheduledTime > timestamp || timestamp - scheduledTime >= 5 * 60_000) return false;
  const {day, minute} = clockParts(scheduledTime);
  const hour = Math.floor(minute / 60);
  // Berlin publication slots, plus their half-hour retries within the two-hour window.
  const wake = hour === 6 && minute % 60 === 0;
  // Keep the 17:00 inventory check. Only the publisher can authorize the moved master.
  const eclipse = day === '2026-12-21' && (hour === 13 || hour === 14);
  if (!wake && !((eclipse || [7, 8, 17, 18].includes(hour)) && minute % 30 === 0)) return false;
  const response = await fetcher('https://api.github.com/repos/' + env.GITHUB_REPOSITORY + '/dispatches', {
    method: 'POST', signal: AbortSignal.timeout(8000),
    headers: {Authorization: 'Bearer ' + env.GITHUB_TOKEN, Accept: 'application/vnd.github+json',
      'User-Agent': 'tayvoriq-shorts-clock', 'Content-Type': 'application/json'},
    body: JSON.stringify({event_type:'tayvoriq_daily_shorts_tick',
      client_payload: {scheduled_epoch: Math.floor(scheduledTime / 1000)}}),
  });
  if (response.status !== 204) throw Error('Shorts schedule wake-up failed (' + response.status + ')');
  return true;
}
