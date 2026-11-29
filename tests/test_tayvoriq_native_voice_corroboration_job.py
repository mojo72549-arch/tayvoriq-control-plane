"""A single independent ASR call cannot reset speech budgets or bless a mismatch."""
import copy
import hashlib
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import tayvoriq_native_voice_corroboration_job as jobs
import tayvoriq_native_voice_diagnostic_job as local
import tayvoriq_native_completeness_repair_v1 as policy
from tayvoriq_lifecycle_controller_v1 import decide
from tayvoriq_contabo_operator_event import build_event
from test_tayvoriq_native_voice_diagnostic_job import NOW, case, route, result, store


def fixture():
    args, evidence, report = case()
    package = args[1]["calibrated_native_delivery"]["calibrated_compiled_plan"]["variants"]["youtube_shorts"]["text_package"]
    block = policy.package_block_plan(package)
    report["native_voice_failure"]["files"]["voice_chatterbox_input.txt"]["sha256"] = block["input_file_sha256"]
    report["native_voice_failure"]["utterance_completeness"]["input_sha256"] = block["input_file_sha256"]
    repair = route(args, evidence)
    parent_job = local.build_job(repair)
    parent_result = result(parent_job, status="COMPLETED")
    proof = parent_result["utterance_completeness"]
    proof.update(status="UNVERIFIED", word_coverage=.9375, missing_spans=["unaufgelöste Abweichung"],
        script_sha256=package["editorial_checkpoint_contract"]["script_sha256"],
        spoken_text_sha256=package["editorial_checkpoint_contract"]["spoken_text_sha256"],
        source_claims={"passed": False})
    proof["evidence"].update(segments=[{"text": proof["evidence"]["transcript"], "start": 0, "end": 43.0}],
                             audio_duration_seconds=43.48)
    parent_result["raw_audio"] = {"duration_seconds": 43.48, "frames": 1043520, "sample_rate": 24000, "channels": 1}
    job = jobs.build_job(parent_job, parent_result)
    documents, writes, read, create = store()
    create(local.queue_path(parent_job), parent_job)
    documents[local.result_path(parent_job)] = {"document": parent_result, "sha": "a" * 40}
    return args, repair, parent_job, parent_result, job, package, documents, writes, read, create


def corroborated(job, package, *, status="COMPLETED", text=None):
    text = package["editorial_spoken_text"] if text is None else text
    evaluation = policy.evaluate_completeness_transcript(package, text)
    response = {"text": text, "duration": 43.48, "segments": [{"start": 0, "end": 43, "text": text}]}
    return {**{key: job[key] for key in jobs.IDENTITY}, "schema": jobs.RESULT_SCHEMA, "status": status,
        "executor_run_id": 5678, "executor_run_attempt": 1, "checked_at": NOW.isoformat(),
        "maximum_provider_calls": 1, "actual_provider_calls": 1, "diagnostic_only": True,
        "voice_generation_calls": 0, "quality_approved": False, "quality_gates_weakened": False, "audio_mutated": False,
        "raw_audio": {"duration_seconds": 43.48, "frames": 1043520, "sample_rate": 24000, "channels": 1},
        "evaluator": {"module": "tayvoriq_native_completeness_repair_v1.py", "implementation_sha": job["implementation_sha"],
            "module_sha256": jobs.EVALUATOR_SHA256},
        "utterance_completeness": {"status": "COMPLETE" if evaluation["passed"] and evaluation["complete_ordered_utterance"] else "UNVERIFIED",
            "diagnostic_only": True, "quality_approved": False, "rate_recalibration_allowed": False, "quality_gates_weakened": False,
            **{key: job[key] for key in ("raw_audio_sha256", "input_sha256", "source_context_sha256")}, "evaluation": evaluation},
        "transcript_evidence": {"schema": "tayvoriq-native-groq-asr-v1", "provider": "groq", "model": "whisper-large-v3",
            "language": "de", "temperature": 0, "response_format": "verbose_json", "provider_calls": 1, "http_status": 200,
            "whole_recording": True, "expected_script_prompt_used": False, "audio_mutated": False,
            "raw_audio_sha256": job["raw_audio_sha256"], "input_sha256": job["input_sha256"],
            "transcript": text, "transcript_sha256": hashlib.sha256(text.encode()).hexdigest(),
            "raw_provider_response": response, "raw_provider_response_sha256": jobs.digest(response)}}


