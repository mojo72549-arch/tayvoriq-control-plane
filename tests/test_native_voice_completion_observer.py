import copy
import json
from pathlib import Path
import sys
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import tayvoriq_native_voice_completion_observer as observer


def test_cta_repair_wakes_orchestrator_only_for_bound_verified_result():
    from test_tayvoriq_tiktok_cta_repair import repair

    cta = observer.cta
    job = cta.build_job(repair())
    key = job["decision_key"]
    pointer = dict(state="ACTIVE", request_id=job["request_id"], source_context_sha256=job["source_context_sha256"],
                   golden_path_run_id=job["controller_run_id"], execution_run_id=job["worker_run_id"])
    state = dict(state="REPAIR_RUNNING", action="NONE", request_id=job["request_id"], decision_key=key,
                 tiktok_cta_repair_job=job, tiktok_cta_repair=dict(status="RUNNING", executor_run_id=22))
    public = {observer.LIFECYCLE: {"document": state}, observer.POINTER: {"document": pointer}}
    result = dict(schema=cta.RESULT, job=job, status="SUCCEEDED", executor_run_id=22, independently_verified=True,
                  result_artifact_id=44, audio_sha256="1" * 64, text_sha256="2" * 64)
    private = {cta.QUEUE + key + ".json": {"document": job}, cta.RECEIPTS + key + ".json": {"document": result}}
    dispatches = []

    def save(path, document):
        public[path] = {"document": document}

    def run():
        return observer.observe_cta(public.get, private.get, save, dispatches.append, observer.cta_target(public.get),
                                    observer_run_id=23, deadline=time.monotonic() + 5)

    assert run() == "DISPATCHED"
    assert run() == "ALREADY_DISPATCHED"
    assert dispatches == [observer.DISPATCH]
    result_path = cta.RECEIPTS + key + ".json"
    claim_path = cta.RECEIPTS + key + "-claim.json"
    private[claim_path] = {"document": {**result, "status": "RUNNING"}}
    private.pop(result_path)
    public.pop(observer.RECEIPTS + key + "-cta-result.json")
    state.update(state="REPAIR_QUEUED", tiktok_cta_repair={"status": "QUEUED"})
    dispatches.clear()

    def dispatch(payload):
        dispatches.append(payload)
        state.update(state="REPAIR_RUNNING", tiktok_cta_repair={"status": "RUNNING", "executor_run_id": 22})
        private[result_path] = {"document": result}

    assert observer.follow_cta(public.get, private.get, save, dispatch, observer.cta_target(public.get),
                               observer_run_id=23, deadline=time.monotonic() + 5) == "DISPATCHED"
    assert dispatches == [observer.DISPATCH, observer.DISPATCH]
    pointer["execution_run_id"] += 1
    assert observer.cta_target(public.get) is None


@pytest.mark.parametrize("status,phase,result_status", [("QUEUED", "claim", "RUNNING"), ("RUNNING", "result", "CANDIDATE_REJECTED")])
def test_candidate_observer_reconciles_only_the_bound_claim_or_result(status, phase, result_status):
    key = "a" * 64
    pointer = dict(state="ACTIVE", request_id="approved-topic", source_context_sha256="b" * 64,
                   golden_path_run_id=71, execution_run_id=72)
    identity = {k: pointer[k] for k in ("request_id", "source_context_sha256")}
    candidate = dict(status=status, deadline_at="2099-01-01T00:00:00+00:00")
    if status == "RUNNING":
        candidate["run_id"] = 80
    state = dict(state="LOCAL_REPAIR_PENDING" if phase == "claim" else "VOICE_REPAIR_RUNNING", action="NONE", run_id="71",
                 request_id=pointer["request_id"], owned_recovery=dict(candidate_decision_key=key, candidate=candidate))
    public = {observer.LIFECYCLE: {"document": state}, observer.POINTER: {"document": pointer}}
    from tayvoriq_voice_candidate import path
    plan = dict(identity, decision_key=key, controller_run_id=71, worker_run_id=72)
    private = {path(plan, "queue"): {"document": plan}, path(plan, phase): {"document": dict(identity, decision_key=key,
               run_id=80, status=result_status, quality_approved=False)}}
    target = observer.candidate_target(public.get)
    dispatches = []

    def save_receipt(name, value):
        public[name] = {"document": value}

    def run():
        return observer.observe_candidate(public.get, private.get, save_receipt, dispatches.append, target,
                                          observer_run_id=81, deadline=time.monotonic() + 5)

    assert run() == "DISPATCHED"
    assert run() == "ALREADY_DISPATCHED"
    assert dispatches == [observer.DISPATCH]
    assert public[observer.RECEIPTS + key + "-" + phase + ".json"]["document"]["kind"] == phase


