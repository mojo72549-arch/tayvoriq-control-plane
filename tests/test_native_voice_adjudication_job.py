"""Bound final diagnosis without modifying old results or reopening production."""
import copy
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from test_tayvoriq_native_voice_corroboration_job import fixture as corroboration_fixture, corroborated, NOW, decide, build_event
import tayvoriq_native_voice_diagnostic_job as local
import tayvoriq_native_voice_corroboration_job as groq
import tayvoriq_native_voice_adjudication_job as jobs
import tayvoriq_native_voice_completion_observer as observer


def fixture():
    args, repair, small_job, small_result, parent, package, docs, writes, read, create = corroboration_fixture()
    uncertain = corroborated(parent, package, text=package["editorial_spoken_text"].replace("Ausstattung", "Hausstattung"))
    uncertain.update(started_at="2026-11-29T06:06:00+00:00", completed_at="2026-11-29T06:06:20+00:00")
    create(groq.queue_path(parent), parent)
    docs[groq.result_path(parent)] = {"document": uncertain, "sha": "d" * 40}
    job = jobs.build_job(parent, uncertain, small_result, request=args[1])
    return args, repair, small_job, small_result, parent, uncertain, job, package, docs, writes, read, create


def completed(job, package, *, text=None, status="COMPLETED"):
    transcript = package["editorial_spoken_text"] if text is None else text
    response = {"modelVersion": jobs.contract.MODEL, "synthetic_test_fixture_only": True,
        "candidates": [{"index": 0, "finishReason": "STOP", "content": {"role": "model", "parts": [{"text": transcript}]}}]}
    return {**{key: job[key] for key in jobs.IDENTITY}, "schema": jobs.RESULT_SCHEMA, "status": status,
        "executor_run_id": 980004, "executor_run_attempt": 1, "checked_at": "2026-11-29T07:01:00+00:00",
        "started_at": "2026-11-29T07:00:00+00:00", "completed_at": "2026-11-29T07:01:00+00:00",
        "diagnostic_only": True, "voice_generation_calls": 0, "quality_approved": False,
        "audio_mutated": False, "quality_gates_weakened": False, "actual_provider_calls": 1, "maximum_provider_calls": 1,
        "raw_audio": {"duration_seconds": 43.48, "frames": 1043520, "sample_rate": 24000, "channels": 1},
        "evaluator": {"module": jobs.contract.EVALUATOR_MODULE, "implementation_sha": job["implementation_sha"],
            "module_sha256": jobs.contract.EVALUATOR_SHA256},
        "adjudication_contract": {"module": Path(jobs.contract.__file__).name, "module_sha256": jobs.contract.contract_sha256()},
        "transcript_evidence": jobs.contract.build_transcript_evidence(job, response, submitted_audio_sha256=job["raw_audio_sha256"]),
        "utterance_completeness": jobs.contract.completeness_proof(job, package, transcript)}


def lifecycle(args, repair, small_job, parent, job, read, observation=None):
    return decide(*args[:3], contabo=repair, native_diagnostic=local.observe(small_job, read, now=NOW),
        native_corroboration_job=parent, native_corroboration=groq.observe(parent, read, request=args[1], now=NOW),
        native_adjudication_job=job, native_adjudication=observation)


def test_two_uncertain_results_create_exactly_one_distinct_queue_and_preserve_all_history():
    args, repair, small, small_result, parent, parent_result, job, package, docs, writes, read, create = fixture()
    before = copy.deepcopy((args, repair, small_result, parent_result))
    assert job["decision_key"] not in {small["decision_key"], parent["decision_key"]}
    assert job["requested_model"] == "gemini-3.8-flash" and job["maximum_provider_calls"] == 1
    state = lifecycle(args, repair, small, parent, job, read)
    assert state["state"] == "DIAGNOSTIC_REQUIRED" and state["action"] == jobs.ACTION
    initial = len(writes)
    def lost_ack(path, value):
        create(path, value)
        raise OSError("lost response after immutable commit")
    first = jobs.enqueue(job, read, lost_ack, request=args[1], now=NOW)
    again = jobs.enqueue(job, read, create, request=args[1], now=NOW)
    assert first == again and first["queue_verified"] and len(writes) == initial + 1
    state = lifecycle(args, repair, small, parent, job, read, first)
    assert state["action"] == "NONE" and state["state"] == "DIAGNOSTIC_QUEUED"
    assert state["decision_key"] == job["decision_key"]
    assert (args, repair, small_result, parent_result) == before


