"""One blind full-recording Gemini observation after two bound uncertainties.

Pure standard-library contract, with lazy access to the byte-pinned historical
completeness evaluator. No HTTP, provider calls, file writes or execution claims.
Raw responses/transcripts never change. The optional canonical view removes only
one explicitly admitted orthographic form; it cannot fix a spoken lexical error.
"""
from __future__ import annotations

import copy
from functools import wraps
import hashlib
import json
import math
from pathlib import Path
import re

OPERATION_VERSION = "retained-native-gemini-v1"
MODEL = "gemini-3.8-flash"
RESOLVED_MODEL_PATTERN = r"gemini-3\.8-flash(?:-[0-9][0-9A-Za-z._-]{0,63})?"
PROMPT = ("Transkribiere die gesamte deutsche Audioaufnahme wortgetreu von Anfang bis Ende. "
    "Gib hörbare Fehler und Wiederholungen wieder. Korrigiere, ergänze und paraphrasiere nichts. "
    "Markiere unverständliche Stellen ausdrücklich mit [unverständlich]. "
    "Gib ausschließlich die vollständige Transkription aus, keine Zusammenfassung.")
PROMPT_SHA256 = hashlib.sha256(PROMPT.encode()).hexdigest()
GENERATION_CONFIG = {"temperature": 0, "candidateCount": 1, "maxOutputTokens": 4096,
                     "responseMimeType": "text/plain"}
SCHEMA = "tayvoriq-native-voice-adjudication-job-v1"
RESULT_SCHEMA = "tayvoriq-native-voice-adjudication-result-v1"
EVIDENCE_SCHEMA = "tayvoriq-native-gemini-asr-v1"
COMPLETENESS_SCHEMA = "tayvoriq-native-audio-adjudication-completeness-v1"
NORMALIZATION_POLICY = "netto-kaltmiete-orthography-v1"
EVALUATOR_MODULE = "tayvoriq_native_completeness_repair_v1.py"
EVALUATOR_SHA256 = "46e882a106d19ce4e716b3e597d7cdc2b20c0932b3cebc941212ec5a7c80ac1c"
PRODUCTION_IDENTITY = ("request_id", "source_context_sha256", "controller_run_id", "worker_run_id",
    "worker_run_attempt", "artifact_id", "artifact_digest", "raw_audio_sha256", "input_sha256", "implementation_sha")
IDENTITY = (*PRODUCTION_IDENTITY, "operation_version", "requested_model", "prompt_sha256",
    "parent_diagnostic_key", "parent_diagnostic_result_sha256", "parent_corroboration_key",
    "parent_corroboration_result_sha256", "decision_key")
SAFE_ERRORS = {"ADJUDICATION_EXECUTION_FAILED", "ADJUDICATION_PROVIDER_FAILED", "ADJUDICATION_PROVIDER_TIMEOUT",
    "ADJUDICATION_PROVIDER_UNAVAILABLE", "ADJUDICATION_PRIOR_ATTEMPT_UNCONFIRMED", "PRIOR_ATTEMPT_UNCONFIRMED",
    "ADJUDICATION_BINDING_MISMATCH", "ADJUDICATION_RESULT_UNVERIFIED", "ADJUDICATION_ARTIFACT_UNAVAILABLE",
    "ADJUDICATION_EVALUATOR_CHANGED", "ADJUDICATION_MODEL_MISMATCH", "ADJUDICATION_RESPONSE_INVALID"}
SCOPE_FALSE = ("quality_approved", "audio_mutated", "quality_gates_weakened")


class NativeAudioAdjudicationError(ValueError):
    pass


def require(condition, code):
    if not condition:
        raise NativeAudioAdjudicationError(code)