def test_one_observer_reconciles_both_claim_and_completed_job_without_another_schedule():
    from tayvoriq_voice_candidate import path

    key = "f" * 64
    facts = dict(request_id="approved", source_context_sha256="b"*64, controller_run_id=71, worker_run_id=72)
    plan = dict(facts, decision_key=key)
    pointer = dict(facts, state="ACTIVE", golden_path_run_id=71, execution_run_id=72)
    deadline = "2099-01-01T00:00:00+00:00"
    state = dict(state="LOCAL_REPAIR_PENDING", action="NONE", run_id="71", request_id="approved",
                 owned_recovery=dict(candidate_decision_key=key, candidate=dict(status="QUEUED", deadline_at=deadline)))
    public = {observer.LIFECYCLE:{"document":state}, observer.POINTER:{"document":pointer}}
    row = dict(plan, run_id=80, quality_approved=False)
    private = {path(plan, "queue"):{"document":plan}, path(plan, "claim"):{"document":dict(row,status="RUNNING")},
               path(plan,"result"):{"document":dict(row,status="CANDIDATE_REJECTED")}}
    sent=[]

    def save(key, receipt):
        public[key]={"document":receipt}

    def dispatch(payload):
        sent.append(payload)
        if len(sent)==1:
            state["state"]="VOICE_REPAIR_RUNNING"
            state["owned_recovery"]["candidate"]=dict(status="RUNNING",run_id=80,deadline_at=deadline)

    target=observer.candidate_target(public.get)
    assert observer.follow_candidate(public.get,private.get,save,dispatch,target,observer_run_id=81,
                                      deadline=time.monotonic()+5)=="DISPATCHED"
    assert sent==[observer.DISPATCH,observer.DISPATCH]
    assert public[observer.RECEIPTS+key+"-result.json"]["document"]["kind"]=="result"


def job(kind):
    identity = dict(request_id='request-123', source_context_sha256='a' * 64, controller_run_id=71,
        worker_run_id=72, worker_run_attempt=1, artifact_id=73, artifact_digest='sha256:' + 'b' * 64,
        raw_audio_sha256='c' * 64, input_sha256='d' * 64, implementation_sha='e' * 40,
        operation_version=observer.diagnostic.OPERATION_VERSION)
    parent_key = observer.diagnostic.digest(identity)
    if kind == 'corroboration':
        identity.update(operation_version=observer.corroboration.OPERATION_VERSION,
            parent_diagnostic_key=parent_key, parent_diagnostic_result_sha256='f' * 64)
    value = {**identity, 'decision_key': observer.diagnostic.digest(identity), 'schema': observer.MODULES[kind].SCHEMA,
        'state': 'PENDING', 'diagnostic_only': True, 'voice_generation_calls': 0, 'quality_approved': False,
        'audio_mutated': False, 'quality_gates_weakened': False}
    value.update(maximum_provider_calls=1) if kind == 'corroboration' else value.update(maximum_diagnostic_attempts=2)
    observer.MODULES[kind].validate_job(value)
    return value


def result(value, kind, status='BLOCKED'):
    document = {**{k: value[k] for k in observer.MODULES[kind].IDENTITY},
        'schema': observer.MODULES[kind].RESULT_SCHEMA, 'status': status, 'executor_run_id': 777,
        'executor_run_attempt': 1, 'diagnostic_only': True, 'voice_generation_calls': 0,
        'quality_approved': False, 'audio_mutated': False, 'quality_gates_weakened': False}
    if kind == 'corroboration':
        document.update(actual_provider_calls=1, maximum_provider_calls=1)
    return document