@pytest.mark.parametrize("fault", ["groq_complete", "groq_running", "small_running", "foreign_result", "forged_complete", "model", "missing_local_evidence"])
def test_final_job_requires_both_bound_completed_uncertainties(fault):
    args, _, _, small_result, parent, parent_result, _, package, *_ = fixture()
    if fault == "groq_complete": parent_result = corroborated(parent, package)
    elif fault == "groq_running": parent_result["status"] = "RUNNING"
    elif fault == "small_running": small_result["status"] = "RUNNING"
    elif fault == "foreign_result": parent_result["worker_run_id"] += 1
    elif fault == "forged_complete": parent_result["utterance_completeness"]["status"] = "COMPLETE"
    elif fault == "model": parent_result["transcript_evidence"]["model"] = "another"
    else: small_result["utterance_completeness"].pop("evidence")
    if fault in {"groq_complete", "groq_running", "small_running"}:
        assert jobs.build_job(parent, parent_result, small_result, request=args[1]) is None
    else:
        with pytest.raises(ValueError): jobs.build_job(parent, parent_result, small_result, request=args[1])


@pytest.mark.parametrize("fault", ["queue", "parent_small", "parent_groq", "job", "unconfirmed", "queue_collision"])
def test_adjudication_enqueue_rechecks_every_durable_parent_and_cannot_overwrite(fault):
    args, _, small, _, parent, _, job, _, docs, writes, read, create = fixture()
    initial = len(writes)
    if fault == "queue": docs.pop(groq.queue_path(parent))
    elif fault == "parent_small": docs[local.result_path(small)]["document"]["checked_at"] = "changed"
    elif fault == "parent_groq": docs[groq.result_path(parent)]["document"]["checked_at"] = "changed"
    elif fault == "job": job["maximum_provider_calls"] = 2
    elif fault == "queue_collision": docs[jobs.queue_path(job)] = {"document": {**job, "maximum_provider_calls": 2}, "sha": "f" * 40}
    else: create = Mock()
    with pytest.raises(ValueError): jobs.enqueue(job, read, create, request=args[1], now=NOW)
    assert len(writes) == initial


@pytest.mark.parametrize("stale", [False, True])
def test_actual_queue_cli_rechecks_current_owner_and_persists_only_confirmed_acceptance(tmp_path, monkeypatch, stale):
    args, repair, small, _, parent, _, job, _, docs, writes, read, create = fixture()
    state = lifecycle(args, repair, small, parent, job, read)
    state_path = tmp_path / "decision.json"
    state_path.write_text(json.dumps(state))
    request_path = tmp_path / "requests" / (job["request_id"] + ".json")
    request_path.parent.mkdir()
    request_path.write_text(json.dumps(args[1]))
    pointer_path = tmp_path / ".github/state/tayvoriq-active-production-request.json"
    pointer_path.parent.mkdir(parents=True)
    if stale: args[0]["golden_path_run_id"] += 1
    pointer_path.write_text(json.dumps(args[0]))
    monkeypatch.chdir(tmp_path)
    actual_path = Path
    monkeypatch.setattr(jobs, "Path", lambda name: state_path if str(name) == "/tmp/tayvoriq-lifecycle-decision.json" else actual_path(name))
    def client(token):
        assert token == "test-private-write"
        return read, create
    monkeypatch.setattr(local, "client", client)
    monkeypatch.setenv("GH_TOKEN", "test-private-write")
    initial = len(writes)
    if stale:
        with pytest.raises(ValueError, match="DISPATCH_PLAN_CHANGED"): jobs.main()
        assert len(writes) == initial and json.loads(state_path.read_text()) == state
    else:
        jobs.main()
        saved = json.loads(state_path.read_text())
        assert saved["action"] == "NONE" and saved["state"] == "DIAGNOSTIC_QUEUED"
        assert saved["native_voice_adjudication"]["queue_verified"] is True
        assert len(writes) == initial + 1 and "raw_provider_response" not in state_path.read_text()


@pytest.mark.parametrize("text_case,expected", [("exact", "COMPLETE"), ("orthography", "COMPLETE"),
    ("lexical", "UNVERIFIED"), ("negation", "UNVERIFIED"), ("tail", "UNVERIFIED")])
def test_unchanged_raw_response_only_allows_explicit_orthography_view(text_case, expected):
    args, repair, small, small_result, parent, parent_result, job, package, docs, writes, read, create = fixture()
    text = package["editorial_spoken_text"]
    if text_case == "orthography": text = text.replace("Nettokaltmieten", "Netto-Kaltmieten").replace("Nettokaltmiete", "Netto-Kaltmiete")
    elif text_case == "lexical": text = text.replace("Ausstattung", "Hausstattung")
    elif text_case == "negation": text = text.replace("Betroffen sind", "Nicht betroffen sind")
    elif text_case == "tail": text = text[:text.rfind(".", 0, -1) + 1]
    value = completed(job, package, text=text)
    before = copy.deepcopy(value)
    jobs.enqueue(job, read, create, request=args[1], now=NOW)
    docs[jobs.result_path(job)] = {"document": value, "sha": "e" * 40}
    observed = jobs.observe(job, read, request=args[1], now=NOW)
    assert observed["status"] == "COMPLETED" and observed["voice_completeness_state"] == expected
    if text_case == "orthography":
        assert observed["normalization_count"] >= 1 and observed["canonical_evaluation_passed"]
    state = lifecycle(args, repair, small, parent, job, read, observed)
    event = build_event(state)
    assert event["happened_at"] == value["completed_at"] and event["diagnostic_operation"] == "independent_full_recording_adjudication"
    assert state["action"] == "NONE" and state["state"] == "DIAGNOSTIC_COMPLETE" and state["next_check_at"] is None
    assert "raw_provider_response" not in json.dumps(state)
    if expected == "UNVERIFIED":
        assert observed["automatic_diagnostic_budget_exhausted"] and event["automatic_diagnostic_budget_exhausted"]
        assert "Weitere automatische Sprachanalysen sind nicht freigegeben" in event["next"]
    old_writes = len(writes)
    assert jobs.enqueue(job, read, create, request=args[1], now=NOW)["status"] == "COMPLETED"
    assert len(writes) == old_writes and value == before