def test_independent_job_preserves_parent_and_all_production_claims():
    args, repair, parent, result, job, _, documents, writes, read, create = fixture()
    before = copy.deepcopy((args, repair, parent, result))
    old = local.observe(parent, read, now=NOW)
    state = decide(*args[:3], contabo=repair, native_diagnostic=old, native_corroboration_job=job)
    assert state["action"] == jobs.ACTION and state["state"] == "DIAGNOSTIC_REQUIRED"
    assert state["next_check_at"] is None and not state["dispatch_verified"]
    assert job["decision_key"] != parent["decision_key"]
    assert job["parent_diagnostic_result_sha256"] == jobs.digest(result)
    assert jobs.original_job(job) == parent
    assert job["voice_generation_calls"] == 0 and job["maximum_provider_calls"] == 1
    jobs.enqueue(job, read, create, request=args[1], now=NOW)
    assert len(writes) == 2 and documents[local.queue_path(parent)]["document"] == parent
    assert (args, repair, parent, result) == before


@pytest.mark.parametrize("tamper", ["no_evidence", "runner", "model", "prompt", "audio", "transcript", "raw_duration", "segments", "provider_calls"])
def test_corroboration_requires_a_real_complete_local_asr_attempt(tamper):
    _, _, parent, value, *_ = fixture()
    proof = value["utterance_completeness"]
    if tamper == "no_evidence": proof.pop("evidence")
    elif tamper == "runner": proof["evidence"]["runner_sha256"] = "f" * 64
    elif tamper == "model": proof["evidence"]["asr_model"] = "another-model"
    elif tamper == "prompt": proof["evidence"]["expected_script_prompt_used"] = True
    elif tamper == "audio": proof["evidence"]["raw_audio_sha256"] = "f" * 64
    elif tamper == "transcript": proof["evidence"]["transcript"] += " changed"
    elif tamper == "raw_duration": value["raw_audio"]["frames"] += 24000
    elif tamper == "segments": proof["evidence"]["segments"] = []
    else: proof["evidence"]["provider_calls"] = 1
    with pytest.raises(ValueError, match="UNVERIFIED"):
        jobs.build_job(parent, value)


def test_complete_or_still_running_local_result_never_creates_extra_job():
    _, _, parent, value, *_ = fixture()
    value["status"] = "RUNNING"
    assert jobs.build_job(parent, value) is None
    value["status"] = "COMPLETED"
    value["utterance_completeness"].update(status="COMPLETE", word_coverage=1, missing_spans=[], source_claims={"passed": True})
    assert jobs.build_job(parent, value) is None


def test_durable_enqueue_survives_lost_response_and_rejects_changed_parent():
    args, _, parent, value, job, _, documents, writes, read, create = fixture()
    def lost_response(path, payload):
        create(path, payload)
        raise OSError("response lost after commit")
    first = jobs.enqueue(job, read, lost_response, request=args[1], now=NOW)
    again = jobs.enqueue(job, read, create, request=args[1], now=NOW)
    assert first == again and len(writes) == 2
    documents[local.result_path(parent)]["document"] = {**value, "checked_at": "changed"}
    with pytest.raises(ValueError, match="PARENT_RESULT_CHANGED"):
        jobs.enqueue(job, read, Mock(), request=args[1], now=NOW)


def test_failed_or_unconfirmed_queue_create_cannot_claim_real_scheduled_work():
    args, _, _, _, job, _, _, writes, read, create = fixture()
    with pytest.raises(OSError):
        jobs.enqueue(job, read, Mock(side_effect=OSError("before commit")), request=args[1], now=NOW)
    with pytest.raises(ValueError, match="QUEUE_NOT_CONFIRMED"):
        jobs.enqueue(job, read, Mock(), request=args[1], now=NOW)
    assert len(writes) == 1 and jobs.observe(job, read, request=args[1], now=NOW)["next_check_at"] is None
    assert jobs.enqueue(job, read, create, request=args[1], now=NOW)["queue_verified"]


@pytest.mark.parametrize("field", jobs.IDENTITY)
def test_every_result_identity_including_parent_proof_must_match(field):
    args, _, _, _, job, package, *_ = fixture()
    value = corroborated(job, package)
    value[field] = "foreign"
    with pytest.raises(ValueError, match="RESULT_BINDING_MISMATCH"):
        jobs.summarize_result(job, value, request=args[1])


@pytest.mark.parametrize("tamper", ["model", "evaluator", "transcript", "response", "whole_recording", "prompt", "quality", "calls", "evaluation", "package"])
def test_false_or_foreign_independent_proof_never_grants_complete(tamper):
    args, _, _, _, job, package, *_ = fixture()
    value = corroborated(job, package)
    if tamper == "model": value["transcript_evidence"]["model"] = "other"
    elif tamper == "evaluator": value["evaluator"]["module_sha256"] = "f" * 64
    elif tamper == "transcript": value["transcript_evidence"]["transcript"] += " omitted"
    elif tamper == "response": value["transcript_evidence"]["raw_provider_response"]["text"] += " changed"
    elif tamper == "whole_recording": value["transcript_evidence"]["whole_recording"] = False
    elif tamper == "prompt": value["transcript_evidence"]["expected_script_prompt_used"] = True
    elif tamper == "quality": value["quality_approved"] = True
    elif tamper == "calls": value["actual_provider_calls"] = 2
    elif tamper == "evaluation": value["utterance_completeness"]["evaluation"]["coverage_score"] = 99
    else: package["script"] += " foreign"
    with pytest.raises(ValueError):
        jobs.summarize_result(job, value, request=args[1])


