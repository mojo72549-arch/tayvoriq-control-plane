"""One independent full-recording ASR check after a bound uncertain local check."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
from urllib.error import HTTPError

import tayvoriq_native_voice_diagnostic_job as local

ACTION = "CONTABO_VOICE_CORROBORATION"
SCHEMA = "tayvoriq-native-voice-corroboration-job-v1"
RESULT_SCHEMA = "tayvoriq-native-voice-corroboration-result-v1"
OPERATION_VERSION = "retained-native-groq-v1"
IDENTITY = (*local.IDENTITY, "parent_diagnostic_key", "parent_diagnostic_result_sha256")
EVALUATOR_SHA256 = "46e882a106d19ce4e716b3e597d7cdc2b20c0932b3cebc941212ec5a7c80ac1c"
SAFE_ERRORS = {"CORROBORATION_EXECUTION_FAILED", "CORROBORATION_PROVIDER_FAILED",
    "CORROBORATION_PROVIDER_TIMEOUT", "CORROBORATION_PROVIDER_UNAVAILABLE",
    "CORROBORATION_PRIOR_ATTEMPT_UNCONFIRMED", "PRIOR_ATTEMPT_UNCONFIRMED",
    "CORROBORATION_BINDING_MISMATCH", "CORROBORATION_RESULT_UNVERIFIED",
    "CORROBORATION_ARTIFACT_UNAVAILABLE", "CORROBORATION_EVALUATOR_CHANGED"}
digest, require = local.digest, local.require


def queue_path(job):
    return ".automation/native-voice-corroborations/" + job["decision_key"] + ".json"


def result_path(job):
    return "run-status/native-voice-corroborations/" + job["decision_key"] + ".json"


def original_job(job):
    core = {key: job[key] for key in local.IDENTITY if key != "decision_key"}
    core.update(operation_version=local.OPERATION_VERSION)
    return {**core, "schema": local.SCHEMA, "state": "PENDING", "diagnostic_only": True,
        "voice_generation_calls": 0, "quality_approved": False, "audio_mutated": False,
        "quality_gates_weakened": False, "maximum_diagnostic_attempts": 2,
        "decision_key": digest(core)}


def validate_job(job):
    expected = set(IDENTITY) | {"schema", "state", "diagnostic_only", "voice_generation_calls",
        "quality_approved", "audio_mutated", "quality_gates_weakened", "maximum_provider_calls"}
    require(isinstance(job, dict) and set(job) == expected and job.get("schema") == SCHEMA
        and job.get("state") == "PENDING" and job.get("operation_version") == OPERATION_VERSION,
        "NATIVE_CORROBORATION_JOB_INVALID")
    local.validate_job(original_job(job))
    require(job.get("diagnostic_only") is True and type(job.get("voice_generation_calls")) is int
        and job["voice_generation_calls"] == 0 and type(job.get("maximum_provider_calls")) is int
        and job["maximum_provider_calls"] == 1
        and all(job.get(key) is False for key in ("quality_approved", "audio_mutated", "quality_gates_weakened")),
        "NATIVE_CORROBORATION_SCOPE_INVALID")
    require(all(isinstance(job[key], str) and re.fullmatch(r"[a-f0-9]{64}", job[key])
                for key in ("decision_key", "parent_diagnostic_key", "parent_diagnostic_result_sha256"))
        and original_job(job)["decision_key"] == job["parent_diagnostic_key"]
        and job["decision_key"] == digest({key: job[key] for key in IDENTITY if key != "decision_key"}),
        "NATIVE_CORROBORATION_PARENT_OR_DECISION_KEY_INVALID")


def _full_local_evidence(job, result):
    from tayvoriq_calibrated_native_delivery_v1 import (
        LOCAL_CTA_MODEL, LOCAL_CTA_MODEL_REVISION, LOCAL_CTA_MODEL_HASHES,
        LOCAL_CTA_ASR_VERSION, LOCAL_CTA_DECODER)
    from tayvoriq_contabo_terminal_failure import NATIVE_UTTERANCE_RUNNER_SHA256
    proof = result["utterance_completeness"]
    evidence, raw = proof.get("evidence") or {}, result.get("raw_audio") or {}
    transcript = evidence.get("transcript")
    expected = {"schema": "tayvoriq-native-raw-asr-v1", "asr_model": LOCAL_CTA_MODEL,
        "model_revision": LOCAL_CTA_MODEL_REVISION, "model_hashes": LOCAL_CTA_MODEL_HASHES,
        "faster_whisper_version": LOCAL_CTA_ASR_VERSION, "decoder": LOCAL_CTA_DECODER,
        "runner_sha256": NATIVE_UTTERANCE_RUNNER_SHA256, "raw_audio_sha256": job["raw_audio_sha256"],
        "input_sha256": job["input_sha256"]}
    require(all(evidence.get(key) == value for key, value in expected.items())
        and evidence.get("offline") is True and evidence.get("audio_mutated") is False
        and evidence.get("expected_script_prompt_used") is False
        and type(evidence.get("provider_calls")) is int and evidence["provider_calls"] == 0
        and isinstance(transcript, str) and bool(transcript.strip())
        and evidence.get("transcript_sha256") == hashlib.sha256(transcript.encode()).hexdigest()
        and isinstance(evidence.get("segments"), list) and bool(evidence["segments"])
        and all(isinstance(segment, dict) and isinstance(segment.get("text"), str)
                for segment in evidence["segments"]), "NATIVE_CORROBORATION_LOCAL_ASR_UNVERIFIED")
    _verify_media(raw, evidence.get("audio_duration_seconds"))
    require(all(re.fullmatch(r"[a-f0-9]{64}", str(proof.get(key) or ""))
                for key in ("script_sha256", "spoken_text_sha256"))
        and type(proof.get("word_coverage")) in (int, float) and 0 <= proof["word_coverage"] <= 1
        and isinstance(proof.get("missing_spans"), list)
        and isinstance(proof.get("source_claims"), dict), "NATIVE_CORROBORATION_LOCAL_EVALUATION_UNVERIFIED")


def _verify_media(raw, stated):
    require(all(type(raw.get(key)) is int and raw[key] > 0 for key in ("frames", "sample_rate", "channels"))
        and raw["channels"] == 1 and type(stated) in (int, float) and math.isfinite(stated)
        and 0 < stated <= 3600 and type(raw.get("duration_seconds")) in (int, float)
        and abs(raw["duration_seconds"] - raw["frames"] / raw["sample_rate"]) < 1e-6
        and abs(raw["duration_seconds"] - stated) < 1e-6, "NATIVE_CORROBORATION_MEDIA_UNVERIFIED")


def build_job(parent_job, parent_result):
    local.validate_job(parent_job)
    summary = local.summarize_result(parent_job, parent_result)
    if (summary["status"] != "COMPLETED" or summary.get("voice_completeness_state") != "UNVERIFIED"
            or (parent_result.get("utterance_completeness") or {}).get("status") != "UNVERIFIED"):
        return None
    _full_local_evidence(parent_job, parent_result)
    identity = {key: parent_job[key] for key in local.IDENTITY if key != "decision_key"}
    identity.update(operation_version=OPERATION_VERSION, parent_diagnostic_key=parent_job["decision_key"],
                    parent_diagnostic_result_sha256=digest(parent_result))
    job = {**identity, "schema": SCHEMA, "decision_key": digest(identity), "state": "PENDING",
        "diagnostic_only": True, "voice_generation_calls": 0, "quality_approved": False,
        "audio_mutated": False, "quality_gates_weakened": False, "maximum_provider_calls": 1}
    validate_job(job)
    return job


def _package(job, request):
    import tayvoriq_native_completeness_repair_v1 as evaluator
    require(hashlib.sha256(Path(evaluator.__file__).read_bytes()).hexdigest() == EVALUATOR_SHA256,
            "NATIVE_CORROBORATION_EVALUATOR_CHANGED")
    require(request.get("request_id") == job["request_id"]
        and request.get("source_context_sha256") == job["source_context_sha256"]
        and digest(request.get("source_context")) == job["source_context_sha256"],
        "NATIVE_CORROBORATION_REQUEST_CHANGED")
    claim = request.get("native_speech_completeness_repair") or {}
    require(all(claim.get(key) == job[key] for key in ("controller_run_id", "worker_run_id", "worker_run_attempt"))
        and claim.get("next_implementation_sha") == job["implementation_sha"],
        "NATIVE_CORROBORATION_PRODUCTION_CLAIM_CHANGED")
    evaluator.verify_runtime_completeness(request["editorial_recovery"], request["calibrated_native_delivery"], claim,
        controller=job["controller_run_id"], worker=job["worker_run_id"], implementation=job["implementation_sha"],
        reusable_workflow_pin=claim["reusable_workflow_pin"],
        bootstrap_continuation=request["calibrated_native_bootstrap_continuation"])
    packages = (request.get("calibrated_native_delivery") or {}).get("calibrated_compiled_plan", {}).get("variants", {})
    matches = []
    for platform, row in packages.items():
        package = row["text_package"]
        block = evaluator.package_block_plan(package)
        if block["input_file_sha256"] == job["input_sha256"]:
            require(block == claim.get("block_plan_by_platform", {}).get(platform),
                    "NATIVE_CORROBORATION_PACKAGE_CHANGED")
            matches.append(package)
    require(len(matches) == 1, "NATIVE_CORROBORATION_EXACT_PACKAGE_REQUIRED")
    return matches[0], evaluator


def summarize_result(job, result, *, request):
    require(isinstance(result, dict) and result.get("schema") == RESULT_SCHEMA
        and all(type(result.get(key)) is type(job[key]) and result.get(key) == job[key] for key in IDENTITY),
        "NATIVE_CORROBORATION_RESULT_BINDING_MISMATCH")
    require(result.get("diagnostic_only") is True and type(result.get("voice_generation_calls")) is int
        and result["voice_generation_calls"] == 0 and type(result.get("maximum_provider_calls")) is int
        and result["maximum_provider_calls"] == 1
        and type(result.get("actual_provider_calls")) is int and result["actual_provider_calls"] in (0, 1)
        and all(result.get(key) is False for key in ("quality_approved", "audio_mutated", "quality_gates_weakened")),
        "NATIVE_CORROBORATION_RESULT_SCOPE_INVALID")
    status = result.get("status")
    require(status in {"RUNNING", "COMPLETED", "BLOCKED"}
        and all(type(result.get(key)) is int and result[key] > 0 for key in ("executor_run_id", "executor_run_attempt")),
        "NATIVE_CORROBORATION_RESULT_STATUS_INVALID")
    summary = {"status": status, "executor_run_id": result["executor_run_id"],
        "executor_run_attempt": result["executor_run_attempt"], "result_content_sha256": digest(result),
        "actual_provider_calls": result["actual_provider_calls"], **local.evidence_times(result)}
    if status == "BLOCKED":
        summary.update(error_code=result.get("error_code") if result.get("error_code") in SAFE_ERRORS
            else "CORROBORATION_RESULT_UNVERIFIED", decision_required="REVIEW_BOUND_CORROBORATION_FAILURE")
    if status == "COMPLETED":
        evidence, proof = result.get("transcript_evidence") or {}, result.get("utterance_completeness") or {}
        text, response = evidence.get("transcript"), evidence.get("raw_provider_response")
        expected = {"schema": "tayvoriq-native-groq-asr-v1", "provider": "groq", "model": "whisper-large-v3",
            "language": "de", "temperature": 0, "response_format": "verbose_json", "provider_calls": 1,
            "http_status": 200, "raw_audio_sha256": job["raw_audio_sha256"], "input_sha256": job["input_sha256"]}
        require(result["actual_provider_calls"] == 1 and all(evidence.get(key) == value for key, value in expected.items())
            and evidence.get("whole_recording") is True and evidence.get("expected_script_prompt_used") is False
            and evidence.get("audio_mutated") is False and isinstance(text, str) and bool(text.strip())
            and evidence.get("transcript_sha256") == hashlib.sha256(text.encode()).hexdigest()
            and isinstance(response, dict) and response.get("text") == text
            and evidence.get("raw_provider_response_sha256") == digest(response),
            "NATIVE_CORROBORATION_TRANSCRIPT_UNVERIFIED")
        raw = result.get("raw_audio") or {}
        _verify_media(raw, raw.get("duration_seconds"))
        require(result.get("evaluator") == {"module": "tayvoriq_native_completeness_repair_v1.py",
            "implementation_sha": job["implementation_sha"], "module_sha256": EVALUATOR_SHA256},
            "NATIVE_CORROBORATION_EVALUATOR_UNVERIFIED")
        package, evaluator = _package(job, request)
        evaluation = evaluator.evaluate_completeness_transcript(package, text)
        require(proof.get("diagnostic_only") is True and proof.get("quality_approved") is False
            and proof.get("quality_gates_weakened") is False and proof.get("rate_recalibration_allowed") is False
            and all(proof.get(key) == job[key] for key in ("raw_audio_sha256", "input_sha256", "source_context_sha256"))
            and digest(proof.get("evaluation")) == digest(evaluation), "NATIVE_CORROBORATION_EVALUATION_CHANGED")
        complete = evaluation.get("passed") is True and evaluation.get("complete_ordered_utterance") is True
        completeness = "COMPLETE" if complete else "UNVERIFIED"
        require(proof.get("status") == completeness, "NATIVE_CORROBORATION_COMPLETENESS_MISREPRESENTED")
        summary.update(voice_completeness_state=completeness,
            decision_required="VERIFY_NATIVE_DURATION_FIX" if complete else "RESOLVE_RETAINED_UTTERANCE_UNCERTAINTY")
    return summary


def observe(job, read_file, *, request, now=None):
    validate_job(job)
    queue = read_file(queue_path(job))
    if queue is None:
        return {"status": "NOT_QUEUED", "decision_key": job["decision_key"], "queue_verified": False, "next_check_at": None}
    validate_job(queue["document"])
    require(queue["document"] == job, "NATIVE_CORROBORATION_QUEUE_BINDING_MISMATCH")
    summary = {"status": "QUEUED", "decision_key": job["decision_key"], "queue_verified": True,
        "queue_path": queue_path(job), "queue_blob_sha": queue["sha"], "decision_owner": local.OWNER,
        "queued_at": local.utc_timestamp(queue.get("committed_at")),
        "next_check_at": local.next_tick(now or datetime.now(timezone.utc))}
    value = read_file(result_path(job))
    if value is not None:
        try:
            summary.update(summarize_result(job, value["document"], request=request))
        except (KeyError, ValueError, TypeError, AttributeError):
            # A rejected result cannot erase the already authenticated queue.
            summary.update(status="BLOCKED", error_code="CORROBORATION_RESULT_UNVERIFIED",
                           decision_required="RESTORE_BOUND_CORROBORATION_EVIDENCE")
        if summary["status"] in {"COMPLETED", "BLOCKED"}:
            summary["next_check_at"] = None
    return summary


def enqueue(job, read_file, create_file, *, request, now=None):
    validate_job(job)
    parent = original_job(job)
    parent_observation = local.observe(parent, read_file, now=now)
    require(parent_observation.get("queue_verified") is True
        and parent_observation.get("result_content_sha256") == job["parent_diagnostic_result_sha256"],
        "NATIVE_CORROBORATION_PARENT_RESULT_CHANGED")
    parent_result = read_file(local.result_path(parent))
    require(parent_result is not None and build_job(parent, parent_result["document"]) == job,
            "NATIVE_CORROBORATION_DISPATCH_PLAN_CHANGED")
    if read_file(queue_path(job)) is None:
        try:
            create_file(queue_path(job), job)
        except (HTTPError, OSError):
            if read_file(queue_path(job)) is None:
                raise
    summary = observe(job, read_file, request=request, now=now)
    require(summary.get("queue_verified") is True, "NATIVE_CORROBORATION_QUEUE_NOT_CONFIRMED")
    return summary


def main():
    path = Path("/tmp/tayvoriq-lifecycle-decision.json")
    result = json.loads(path.read_text())
    require(result.get("action") == ACTION, "NATIVE_CORROBORATION_ACTION_INVALID")
    job = result["native_voice_corroboration_job"]
    validate_job(job)
    require(original_job(job) == local.build_job(result["contabo_repair"]),
            "NATIVE_CORROBORATION_PRODUCTION_BINDING_CHANGED")
    try:
        request = json.loads((Path("requests") / (job["request_id"] + ".json")).read_text())
        observation = enqueue(job, *local.client(os.environ.get("GH_TOKEN", "")), request=request)
        result["native_voice_corroboration"] = observation
        state = "DIAGNOSTIC_" + {"COMPLETED": "COMPLETE"}.get(observation["status"], observation["status"])
        result.update(action="NONE", state=state, reason="RETAINED_AUDIO_CORROBORATION_" + observation["status"],
                      next_check_at=observation.get("next_check_at"))
    except (HTTPError, OSError, KeyError, ValueError, TypeError):
        result.update(state="DIAGNOSTIC_BLOCKED", reason="NATIVE_CORROBORATION_QUEUE_UNCONFIRMED", next_check_at=None)
        result["native_voice_corroboration"] = {"status": "UNCONFIRMED", "queue_verified": False,
            "decision_key": job["decision_key"], "next_check_at": None, "decision_owner": local.OWNER}
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
        raise SystemExit("NATIVE_CORROBORATION_QUEUE_UNCONFIRMED") from None
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print("NATIVE_CORROBORATION_QUEUE_CONFIRMED:" + job["decision_key"])


if __name__ == "__main__":
    main()