class Environment:
    def __init__(self, kind='diagnostic'):
        self.kind = kind; self.job = job(kind); self.module = observer.MODULES[kind]
        self.now = 0; self.pauses = []; self.dispatches = []; self.writes = []; self.private_reads = []
        self.queue_sha = '1' * 40; self.results = [result(self.job, kind)]
        field = 'native_voice_' + kind
        self.lifecycle = dict(action='NONE', state='DIAGNOSTIC_QUEUED', request_id=self.job['request_id'],
            run_id=str(self.job['controller_run_id']), decision_key=self.job['decision_key'],
            **{field + '_job': self.job, field: dict(status='QUEUED', queue_verified=True,
                decision_key=self.job['decision_key'], queue_path=self.module.queue_path(self.job), queue_blob_sha=self.queue_sha)})
        self.pointer = dict(schema='tayvoriq-active-production-request-v1', state='ACTIVE',
            request_id=self.job['request_id'], golden_path_run_id=self.job['controller_run_id'],
            source_context_sha256=self.job['source_context_sha256'])
        self.public = {observer.LIFECYCLE: self.lifecycle, observer.POINTER: self.pointer}
        self.after_result_read = lambda: None

    def read_public(self, path):
        value = self.public.get(path)
        return None if value is None else {'document': copy.deepcopy(value), 'sha': '2' * 40}

    def read_private(self, path):
        self.private_reads.append(path)
        if path == self.module.queue_path(self.job):
            return dict(document=copy.deepcopy(self.job), sha=self.queue_sha)
        assert path == self.module.result_path(self.job), 'Only the accepted exact private key may be polled'
        value = self.results[0] if len(self.results) == 1 else self.results.pop(0)
        self.after_result_read()
        return None if value is None else dict(document=copy.deepcopy(value), sha='3' * 40)

    def save_receipt(self, path, receipt):
        assert len(self.dispatches) == 1, 'No receipt may precede an accepted HTTP dispatch'
        self.writes.append((path, copy.deepcopy(receipt))); self.public[path] = copy.deepcopy(receipt)

    def dispatch(self, body):
        assert body == {'ref': 'main', 'inputs': {'reconcile_only': 'true'}}
        self.dispatches.append(copy.deepcopy(body))

    def pause(self, seconds):
        self.pauses.append(seconds); self.now += seconds

    def run(self, budget=480):
        return observer.observe(self.read_public, self.read_private, self.save_receipt, self.dispatch,
            observer_run_id=900, deadline=self.now + budget, clock=lambda: self.now, pause=self.pause)


@pytest.mark.parametrize('kind', ['diagnostic', 'corroboration'])
def test_only_verified_terminal_result_dispatches_once_then_records_acceptance(kind):
    env = Environment(kind)
    env.results = [None, result(env.job, kind, 'RUNNING'), result(env.job, kind)]
    assert env.run() == 'DISPATCHED'
    assert env.pauses == [10, 10] and len(env.dispatches) == 1 and len(env.writes) == 1
    receipt = env.writes[0][1]
    assert receipt['status'] == 'DISPATCHED' and receipt['observer_run_id'] == 900
    assert 'executor_run_id' not in receipt and 'worker_run_id' not in receipt
    assert env.run() == 'ALREADY_DISPATCHED' and len(env.dispatches) == 1
    assert set(env.private_reads) == {env.module.queue_path(env.job), env.module.result_path(env.job)}


def test_corroboration_takes_priority_even_when_old_diagnosis_is_present():
    env = Environment('corroboration'); old = job('diagnostic')
    env.lifecycle.update(native_voice_diagnostic_job=old,
        native_voice_diagnostic=dict(status='COMPLETED', queue_verified=True, decision_key=old['decision_key']))
    assert env.run() == 'DISPATCHED'
    assert all('native-voice-corroborations' in path for path in env.private_reads)


@pytest.mark.parametrize('change', ['terminal_lifecycle', 'different_key', 'active_owner', 'source_context'])
def test_latest_lifecycle_and_active_pointer_stop_a_stale_completion(change):
    env = Environment()
    def changed():
        if change == 'terminal_lifecycle': env.lifecycle['state'] = 'DIAGNOSTIC_COMPLETE'
        elif change == 'different_key':
            env.lifecycle['native_voice_diagnostic_job'] = job('corroboration')
            env.lifecycle['state'] = 'DIAGNOSTIC_REQUIRED'
        elif change == 'active_owner': env.pointer['golden_path_run_id'] = 999
        else: env.pointer['source_context_sha256'] = 'f' * 64
    env.after_result_read = changed
    assert env.run() == 'SUPERSEDED'
    assert not env.dispatches and not env.writes


