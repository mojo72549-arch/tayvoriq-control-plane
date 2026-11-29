"""An unavailable read-only check gets durable work, never a new native take."""
import copy
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import sys
from urllib.error import HTTPError
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import tayvoriq_native_voice_diagnostic_job as jobs
import tayvoriq_contabo_terminal_failure as terminal
import tayvoriq_calibrated_native_delivery_v1 as policy
from tayvoriq_contabo_recovery_decision import contabo_decision
from tayvoriq_lifecycle_controller_v1 import decide
from tayvoriq_contabo_operator_event import build_event
from test_tayvoriq_native_completeness_integration import future_failure_fixture

NOW = datetime(2026, 11, 29, 7, 2, 10, tzinfo=timezone.utc)


def case():
    args, evidence = future_failure_fixture()
    request, worker = args[1], evidence["worker"]["id"]
    controller = args[2]["id"]
    report = evidence["files"]["self-heal/report.json"]["document"]
    report["reason"] = "NATIVE_DURATION_OUTSIDE_TARGET:raw_voice:43.480000:expected=30.800000..39.200000"
    binding = {"request_id": request["request_id"], "source_context_sha256": request["source_context_sha256"],
               "controller_run_id": controller, "worker_run_id": worker, "worker_run_attempt": 1}
    hashes = {"raw_audio_sha256": "a" * 64, "input_sha256": "b" * 64,
              "script_sha256": "c" * 64, "spoken_text_sha256": "d" * 64}
    report["native_voice_failure"] = {**binding,
        "schema": "tayvoriq-rejected-native-voice-diagnostic-v1", "implementation_sha": evidence["implementation_sha"],
        "production_state": "FAILED", "quality_approved": False, "quality_gates_weakened": False,
        "error": {"message": report["reason"]},
        "files": {"voice_chatterbox_raw.wav": {"sha256": hashes["raw_audio_sha256"]},
                  "voice_chatterbox_input.txt": {"sha256": hashes["input_sha256"]}},
        "utterance_completeness": {**binding, **hashes,
            "schema": "tayvoriq-native-utterance-completeness-v1", "status": "UNVERIFIED",
            "diagnostic_only": True, "quality_approved": False, "quality_gates_weakened": False,
            "rate_recalibration_allowed": False, "reason": "ValueError:NATIVE_COMPLETENESS_OFFLINE_MODEL_MISSING"}}
    return args, evidence, report


def route(args, evidence):
    row = evidence["files"]["self-heal/report.json"]
    row["content_sha256"] = terminal.digest(row["document"])
    forbidden = Mock(side_effect=AssertionError("No production admission or historical retry is allowed"))
    value = contabo_decision(*args, diagnostics=forbidden, native_rate_lookup=forbidden,
        completeness_lookup=forbidden, completeness_worker_contract=forbidden,
        terminal_failure_lookup=lambda _: evidence)
    forbidden.assert_not_called()
    return value


def store():
    documents, writes = {}, []
    def read(path):
        return documents.get(path)
    def create(path, job):
        if path in documents:
            raise HTTPError("test", 422, "already exists", {}, None)
        writes.append(path)
        documents[path] = {"document": copy.deepcopy(job), "sha": "e" * 40}
    return documents, writes, read, create


def result(job, *, status="RUNNING", completeness="COMPLETE"):
    proof = {key: job[key] for key in ("request_id", "source_context_sha256", "controller_run_id",
        "worker_run_id", "worker_run_attempt", "raw_audio_sha256", "input_sha256")}
    text = "Diese gespeicherte Aufnahme enthält den vollständigen Beispielsatz."
    proof.update(schema="tayvoriq-native-utterance-completeness-v1", status=completeness,
        script_sha256="c" * 64, spoken_text_sha256="d" * 64, diagnostic_only=True,
        quality_approved=False, quality_gates_weakened=False, rate_recalibration_allowed=False,
        word_coverage=1.0, missing_spans=[], tail_present=True, source_claims={"passed": True},
        evidence={"schema": "tayvoriq-native-raw-asr-v1", "raw_audio_sha256": job["raw_audio_sha256"],
            "input_sha256": job["input_sha256"], "transcript": text,
            "transcript_sha256": hashlib.sha256(text.encode()).hexdigest(),
            "offline": True, "audio_mutated": False, "expected_script_prompt_used": False, "provider_calls": 0,
            "asr_model": policy.LOCAL_CTA_MODEL, "model_revision": policy.LOCAL_CTA_MODEL_REVISION,
            "model_hashes": policy.LOCAL_CTA_MODEL_HASHES, "faster_whisper_version": policy.LOCAL_CTA_ASR_VERSION,
            "decoder": policy.LOCAL_CTA_DECODER, "runner_sha256": terminal.NATIVE_UTTERANCE_RUNNER_SHA256})
    if completeness == "UNVERIFIED":
        proof.pop("evidence")
        proof["reason"] = "TimeoutExpired"
    return {**{key: job[key] for key in jobs.IDENTITY}, "schema": jobs.RESULT_SCHEMA,
        "status": status, "executor_run_id": 1234, "executor_run_attempt": 1,
        "checked_at": NOW.isoformat(), "next_check_at": "2026-11-29T07:07:10+00:00",
        "attempts": [{"executor_run_id": 1234, "executor_run_attempt": 1}],
        "diagnostic_only": True, "voice_generation_calls": 0, "quality_approved": False,
        "audio_mutated": False, "quality_gates_weakened": False, "utterance_completeness": proof,
        "error_code": "ASR_TIMEOUT", "model_preflight": {"model": policy.LOCAL_CTA_MODEL,
            "revision": policy.LOCAL_CTA_MODEL_REVISION, "hashes": policy.LOCAL_CTA_MODEL_HASHES,
            "faster_whisper_version": policy.LOCAL_CTA_ASR_VERSION}}