def test_actual_unchanged_evaluator_controls_complete_instead_of_status_boolean():
    args, _, _, _, job, package, *_ = fixture()
    passed = jobs.summarize_result(job, corroborated(job, package), request=args[1])
    assert passed["voice_completeness_state"] == "COMPLETE"
    for transcript in (package["editorial_spoken_text"].replace("Vermieter", "für Mieter"),
                       package["editorial_spoken_text"].replace("Betroffen sind", "Nicht betroffen sind")):
        value = corroborated(job, package, text=transcript)
        assert jobs.summarize_result(job, value, request=args[1])["voice_completeness_state"] == "UNVERIFIED"
        value["utterance_completeness"]["status"] = "COMPLETE"
        with pytest.raises(ValueError, match="COMPLETENESS_MISREPRESENTED"):
            jobs.summarize_result(job, value, request=args[1])


@pytest.mark.parametrize("status,expected", [("RUNNING", "DIAGNOSTIC_RUNNING"), ("COMPLETED", "DIAGNOSTIC_COMPLETE"), ("BLOCKED", "DIAGNOSTIC_BLOCKED")])
def test_actual_consumer_transitions_end_with_follow_up_and_no_new_production(status, expected):
    args, repair, parent, _, job, package, documents, _, read, create = fixture()
    before = copy.deepcopy(args)
    jobs.enqueue(job, read, create, request=args[1], now=NOW)
    documents[jobs.result_path(job)] = {"document": corroborated(job, package, status=status), "sha": "f" * 40}
    observation = jobs.observe(job, read, request=args[1], now=NOW)
    state = decide(*args[:3], contabo=repair, native_diagnostic=local.observe(parent, read, now=NOW),
        native_corroboration_job=job, native_corroboration=observation)
    event = build_event(state)
    assert state["state"] == expected and state["action"] == "NONE" and not state["dispatch_verified"]
    assert event["diagnostic_operation"] == "independent_full_recording_corroboration"
    if status != "RUNNING": assert state["next_check_at"] is None
    if status == "COMPLETED": assert "technische Folgeentscheidung ist noch offen" in event["text"]
    assert args == before and repair["state"] == "RECOVERY_EXHAUSTED"


def test_unknown_parent_observation_cannot_dispatch_and_poll_does_not_notify_again():
    args, repair, parent, _, job, _, _, _, read, create = fixture()
    original = local.observe(parent, read, now=NOW)
    changed = {**original, "result_content_sha256": "0" * 64}
    blocked = decide(*args[:3], contabo=repair, native_diagnostic=changed, native_corroboration_job=job)
    assert blocked["action"] == "NONE" and blocked["state"] == "DIAGNOSTIC_BLOCKED"
    accepted = jobs.enqueue(job, read, create, request=args[1], now=NOW)
    first = build_event(decide(*args[:3], contabo=repair, native_diagnostic=original,
        native_corroboration_job=job, native_corroboration=accepted))
    accepted["next_check_at"] = "2026-11-29T07:10:00+00:00"
    second = build_event(decide(*args[:3], contabo=repair, native_diagnostic=original,
        native_corroboration_job=job, native_corroboration=accepted))
    assert first["id"] == second["id"] and "verbindlich eingeplant" in first["next"]


def test_bad_result_preserves_the_accepted_queue_without_scheduling_another_call():
    args, _, _, _, job, package, documents, writes, read, create = fixture()
    jobs.enqueue(job, read, create, request=args[1], now=NOW)
    value = corroborated(job, package)
    value["worker_run_id"] += 1
    documents[jobs.result_path(job)] = {"document": value, "sha": "f" * 40}
    observed = jobs.observe(job, read, request=args[1], now=NOW)
    assert observed["queue_verified"] and observed["status"] == "BLOCKED" and observed["next_check_at"] is None
    assert "executor_run_id" not in observed and len(writes) == 2


def test_changed_historical_claim_cannot_establish_complete():
    args, _, _, _, job, package, *_ = fixture()
    value = corroborated(job, package)
    args[1]["calibrated_native_bootstrap_continuation"]["state"] = "RETRY_ELIGIBLE"
    with pytest.raises(ValueError):
        jobs.summarize_result(job, value, request=args[1])