@pytest.mark.parametrize("fault", ["worker", "parent_digest", "resolved_model", "response", "normalization", "quality", "calls"])
def test_forged_final_result_never_becomes_complete(fault):
    args, _, _, _, _, _, job, package, docs, _, read, create = fixture()
    jobs.enqueue(job, read, create, request=args[1], now=NOW)
    value = completed(job, package)
    if fault == "worker": value["worker_run_id"] += 1
    elif fault == "parent_digest": value["parent_corroboration_result_sha256"] = "0" * 64
    elif fault == "resolved_model": value["transcript_evidence"]["raw_provider_response"]["modelVersion"] = "another-model"
    elif fault == "response": value["transcript_evidence"]["raw_provider_response"]["candidates"][0]["content"]["parts"][0]["text"] += " invented"
    elif fault == "normalization": value["utterance_completeness"]["normalization"]["transformations"] = []
    elif fault == "quality": value["quality_approved"] = True
    else: value["actual_provider_calls"] = 2
    if fault == "normalization": value["utterance_completeness"]["normalization"]["canonical_transcript_sha256"] = "0" * 64
    docs[jobs.result_path(job)] = {"document": value, "sha": "e" * 40}
    observed = jobs.observe(job, read, request=args[1], now=NOW)
    assert observed["status"] == "BLOCKED" and observed["queue_verified"] and observed["next_check_at"] is None
    assert observed["automatic_diagnostic_budget_exhausted"]


@pytest.mark.parametrize("complete", [True, False])
def test_completion_observer_prioritizes_adjudication_and_wakes_once_after_verified_terminal(complete):
    args, repair, small, _, parent, _, job, package, docs, _, read, create = fixture()
    observation = jobs.enqueue(job, read, create, request=args[1], now=NOW)
    state = lifecycle(args, repair, small, parent, job, read, observation)
    text = package["editorial_spoken_text"]
    if not complete: text = text.replace("Ausstattung", "Hausstattung")
    value = completed(job, package, text=text)
    docs[jobs.result_path(job)] = {"document": value, "sha": "e" * 40}
    public = {observer.LIFECYCLE: state, observer.POINTER: args[0], "requests/" + job["request_id"] + ".json": args[1]}
    def read_public(path):
        return {"document": copy.deepcopy(public[path]), "sha": "d" * 40} if path in public else None
    dispatches, receipts = [], []
    def receipt(path, document):
        assert len(dispatches) == 1
        public[path] = document
        receipts.append(path)
    target = observer.accepted_target(read_public)
    assert target["kind"] == "adjudication"
    outcome = observer.observe(read_public, read, receipt, dispatches.append, observer_run_id=99099,
        deadline=1, clock=lambda: 0, pause=Mock(side_effect=AssertionError("Terminal result must not poll")))
    assert outcome == "DISPATCHED" and dispatches == [observer.DISPATCH] and len(receipts) == 1
    assert observer.observe(read_public, read, receipt, dispatches.append, observer_run_id=99100,
        deadline=1, clock=lambda: 0) == "ALREADY_DISPATCHED"
    assert len(dispatches) == 1


def test_completion_observer_rejects_foreign_parent_before_any_public_wakeup():
    args, repair, small, _, parent, _, job, package, docs, _, read, create = fixture()
    observation = jobs.enqueue(job, read, create, request=args[1], now=NOW)
    state = lifecycle(args, repair, small, parent, job, read, observation)
    docs[jobs.result_path(job)] = {"document": completed(job, package), "sha": "e" * 40}
    docs[groq.result_path(parent)]["document"]["checked_at"] = "foreign"
    public = {observer.LIFECYCLE: state, observer.POINTER: args[0], "requests/" + job["request_id"] + ".json": args[1]}
    def read_public(path): return {"document": public[path], "sha": "d" * 40} if path in public else None
    forbidden = Mock(side_effect=AssertionError("Unverified result must not dispatch"))
    with pytest.raises(ValueError):
        observer.observe(read_public, read, forbidden, forbidden, observer_run_id=99099, deadline=1, clock=lambda: 0)
    forbidden.assert_not_called()