def test_consumed_take_routes_only_to_diagnosis_and_all_original_claims_remain():
    args, evidence, _ = case()
    before = copy.deepcopy(args)
    repair = route(args, evidence)
    assert repair["state"] == "RECOVERY_EXHAUSTED" and repair["attempt_used"] is True
    assert repair["voice_completeness_error_code"] == "OFFLINE_MODEL_MISSING"
    value = decide(*args[:3], contabo=repair)
    assert value["action"] == jobs.ACTION and value["state"] == "DIAGNOSTIC_REQUIRED"
    job = value["native_voice_diagnostic_job"]
    jobs.validate_job(job)
    assert job["voice_generation_calls"] == 0 and job["maximum_diagnostic_attempts"] == 2
    assert value["next_check_at"] is None and not value["dispatch_verified"]
    assert not {"native_completeness_plan", "next_implementation_sha"}.intersection(repair)
    assert jobs.build_job(route(args, evidence)) == job and args == before


@pytest.mark.parametrize("tamper", ["worker", "source", "raw", "input", "reason", "implementation", "quality"])
def test_unverified_or_foreign_environment_claim_cannot_enqueue(tamper):
    args, evidence, report = case()
    native = report["native_voice_failure"]
    proof = native["utterance_completeness"]
    if tamper == "worker": proof["worker_run_id"] += 1
    elif tamper == "source": proof["source_context_sha256"] = "e" * 64
    elif tamper == "raw": proof["raw_audio_sha256"] = "e" * 64
    elif tamper == "input": proof["input_sha256"] = "e" * 64
    elif tamper == "reason": proof["reason"] = "ValueError:unknown secret-bearing text"
    elif tamper == "implementation": native["implementation_sha"] = "e" * 40
    else: proof["quality_approved"] = True
    repair = route(args, evidence)
    assert repair["diagnostic_state"] == "VERIFIED"
    assert "native_voice_diagnostic_binding" not in repair
    assert decide(*args[:3], contabo=repair)["action"] == "NONE"


def test_queue_creation_is_the_durable_operation_and_restart_never_duplicates():
    args, evidence, _ = case()
    job = jobs.build_job(route(args, evidence))
    documents, writes, read, create = store()
    def response_lost(path, payload):
        create(path, payload)
        raise OSError("response lost after commit")
    first = jobs.enqueue(job, read, response_lost, now=NOW)
    second = jobs.enqueue(job, read, create, now=NOW)
    assert first == second and len(writes) == 1
    assert first["queue_verified"] and first["status"] == "QUEUED"
    assert first["next_check_at"] == "2026-11-29T07:05:00+00:00"
    assert "executor_run_id" not in first
    assert documents[jobs.queue_path(job)]["document"] == job


def test_crash_before_committing_queue_can_be_retried_without_an_orphan_reservation():
    args, evidence, _ = case()
    job = jobs.build_job(route(args, evidence))
    _, writes, read, create = store()
    with pytest.raises(OSError):
        jobs.enqueue(job, read, Mock(side_effect=OSError("before commit")), now=NOW)
    assert jobs.observe(job, read, now=NOW)["next_check_at"] is None
    assert jobs.enqueue(job, read, create, now=NOW)["queue_verified"] and len(writes) == 1