def _guard(function):
    @wraps(function)
    def guarded(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except NativeAudioAdjudicationError:
            raise
        except (ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError) as error:
            raise NativeAudioAdjudicationError("NATIVE_ADJUDICATION_EVIDENCE_INVALID:" + type(error).__name__) from error
    return guarded


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def text_sha256(value):
    require(isinstance(value, str), "NATIVE_ADJUDICATION_TEXT_REQUIRED")
    return hashlib.sha256(value.encode()).hexdigest()


def contract_sha256():
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def _sha(value, length=64):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{" + str(length) + "}", value) is not None


def _evaluator():
    import tayvoriq_native_completeness_repair_v1 as evaluator
    require(hashlib.sha256(Path(evaluator.__file__).read_bytes()).hexdigest() == EVALUATOR_SHA256,
            "NATIVE_ADJUDICATION_ORIGINAL_EVALUATOR_CHANGED")
    return evaluator


def _local_core(job):
    return {**{k: job[k] for k in PRODUCTION_IDENTITY}, "operation_version": "retained-native-offline-v1"}


def _corroboration_core(job):
    return {**{k: job[k] for k in PRODUCTION_IDENTITY}, "operation_version": "retained-native-groq-v1",
        "parent_diagnostic_key": job["parent_diagnostic_key"],
        "parent_diagnostic_result_sha256": job["parent_diagnostic_result_sha256"]}


@_guard
def validate_job(job):
    expected = set(IDENTITY) | {"schema", "state", "diagnostic_only", "voice_generation_calls",
        "quality_approved", "audio_mutated", "quality_gates_weakened", "maximum_provider_calls"}
    require(isinstance(job, dict) and set(job) == expected and job.get("schema") == SCHEMA
        and job.get("state") == "PENDING" and job.get("operation_version") == OPERATION_VERSION
        and job.get("requested_model") == MODEL and job.get("prompt_sha256") == PROMPT_SHA256,
        "NATIVE_ADJUDICATION_JOB_CHANGED")
    require(job.get("diagnostic_only") is True and type(job.get("voice_generation_calls")) is int
        and job["voice_generation_calls"] == 0 and type(job.get("maximum_provider_calls")) is int
        and job["maximum_provider_calls"] == 1 and all(job.get(k) is False for k in SCOPE_FALSE),
        "NATIVE_ADJUDICATION_JOB_SCOPE_CHANGED")
    require(isinstance(job["request_id"], str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", job["request_id"])
        and all(type(job[k]) is int and job[k] > 0 for k in ("controller_run_id", "worker_run_id", "worker_run_attempt", "artifact_id"))
        and job["worker_run_attempt"] == 1 and job["controller_run_id"] != job["worker_run_id"]
        and all(_sha(job[k]) for k in ("source_context_sha256", "raw_audio_sha256", "input_sha256", "decision_key",
            "parent_diagnostic_key", "parent_diagnostic_result_sha256", "parent_corroboration_key", "parent_corroboration_result_sha256"))
        and _sha(job["implementation_sha"], 40)
        and isinstance(job["artifact_digest"], str) and re.fullmatch(r"sha256:[a-f0-9]{64}", job["artifact_digest"]),
        "NATIVE_ADJUDICATION_PRODUCTION_IDENTITY_INVALID")
    require(job["parent_diagnostic_key"] == digest(_local_core(job))
        and job["parent_corroboration_key"] == digest(_corroboration_core(job))
        and job["decision_key"] == digest({k: job[k] for k in IDENTITY if k != "decision_key"}),
        "NATIVE_ADJUDICATION_PARENT_OR_DECISION_KEY_CHANGED")


def _raw_media(raw):
    require(isinstance(raw, dict) and all(type(raw.get(k)) is int and raw[k] > 0 for k in ("frames", "sample_rate", "channels"))
        and raw["channels"] == 1 and type(raw.get("duration_seconds")) in (float, int)
        and math.isfinite(raw["duration_seconds"]) and 0 < raw["duration_seconds"] <= 65
        and abs(raw["duration_seconds"] - raw["frames"] / raw["sample_rate"]) < 1e-6,
        "NATIVE_ADJUDICATION_RAW_MEDIA_INVALID")
    return {k: raw[k] for k in ("frames", "sample_rate", "channels", "duration_seconds")}


def _scope(result, *, provider):
    require(result.get("diagnostic_only") is True and type(result.get("voice_generation_calls")) is int
        and result["voice_generation_calls"] == 0 and all(result.get(k) is False for k in SCOPE_FALSE),
        "NATIVE_ADJUDICATION_PARENT_SCOPE_CHANGED")
    if provider:
        require(type(result.get("actual_provider_calls")) is int and result["actual_provider_calls"] == 1
            and type(result.get("maximum_provider_calls")) is int and result["maximum_provider_calls"] == 1,
            "NATIVE_ADJUDICATION_PARENT_CALL_COUNT_CHANGED")


def _raw_groq_text(job, result):
    evidence = result.get("transcript_evidence") or {}
    text, response = evidence.get("transcript"), evidence.get("raw_provider_response")
    expected = {"schema": "tayvoriq-native-groq-asr-v1", "provider": "groq", "model": "whisper-large-v3",
        "language": "de", "temperature": 0, "response_format": "verbose_json", "provider_calls": 1,
        "http_status": 200, "raw_audio_sha256": job["raw_audio_sha256"], "input_sha256": job["input_sha256"]}
    require(all(evidence.get(k) == v for k, v in expected.items()) and evidence.get("whole_recording") is True
        and evidence.get("audio_mutated") is False and evidence.get("expected_script_prompt_used") is False
        and isinstance(text, str) and text.strip() and evidence.get("transcript_sha256") == text_sha256(text)
        and isinstance(response, dict) and response.get("text") == text
        and evidence.get("raw_provider_response_sha256") == digest(response),
        "NATIVE_ADJUDICATION_GROQ_PARENT_TEXT_CHANGED")
    return text


@_guard
def validate_parent_results(job, parent_diagnostic_result, parent_corroboration_result, *, package):
    """Private restore path can use its authenticated original artifact package."""
    validate_job(job)
    local, groq = parent_diagnostic_result, parent_corroboration_result
    require(digest(local) == job["parent_diagnostic_result_sha256"]
        and local.get("decision_key") == job["parent_diagnostic_key"]
        and local.get("schema") == "tayvoriq-native-voice-diagnostic-result-v1"
        and local.get("status") == "COMPLETED" and all(local.get(k) == v for k, v in _local_core(job).items()),
        "NATIVE_ADJUDICATION_LOCAL_PARENT_UNBOUND")
    require(digest(groq) == job["parent_corroboration_result_sha256"]
        and groq.get("decision_key") == job["parent_corroboration_key"]
        and groq.get("schema") == "tayvoriq-native-voice-corroboration-result-v1"
        and groq.get("status") == "COMPLETED"
        and all(groq.get(k) == v for k, v in _corroboration_core(job).items()),
        "NATIVE_ADJUDICATION_GROQ_PARENT_UNBOUND")
    _scope(local, provider=False)
    _scope(groq, provider=True)
    local_proof, groq_proof = (row.get("utterance_completeness") or {} for row in (local, groq))
    require(all(row.get("status") == "UNVERIFIED" and row.get("diagnostic_only") is True
        and all(row.get(k) is False for k in ("quality_approved", "rate_recalibration_allowed", "quality_gates_weakened"))
        and all(row.get(k) == job[k] for k in ("raw_audio_sha256", "input_sha256", "source_context_sha256"))
        for row in (local_proof, groq_proof)), "NATIVE_ADJUDICATION_TWO_UNCERTAIN_PARENTS_REQUIRED")
    evidence = local_proof.get("evidence") or {}
    local_text = evidence.get("transcript")
    require(evidence.get("schema") == "tayvoriq-native-raw-asr-v1"
        and evidence.get("asr_model") == "Systran/faster-whisper-small"
        and evidence.get("offline") is True and evidence.get("audio_mutated") is False
        and evidence.get("expected_script_prompt_used") is False and evidence.get("provider_calls") == 0
        and all(evidence.get(k) == job[k] for k in ("raw_audio_sha256", "input_sha256"))
        and isinstance(local_text, str) and local_text.strip()
        and evidence.get("transcript_sha256") == text_sha256(local_text),
        "NATIVE_ADJUDICATION_LOCAL_PARENT_TEXT_CHANGED")
    raw = _raw_media(local.get("raw_audio"))
    require(raw == _raw_media(groq.get("raw_audio"))
        and evidence.get("audio_duration_seconds") == raw["duration_seconds"],
        "NATIVE_ADJUDICATION_PARENT_MEDIA_DISAGREEMENT")
    evaluator = _evaluator()
    block = evaluator.package_block_plan(package)
    require(block["input_file_sha256"] == job["input_sha256"]
        and digest(package["source_context"]) == job["source_context_sha256"],
        "NATIVE_ADJUDICATION_ORIGINAL_PACKAGE_CHANGED")
    text = _raw_groq_text(job, groq)
    evaluated = evaluator.evaluate_completeness_transcript(package, text)
    require(groq.get("evaluator") == {"module": EVALUATOR_MODULE, "implementation_sha": job["implementation_sha"],
        "module_sha256": EVALUATOR_SHA256} and digest(groq_proof.get("evaluation")) == digest(evaluated)
        and not (evaluated.get("passed") is True and evaluated.get("complete_ordered_utterance") is True),
        "NATIVE_ADJUDICATION_GROQ_PARENT_EVALUATION_CHANGED")
    return {"raw_audio": raw, "package_content_sha256": digest(package), "diagnostic_only": True,
            "quality_approved": False, "voice_generation_calls": 0}


def _package(job, request):
    evaluator = _evaluator()
    require(request.get("request_id") == job["request_id"]
        and request.get("source_context_sha256") == job["source_context_sha256"] == digest(request.get("source_context")),
        "NATIVE_ADJUDICATION_REQUEST_CHANGED")
    claim = request.get("native_speech_completeness_repair") or {}
    require(all(claim.get(k) == job[k] for k in ("controller_run_id", "worker_run_id", "worker_run_attempt"))
        and claim.get("next_implementation_sha") == job["implementation_sha"],
        "NATIVE_ADJUDICATION_PRODUCTION_CLAIM_CHANGED")
    variants = request["calibrated_native_delivery"]["calibrated_compiled_plan"]["variants"]
    found = []
    for platform, row in variants.items():
        package = row["text_package"]
        block = evaluator.package_block_plan(package)
        if block["input_file_sha256"] == job["input_sha256"]:
            require(block == claim.get("block_plan_by_platform", {}).get(platform),
                    "NATIVE_ADJUDICATION_TEXT_PARENT_CHANGED")
            found.append(package)
    require(len(found) == 1, "NATIVE_ADJUDICATION_EXACT_PACKAGE_REQUIRED")
    return found[0]


@_guard
def build_job(corroboration_job, corroboration_result, diagnostic_result, *, request):
    require(isinstance(corroboration_job, dict)
        and corroboration_job.get("schema") == "tayvoriq-native-voice-corroboration-job-v1"
        and corroboration_job.get("state") == "PENDING" and corroboration_job.get("operation_version") == "retained-native-groq-v1",
        "NATIVE_ADJUDICATION_PARENT_JOB_CHANGED")
    _scope(corroboration_job, provider=False)
    require(type(corroboration_job.get("maximum_provider_calls")) is int and corroboration_job["maximum_provider_calls"] == 1,
            "NATIVE_ADJUDICATION_PARENT_JOB_SCOPE_CHANGED")
    core = {**{k: corroboration_job[k] for k in PRODUCTION_IDENTITY}, "operation_version": OPERATION_VERSION,
        "requested_model": MODEL, "prompt_sha256": PROMPT_SHA256,
        "parent_diagnostic_key": corroboration_job["parent_diagnostic_key"],
        "parent_diagnostic_result_sha256": corroboration_job["parent_diagnostic_result_sha256"],
        "parent_corroboration_key": corroboration_job["decision_key"],
        "parent_corroboration_result_sha256": digest(corroboration_result)}
    job = {**core, "schema": SCHEMA, "state": "PENDING", "decision_key": digest(core), "diagnostic_only": True,
        "voice_generation_calls": 0, "quality_approved": False, "audio_mutated": False,
        "quality_gates_weakened": False, "maximum_provider_calls": 1}
    validate_job(job)
    require(corroboration_job["decision_key"] == digest(_corroboration_core(job)),
            "NATIVE_ADJUDICATION_PARENT_JOB_KEY_CHANGED")
    validate_parent_results(job, diagnostic_result, corroboration_result, package=_package(job, request))
    return job


@_guard
def canonical_transcript_view(transcript):
    """Only the named orthography; never fuzzy spelling or missing-word repair."""
    require(isinstance(transcript, str) and transcript.strip(), "NATIVE_ADJUDICATION_TRANSCRIPT_REQUIRED")
    changes = []
    pattern = re.compile(r"\bNetto-Kaltmiete(?:n)?\b")
    def replace(match):
        before = match.group(0)
        after = before.replace("Netto-Kaltmiete", "Nettokaltmiete", 1)
        changes.append({"start": match.start(), "end": match.end(), "before": before, "after": after,
                        "rule": NORMALIZATION_POLICY})
        return after
    canonical = pattern.sub(replace, transcript)
    return {"policy": NORMALIZATION_POLICY, "original_transcript_sha256": text_sha256(transcript),
        "canonical_transcript": canonical, "canonical_transcript_sha256": text_sha256(canonical),
        "transformations": changes}


@_guard
def evaluate_transcript(package, transcript):
    evaluator = _evaluator()
    evaluator.package_block_plan(package)
    raw = evaluator.evaluate_completeness_transcript(package, transcript)
    normalization = canonical_transcript_view(transcript)
    canonical = evaluator.evaluate_completeness_transcript(package, normalization["canonical_transcript"])
    complete = canonical.get("passed") is True and canonical.get("complete_ordered_utterance") is True
    return {"raw_evaluation": raw, "canonical_evaluation": canonical, "normalization": normalization,
            "status": "COMPLETE" if complete else "UNVERIFIED"}


@_guard
def completeness_proof(job, package, transcript):
    validate_job(job)
    require(_evaluator().package_block_plan(package)["input_file_sha256"] == job["input_sha256"]
        and digest(package["source_context"]) == job["source_context_sha256"], "NATIVE_ADJUDICATION_PACKAGE_UNBOUND")
    return {"schema": COMPLETENESS_SCHEMA, **evaluate_transcript(package, transcript),
        "diagnostic_only": True, "quality_approved": False, "rate_recalibration_allowed": False,
        "quality_gates_weakened": False,
        **{k: job[k] for k in ("raw_audio_sha256", "input_sha256", "source_context_sha256")}}


def _provider_text(response):
    require(isinstance(response, dict) and isinstance(response.get("modelVersion"), str)
        and re.fullmatch(RESOLVED_MODEL_PATTERN, response["modelVersion"]) is not None,
        "NATIVE_ADJUDICATION_RESOLVED_MODEL_CHANGED")
    candidates = response.get("candidates")
    require(isinstance(candidates, list) and len(candidates) == 1 and isinstance(candidates[0], dict)
        and candidates[0].get("finishReason") == "STOP" and candidates[0].get("index", 0) == 0,
        "NATIVE_ADJUDICATION_SINGLE_COMPLETE_CANDIDATE_REQUIRED")
    candidate = candidates[0]
    content = candidate.get("content") or {}
    parts = content.get("parts")
    require(content.get("role") == "model" and isinstance(parts, list) and len(parts) == 1
        and isinstance(parts[0], dict) and set(parts[0]) <= {"text", "thoughtSignature", "thought"}
        and ("thought" not in parts[0] or parts[0]["thought"] is False)
        and ("thoughtSignature" not in parts[0] or isinstance(parts[0]["thoughtSignature"], str))
        and isinstance(parts[0].get("text"), str) and parts[0]["text"].strip(),
        "NATIVE_ADJUDICATION_UNCHANGED_TEXT_PART_REQUIRED")
    require(not (response.get("promptFeedback") or {}).get("blockReason")
        and all(not row.get("blocked") for row in candidate.get("safetyRatings", []) if isinstance(row, dict)),
        "NATIVE_ADJUDICATION_BLOCKED_RESPONSE")
    return parts[0]["text"]


@_guard
def build_transcript_evidence(job, raw_response, *, submitted_audio_sha256):
    validate_job(job)
    require(submitted_audio_sha256 == job["raw_audio_sha256"], "NATIVE_ADJUDICATION_SUBMITTED_AUDIO_CHANGED")
    text = _provider_text(raw_response)
    return {"schema": EVIDENCE_SCHEMA, "provider": "gemini", "requested_model": MODEL,
        "resolved_model": raw_response["modelVersion"], "prompt_sha256": PROMPT_SHA256,
        "generation_config": copy.deepcopy(GENERATION_CONFIG), "audio_transport": "inlineData", "mime_type": "audio/wav",
        "raw_audio_sha256": job["raw_audio_sha256"], "input_sha256": job["input_sha256"],
        "submitted_audio_sha256": submitted_audio_sha256, "whole_recording": True,
        "expected_script_prompt_used": False, "audio_mutated": False, "provider_calls": 1, "http_status": 200,
        "transcript": text, "transcript_sha256": text_sha256(text),
        "raw_provider_response": copy.deepcopy(raw_response), "raw_provider_response_sha256": digest(raw_response)}


@_guard
def summarize_result(job, result, *, request, parent_diagnostic_result, parent_corroboration_result):
    validate_job(job)
    package = _package(job, request)
    parents = validate_parent_results(job, parent_diagnostic_result, parent_corroboration_result, package=package)
    require(isinstance(result, dict) and result.get("schema") == RESULT_SCHEMA
        and all(type(result.get(k)) is type(job[k]) and result[k] == job[k] for k in IDENTITY)
        and result.get("diagnostic_only") is True and type(result.get("voice_generation_calls")) is int
        and result["voice_generation_calls"] == 0 and all(result.get(k) is False for k in SCOPE_FALSE)
        and type(result.get("maximum_provider_calls")) is int and result["maximum_provider_calls"] == 1
        and type(result.get("actual_provider_calls")) is int and result["actual_provider_calls"] in (0, 1),
        "NATIVE_ADJUDICATION_RESULT_BINDING_OR_SCOPE_CHANGED")
    status = result.get("status")
    require(status in {"RUNNING", "COMPLETED", "BLOCKED"}
        and all(type(result.get(k)) is int and result[k] > 0 for k in ("executor_run_id", "executor_run_attempt"))
        and result["executor_run_attempt"] == 1, "NATIVE_ADJUDICATION_RESULT_STATUS_INVALID")
    summary = {"status": status, "executor_run_id": result["executor_run_id"], "executor_run_attempt": 1,
        "result_content_sha256": digest(result), "actual_provider_calls": result["actual_provider_calls"]}
    if status == "BLOCKED":
        summary.update(error_code=result.get("error_code") if result.get("error_code") in SAFE_ERRORS
            else "ADJUDICATION_RESULT_UNVERIFIED", decision_required="REVIEW_BOUND_ADJUDICATION_FAILURE")
    if status == "COMPLETED":
        evidence = result.get("transcript_evidence") or {}
        expected = build_transcript_evidence(job, evidence.get("raw_provider_response"),
            submitted_audio_sha256=evidence.get("submitted_audio_sha256"))
        require(result["actual_provider_calls"] == 1 and evidence == expected,
                "NATIVE_ADJUDICATION_RAW_RESPONSE_OR_TRANSCRIPT_CHANGED")
        require(_raw_media(result.get("raw_audio")) == parents["raw_audio"],
                "NATIVE_ADJUDICATION_RETAINED_AUDIO_METADATA_CHANGED")
        require(result.get("evaluator") == {"module": EVALUATOR_MODULE, "implementation_sha": job["implementation_sha"],
            "module_sha256": EVALUATOR_SHA256}
            and result.get("adjudication_contract") == {"module": Path(__file__).name, "module_sha256": contract_sha256()},
            "NATIVE_ADJUDICATION_EVALUATOR_OR_CONTRACT_CHANGED")
        proof = completeness_proof(job, package, evidence["transcript"])
        require(result.get("utterance_completeness") == proof,
                "NATIVE_ADJUDICATION_RAW_OR_CANONICAL_EVALUATION_CHANGED")
        state = proof["status"]
        summary.update(voice_completeness_state=state,
            decision_required="VERIFY_NATIVE_DURATION_FIX" if state == "COMPLETE" else "RESOLVE_RETAINED_UTTERANCE_UNCERTAINTY",
            raw_evaluation_passed=proof["raw_evaluation"].get("passed") is True,
            canonical_evaluation_passed=proof["canonical_evaluation"].get("passed") is True,
            canonical_transcript_sha256=proof["normalization"]["canonical_transcript_sha256"],
            normalization_count=len(proof["normalization"]["transformations"]))
    return summary