@pytest.mark.parametrize('change', ['not_accepted', 'terminal', 'pending_action'])
def test_no_accepted_queue_means_no_private_poll_or_dispatch(change):
    env = Environment()
    if change == 'not_accepted': env.lifecycle['native_voice_diagnostic']['queue_verified'] = False
    elif change == 'terminal': env.lifecycle['state'] = 'DIAGNOSTIC_BLOCKED'
    else: env.lifecycle['action'] = 'CONTABO_VOICE_DIAGNOSTIC'
    assert env.run() == 'NO_ACCEPTED_JOB'
    assert not env.private_reads and not env.dispatches


def test_private_queue_blob_and_job_binding_are_rechecked():
    env = Environment(); env.queue_sha = '9' * 40
    with pytest.raises(ValueError, match='COMPLETION_QUEUE_CHANGED'): env.run()
    assert not env.dispatches


@pytest.mark.parametrize('kind', ['diagnostic', 'corroboration'])
def test_foreign_result_or_quality_scope_cannot_wake_orchestrator(kind):
    for field, value in [('worker_run_id', 999), ('quality_approved', True)]:
        env = Environment(kind); env.results[0][field] = value
        with pytest.raises(ValueError): env.run()
        assert not env.dispatches and not env.writes


def test_polling_obeys_deadline_and_never_sleeps_past_remaining_budget():
    env = Environment(); env.results = [None]
    assert env.run(budget=25) == 'TIMED_OUT'
    assert env.now == 25 and env.pauses == [10, 10, 5]
    assert not env.dispatches and not env.writes


def test_lost_dispatch_ack_has_no_reservation_and_later_reconciliation_can_retry():
    env = Environment(); accepted = env.dispatch
    def lost_ack(body):
        accepted(body); raise TimeoutError('ACK lost')
    env.dispatch = lost_ack
    with pytest.raises(TimeoutError): env.run()
    assert len(env.dispatches) == 1 and not env.writes
    env.dispatch = accepted
    # A separate observer may repeat only the idempotent reconciliation.
    env.save_receipt = lambda path, value: env.public.update({path: value})
    assert env.run() == 'DISPATCHED' and len(env.dispatches) == 2


def test_receipt_failure_after_http_acceptance_never_repeats_dispatch_in_same_observer():
    env = Environment()
    def failure(*args): raise OSError('receipt write failed')
    env.save_receipt = failure
    assert env.run() == 'DISPATCHED_RECEIPT_UNCONFIRMED'
    assert len(env.dispatches) == 1


def test_completed_corroboration_passes_canonical_request_to_existing_validator(monkeypatch):
    env = Environment('corroboration'); env.results[0]['status'] = 'COMPLETED'
    canonical = {'request_id': env.job['request_id'], 'source_context_sha256': env.job['source_context_sha256']}
    env.public['requests/' + env.job['request_id'] + '.json'] = canonical
    calls = []
    def validate(bound, value, *, request):
        assert bound == env.job and request == canonical
        calls.append(1)
        return dict(status='COMPLETED', result_content_sha256=observer.diagnostic.digest(value))
    monkeypatch.setattr(observer.corroboration, 'summarize_result', validate)
    assert env.run() == 'DISPATCHED' and calls == [1]


def test_http_client_forbids_private_writes_and_any_public_production_signal(monkeypatch):
    calls = []
    class Response:
        status = 204
        def __enter__(self): return self
        def __exit__(self, *args): pass
    def open_request(request, timeout):
        calls.append(request)
        assert request.full_url == 'https://api.github.com/repos/' + observer.CONTROL + '/actions/workflows/tayvoriq-agent-orchestrator-v2.yml/dispatches'
        assert request.get_header('Authorization') == 'Bearer public-test-token'
        assert json.loads(request.data) == observer.DISPATCH
        assert 0 < timeout <= 15
        return Response()
    monkeypatch.setattr(observer, 'urlopen', open_request)
    public = observer.GitHub(observer.CONTROL, 'public-test-token', time.monotonic() + 480)
    private = observer.GitHub(observer.STUDIO, 'private-test-token', time.monotonic() + 480)
    with pytest.raises(ValueError): private.call('contents/anything', method='PUT', body={})
    with pytest.raises(ValueError): public.dispatch({'ref': 'main', 'inputs': {'signal_run_id': '777', 'reconcile_only': 'true'}})
    assert not calls
    public.dispatch(observer.DISPATCH)
    assert len(calls) == 1