def test_foreign_existing_queue_is_not_overwritten_and_never_accepted():
    args, evidence, _ = case()
    job = jobs.build_job(route(args, evidence))
    documents, writes, read, create = store()
    documents[jobs.queue_path(job)] = {"document": {**job, "worker_run_id": 5}, "sha": "e" * 40}
    with pytest.raises(ValueError, match="DECISION_KEY_INVALID|QUEUE_BINDING_MISMATCH"):
        jobs.enqueue(job, read, create, now=NOW)
    assert writes == []


@pytest.mark.parametrize("status,expected", [("RUNNING", "DIAGNOSTIC_RUNNING"), ("RETRY_PENDING", "DIAGNOSTIC_QUEUED"), ("COMPLETED", "DIAGNOSTIC_COMPLETE"), ("BLOCKED", "DIAGNOSTIC_BLOCKED")])
def test_confirmed_consumer_result_advances_only_diagnostic_lifecycle(status, expected):
    args, evidence, _ = case()
    before = copy.deepcopy(args)
    repair = route(args, evidence)
    job = jobs.build_job(repair)
    documents, _, read, create = store()
    jobs.enqueue(job, read, create, now=NOW)
    documents[jobs.result_path(job)] = {"document": result(job, status=status), "sha": "f" * 40}
    observed = jobs.observe(job, read, now=NOW)
    value = decide(*args[:3], contabo=repair, native_diagnostic=observed)
    assert value["state"] == expected and value["action"] == "NONE"
    assert observed["executor_run_id"] == 1234 and not value["dispatch_verified"]
    if status in {"COMPLETED", "BLOCKED"}: assert value["next_check_at"] is None
    if status == "RETRY_PENDING": assert value["next_check_at"] == "2026-11-29T07:07:10+00:00"
    if status == "COMPLETED": assert observed["voice_completeness_state"] == "COMPLETE"
    assert repair["state"] == "RECOVERY_EXHAUSTED" and repair["rate_recalibration_allowed"] is False
    assert args == before and "quality_approved" not in observed


@pytest.mark.parametrize("field", jobs.IDENTITY)
def test_result_must_match_every_job_identity(field):
    args, evidence, _ = case()
    job = jobs.build_job(route(args, evidence))
    changed = result(job, status="COMPLETED")
    changed[field] = "foreign"
    with pytest.raises(ValueError, match="RESULT_BINDING_MISMATCH"):
        jobs.summarize_result(job, changed)


def test_completed_unverified_asr_and_changed_runner_never_claim_completeness():
    args, evidence, _ = case()
    job = jobs.build_job(route(args, evidence))
    unverified = result(job, status="COMPLETED", completeness="UNVERIFIED")
    assert jobs.summarize_result(job, unverified)["voice_completeness_state"] == "UNVERIFIED"
    changed = result(job, status="COMPLETED")
    changed["utterance_completeness"]["evidence"]["runner_sha256"] = "e" * 64
    assert jobs.summarize_result(job, changed)["voice_completeness_state"] == "UNVERIFIED"
    changed["quality_approved"] = True
    with pytest.raises(ValueError, match="SCOPE_INVALID"):
        jobs.summarize_result(job, changed)


def test_operator_event_reports_the_accepted_diagnostic_without_repeated_poll_notifications():
    args, evidence, _ = case()
    repair = route(args, evidence)
    job = jobs.build_job(repair)
    _, _, read, create = store()
    first = jobs.enqueue(job, read, create, now=NOW)
    event = build_event(decide(*args[:3], contabo=repair, native_diagnostic=first))
    assert event["state"] == "DIAGNOSTIC_QUEUED" and event["next_check_at"]
    assert "verbindlich eingeplant" in event["next"] and "kein Reparaturjob" not in event["text"]
    assert "executor_run_id" not in event
    later = {**first, "next_check_at": "2026-11-29T07:10:00+00:00"}
    assert build_event(decide(*args[:3], contabo=repair, native_diagnostic=later))["id"] == event["id"]


def test_unaccepted_or_completed_diagnosis_does_not_claim_background_progress():
    args, evidence, _ = case()
    repair = route(args, evidence)
    job = jobs.build_job(repair)
    pending = build_event(decide(*args[:3], contabo=repair))
    assert pending["next_check_at"] is None and "noch nicht bestätigt" in pending["next"]
    documents, _, read, create = store()
    jobs.enqueue(job, read, create, now=NOW)
    documents[jobs.result_path(job)] = {"document": result(job, status="COMPLETED", completeness="UNVERIFIED"), "sha": "f" * 40}
    completed = build_event(decide(*args[:3], contabo=repair, native_diagnostic=jobs.observe(job, read, now=NOW)))
    assert completed["state"] == "DIAGNOSTIC_COMPLETE" and completed["next_check_at"] is None
    assert "Folgeentscheidung ist noch offen" in completed["text"]
    assert "keine Aktion nötig" not in completed["text"]
