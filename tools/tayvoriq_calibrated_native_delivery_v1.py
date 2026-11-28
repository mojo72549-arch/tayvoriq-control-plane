"""Source-bound native editorial delivery using an authenticated speaking rate.

This module performs no provider calls, dispatches or request mutations. Existing
editorial and CPU records remain immutable. A controller must append the returned
delivery once, then bind a fresh attempt-one worker before the runtime can use it.
The short diagnostic establishes a planning rate, not a duration or quality pass.
Every revised voice and final video must satisfy the unchanged production gates.
"""
from __future__ import annotations

import copy
from datetime import datetime
from functools import wraps
import hashlib
import json
import math
from pathlib import Path
import re

KIND = "CALIBRATED_NATIVE_EDITORIAL_DELIVERY"
SCHEMA = "tayvoriq-calibrated-native-delivery-v1"
PROOF_SCHEMA = "tayvoriq-native-rate-measurement-proof-v1"
PROFILE_ID = "chatterbox-v3-native-de-cfg030-v1"
STUDIO = "mojo72549-arch/shorts-agent-studio"
FAILED_CONTROLLER = 46170925621
FAILED_WORKER = 46170953648
FAILED_IMPLEMENTATION = "c075357b18247ca43dd8fa17d9e6c7eb4d3deb4b"
CALIBRATION_RUN = 46177369454
FAILURE_REASON = "NATIVE_DURATION_OUTSIDE_TARGET:raw_voice:26.400000:expected=30.800000..39.200000"
VOICE_PROFILE = {
    "profile_id": PROFILE_ID, "provider": "chatterbox", "model_version": "v3", "language_id": "de",
    "cfg_weight": 0.30, "exaggeration": 0.50,
    "reference_commit": "08e2dada47d4e823ae139d1151a07fea1ff5d92c",
    "reference_source_sha256": "8e808b1748d68c2fbf879382453fc43b1e7427b90856a31f3ca21b002567452e",
    "reference_pcm_sha256": "462ced1fa61b8e157d85f47a77ef41e1e852e9b4fb64f012b76366f360d6b4aa",
    "chunk_count": 1, "speed_factor": 1.0, "pitch_factor": 1.0, "tail_padding_seconds": 0.0,
}
RUNTIME_BUDGET_CONTRACT = {
    "worker_timeout_seconds": 480, "maximum_takes": 1, "voice_phase_budget_seconds": 720,
    "combined_voice_budget_seconds": 1440, "controller_budget_seconds": 2160,
    "final_stage_reserve_seconds": 720,
}
SHARED_FILES = ("tayvoriq_spoken_claim_contract_v1.py", "tayvoriq_editorial_duration_v1.py",
                "tayvoriq_editorial_retention_v1.py", "tayvoriq_editorial_cpu_continuation.py",
                "tayvoriq_calibrated_editorial_compiler_v1.py", "tayvoriq_calibrated_native_delivery_v1.py")
FAILED_FILES = ("control-plane/production-manifest.json", "recovery-checkpoint-meta.json",
                "control-plane/editorial-repair-plan.json", "control-plane/editorial-cpu-continuation.json",
                "self-heal/report.json", "control-plane/contabo-result.json")
CALIBRATION_FILES = ("diagnostic-manifest.json", "baseline/editorial_plan.json",
                     "baseline/technical_continuation.json", "baseline/source_context.resume.json",
                     "baseline/youtube_shorts/text_package.json", "generator-report.json")
CLAIM_FIELDS = ("quality_recovery", "editorial_recovery", "editorial_cpu_recovery")
PLATFORMS = {"youtube_shorts", "tiktok"}
BINDING_FIELDS = {"state", "controller_run_id", "worker_run_id"}
WORKER_SHA256 = "b212064c1486c76b0d04cbdda6939b960a4698324ec4acb01753eb3d761f47c4"
PACKAGE_COMMIT = "65b18437192794391a0308a8f705b1e33e633948"
MODEL_REVISION = "5bb1f6ee58e50c3b8d408bc82a6d3740c2db6e18"
DEPENDENCY_HASHES = {
    "chatterbox/mtl_tts.py": "936759044e54cffe8c68b91b32e01da0bc032a1e084f769f0403080d86ad153c",
    "chatterbox/models/t3/t3.py": "bfb689c9018a329aa3a1a364aaa6d03a68a97b7352cbc394a13d4711742f9a0a",
    "chatterbox/models/s3tokenizer/s3tokenizer.py": "76eae9f95b14608c4847c9d7acfcf08138c365640b0d4589de01e742b0e5eb43",
    "chatterbox/models/tokenizers/tokenizer.py": "e169f02f14b008e8e7a4f29df66ecafaa29972ff4a38724b51545b8563861889",
}
MODEL_HASHES = {
    "ve.pt": "4b16d836bc598509860f6fa068165a8bb5e9ac84f05582dfcf278a5a372879f1",
    "s3gen.pt": "9b9ff07e60b20c136e2b1b3d7563a24604e8d2c4c267888d1ee929dd0151d2a3",
    "t3_mtl23ls_v3.safetensors": "5abca8321ede76f8e61f1cc0d19aea6c946b28871017ce8726f8a69203f05953",
    "grapheme_mtl_merged_expanded_v1.json": "69632f47220a788a52ce2661d096453c5655e9bf25289d89a8d832c46ee07dbf",
}
LOCAL_CTA_MODEL = "Systran/faster-whisper-small"
LOCAL_CTA_MODEL_REVISION = "536b0662742c02347bc0e980a01041f333bce120"
LOCAL_CTA_ASR_VERSION = "1.2.1"
LOCAL_CTA_RUNNER_SHA256 = "9aa5b112842781659ce55e38ba547186de1c9a84a510c93b3638f11cc70d5e17"
CANONICAL_RATE_ASR_FILE_SHA256 = "7bd9994876cf82146c893dc82488bae39701f38918cecc054f4faa834fef8669"
CANONICAL_RATE_ASR_CONTENT_SHA256 = "7d6a01b6a9f17c4dd7bf75d9be40d7b192e59a9dfb35ce49dce7489b093b8368"
LOCAL_CTA_MODEL_HASHES = {
    "config.json": "b55496ac7940a7ae47d2c01eab40edfd8701feec1229d9cce3b40014383fb828",
    "model.bin": "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671",
    "tokenizer.json": "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab",
    "vocabulary.txt": "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913",
}
LOCAL_CTA_DECODER = {"language": "de", "task": "transcribe", "beam_size": 5,
    "temperature": 0, "condition_on_previous_text": False, "initial_prompt": None,
    "word_timestamps": True, "vad_filter": False}


class CalibratedNativeDeliveryError(ValueError):
    """Unproved, changed or already consumed calibrated native delivery."""


def _evidence_guard(function):
    @wraps(function)
    def guarded(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except CalibratedNativeDeliveryError:
            raise
        except (KeyError, TypeError, AttributeError, IndexError, ValueError, RuntimeError, OverflowError) as error:
            raise CalibratedNativeDeliveryError("CALIBRATED_NATIVE_EVIDENCE_INVALID:" + type(error).__name__) from error
    return guarded


def require(condition, code):
    if not condition:
        raise CalibratedNativeDeliveryError(code)


def digest(value):
    try:
        raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    except (ValueError, TypeError) as error:
        raise CalibratedNativeDeliveryError("NATIVE_PROFILE_NONCANONICAL_JSON") from error
    return hashlib.sha256(raw).hexdigest()


def _text_hash(value):
    require(isinstance(value, str), "NATIVE_PROFILE_TEXT_REQUIRED")
    return hashlib.sha256(value.encode()).hexdigest()


def _sha(value, length=64):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{" + str(length) + "}", value) is not None


def _id(value):
    return type(value) in (int, str) and re.fullmatch(r"[1-9][0-9]*", str(value)) is not None


def _same_id(value, expected):
    return _id(value) and _id(expected) and str(value) == str(expected)


def _number(value, code):
    require(type(value) in (int, float) and math.isfinite(value), code)
    return float(value)


def shared_contract_hashes():
    return {name: hashlib.sha256((Path(__file__).parent / name).read_bytes()).hexdigest() for name in SHARED_FILES}


def _documents(records, names):
    require(isinstance(records, dict) and set(records) == set(names), "NATIVE_PROFILE_DOCUMENT_SET_INVALID")
    docs = {}
    for name in names:
        record = records[name]
        require(isinstance(record, dict) and isinstance(record.get("document"), dict)
                and _sha(record.get("file_sha256"))
                and record.get("content_sha256") == digest(record["document"]),
                "NATIVE_PROFILE_DOCUMENT_HASH_MISMATCH:" + name)
        docs[name] = record["document"]
    return docs


def _artifact(record):
    require(_id(record.get("artifact_id")) and isinstance(record.get("artifact_digest"), str)
            and re.fullmatch(r"sha256:[a-f0-9]{64}", record["artifact_digest"]),
            "NATIVE_PROFILE_ARTIFACT_UNBOUND")


def _failed_execution(proof):
    require(isinstance(proof, dict) and proof.get("schema") == PROOF_SCHEMA
            and proof.get("proof_source") == "verified-private-diagnostic-artifacts"
            and proof.get("diagnostic_only") is True
            and proof.get("original_duration_passed") is False and proof.get("quality_approved") is False
            and proof.get("quality_gates_weakened") is False, "NATIVE_PROFILE_PROOF_SCHEMA_INVALID")
    failed = proof.get("failed_execution")
    require(isinstance(failed, dict) and _same_id(failed.get("controller_run_id"), FAILED_CONTROLLER)
            and _same_id(failed.get("worker_run_id"), FAILED_WORKER)
            and _same_id(failed.get("worker_run_attempt"), 1)
            and failed.get("implementation_sha") == FAILED_IMPLEMENTATION
            and failed.get("worker_status") == "completed" and failed.get("worker_conclusion") == "failure"
            and failed.get("worker_workflow") == ".github/workflows/tayvoriq-contabo-produce.yml"
            and failed.get("worker_head_branch") == "main", "NATIVE_PROFILE_FAILED_EXECUTION_MISMATCH")
    try:
        stopped = datetime.fromisoformat(str(failed.get("stopped_at") or "").replace("Z", "+00:00"))
    except ValueError as error:
        raise CalibratedNativeDeliveryError("NATIVE_PROFILE_FAILED_STOP_TIME_INVALID") from error
    require(stopped.utcoffset() is not None, "NATIVE_PROFILE_FAILED_STOP_TIME_INVALID")
    _artifact(failed)
    docs = _documents(failed.get("files"), FAILED_FILES)
    manifest, checkpoint, original, cpu, report, result = (docs[name] for name in FAILED_FILES)
    rid, source = original.get("request_id"), original.get("source_context_sha256")
    require(rid == "telegram-3888-trend-2" and _sha(source)
            and proof.get("request_id") == rid and proof.get("source_context_sha256") == source,
            "NATIVE_PROFILE_REQUEST_IDENTITY_INVALID")
    require(manifest.get("source_request_id") == rid and manifest.get("source_context_sha256") == source
            and _same_id(manifest.get("run_id"), FAILED_CONTROLLER)
            and _same_id(manifest.get("execution_run_id"), FAILED_WORKER)
            and _same_id(manifest.get("run_attempt"), 1)
            and manifest.get("implementation_sha") == manifest.get("implementation_ref") == FAILED_IMPLEMENTATION
            and manifest.get("implementation_binding") == "production-green-immutable-sha"
            and manifest.get("execution_backend") == "contabo_private_runner"
            and manifest.get("autocodefix_overlay_applied") is False
            and manifest.get("autocodefix_patch_sha256") is None
            and manifest.get("quality_gates_weakened") is False, "NATIVE_PROFILE_FAILED_MANIFEST_MISMATCH")
    require(original.get("repair_kind") == "EDITORIAL_CHECKPOINT_REPAIR"
            and original.get("planned_attempts") == 1 and original.get("voice_reuse_allowed") is False
            and original.get("editorial_checkpoint_repair_verified") is True
            and original.get("quality_gates_weakened") is False
            and original.get("target_duration") == 35 and _sha(original.get("compiled_plan_sha256"))
            and _sha(original.get("decision_key"))
            and digest(checkpoint) == original.get("checkpoint_content_sha256")
            and checkpoint.get("source_request_id") == rid and checkpoint.get("source_context_sha256") == source
            and _same_id(checkpoint.get("run_id"), original.get("parent_run_id"))
            and checkpoint.get("implementation_sha") == original.get("implementation_sha")
            and checkpoint.get("quality_gates_weakened") is False, "NATIVE_PROFILE_ORIGINAL_LINEAGE_CHANGED")
    for field in ("before_script_sha256_by_platform", "after_script_sha256_by_platform"):
        hashes = original.get(field)
        require(isinstance(hashes, dict) and set(hashes) == PLATFORMS
                and all(_sha(value) for value in hashes.values()), "NATIVE_PROFILE_ORIGINAL_SCRIPT_HASHES_MISSING")
    require(cpu.get("schema") == "tayvoriq-editorial-cpu-continuation-v1"
            and cpu.get("repair_kind") == "EDITORIAL_CPU_TECHNICAL_CONTINUATION"
            and cpu.get("state") == "DISPATCHED" and cpu.get("planned_technical_continuations") == 1
            and cpu.get("request_id") == rid and cpu.get("source_context_sha256") == source
            and _same_id(cpu.get("controller_run_id"), FAILED_CONTROLLER)
            and _same_id(cpu.get("worker_run_id"), FAILED_WORKER)
            and cpu.get("next_implementation_sha") == FAILED_IMPLEMENTATION
            and cpu.get("original_plan_content_sha256") == digest(original)
            and cpu.get("original_decision_key") == original["decision_key"]
            and cpu.get("voice_reuse_allowed") is False and cpu.get("quality_gates_weakened") is False
            and all(cpu.get(field) == original.get(field) for field in
                    ("compiled_plan_sha256", "checkpoint_content_sha256", "before_script_sha256_by_platform",
                     "after_script_sha256_by_platform")), "NATIVE_PROFILE_CONSUMED_CPU_RECORD_CHANGED")
    require(report.get("schema_version") == 2 and _same_id(report.get("run_id"), FAILED_CONTROLLER)
            and report.get("request_id") == rid and report.get("source_context_sha256") == source
            and report.get("state") == "PUBLISHABLE_OUTPUT_RETRY_REQUIRED"
            and report.get("reason") == FAILURE_REASON and report.get("attempt_count") == 1
            and report.get("repair_kind") == "EDITORIAL_CHECKPOINT_REPAIR"
            and report.get("technical_repair_kind") == cpu["repair_kind"]
            and report.get("original_plan_content_sha256") == digest(original)
            and report.get("technical_continuation_content_sha256") == digest(cpu)
            and report.get("technical_decision_key") == cpu.get("decision_key")
            and _same_id(report.get("execution_controller_run_id"), FAILED_CONTROLLER)
            and _same_id(report.get("execution_worker_run_id"), FAILED_WORKER)
            and report.get("execution_worker_run_attempt") == 1
            and report.get("original_checkpoint_preserved") is True
            and all(report.get(key) is False for key in
                    ("render_reused", "voice_reused", "full_pipeline_restarted", "quality_gates_weakened")),
            "NATIVE_PROFILE_DURATION_STOP_UNPROVEN")
    require(result.get("schema") == "tayvoriq-contabo-result-v1"
            and _same_id(result.get("run_id"), FAILED_CONTROLLER) and _same_id(result.get("run_attempt"), 1)
            and result.get("request_id") == rid and result.get("source_context_sha256") == source
            and result.get("quality_passed") is False and result.get("quality_gates_weakened") is False,
            "NATIVE_PROFILE_FAILED_RESULT_MISMATCH")
    return docs


def _package(package, original):
    from tayvoriq_editorial_duration_v1 import NativeDurationError, _verified_package
    try:
        duration, spoken = _verified_package(package)
    except (NativeDurationError, KeyError, TypeError) as error:
        raise CalibratedNativeDeliveryError("NATIVE_PROFILE_PACKAGE_CONTRACT_INVALID") from error
    platform = package.get("platform")
    contract = package.get("editorial_checkpoint_contract") or {}
    require(platform in PLATFORMS and package.get("topic") == original.get("topic")
            and package.get("target_duration") == original.get("target_duration")
            and digest(package.get("source_context")) == original.get("source_context_sha256")
            and contract.get("script_sha256") == original["after_script_sha256_by_platform"][platform]
            and contract.get("before_script_sha256") == original["before_script_sha256_by_platform"][platform],
            "NATIVE_PROFILE_PACKAGE_SOURCE_OR_SCRIPT_CHANGED")
    return duration, spoken


def _calibration_inputs(proof):
    failed_docs = _failed_execution(proof)
    original, cpu = failed_docs[FAILED_FILES[2]], failed_docs[FAILED_FILES[3]]
    checkpoint = failed_docs[FAILED_FILES[1]]
    job_record = proof.get("checkpoint_job")
    require(isinstance(job_record, dict) and isinstance(job_record.get("document"), dict)
            and _sha(job_record.get("file_sha256"))
            and job_record.get("file_sha256") == checkpoint.get("files_sha256", {}).get("job.json")
            and job_record.get("content_sha256") == digest(job_record["document"]),
            "CALIBRATED_NATIVE_PARENT_JOB_UNBOUND")
    canonical_job = job_record["document"]
    calibration = proof.get("calibration")
    require(isinstance(calibration, dict) and _same_id(calibration.get("run_id"), CALIBRATION_RUN)
            and _same_id(calibration.get("run_attempt"), 1) and _sha(calibration.get("head_sha"), 40)
            and calibration.get("event") == "push" and calibration.get("head_branch") == "main"
            and calibration.get("path") == ".github/workflows/tayvoriq-native-pacing-calibration.yml"
            and calibration.get("status") == "completed" and calibration.get("conclusion") == "success",
            "NATIVE_PROFILE_CALIBRATION_EXECUTION_INVALID")
    _artifact(calibration)
    docs = _documents(calibration.get("files"), CALIBRATION_FILES)
    manifest, saved_original, saved_cpu, source, package, generator = (docs[name] for name in CALIBRATION_FILES)
    require(saved_original == original and saved_cpu == cpu
            and digest(source) == original["source_context_sha256"] and package.get("source_context") == source,
            "NATIVE_PROFILE_DIAGNOSTIC_LINEAGE_CHANGED")
    duration, spoken = _package(package, original)
    require(package.get("platform") == "youtube_shorts", "NATIVE_PROFILE_CALIBRATION_PLATFORM_CHANGED")
    text = calibration.get("input_text")
    require(isinstance(text, dict) and isinstance(text.get("text"), str)
            and text["text"].strip() == spoken and text.get("file_sha256") == _text_hash(text["text"]),
            "NATIVE_PROFILE_CALIBRATION_INPUT_CHANGED")
    require(manifest.get("schema") == "tayvoriq-native-pacing-calibration-v1"
            and manifest.get("diagnostic_only") is True and manifest.get("phase") == "diagnostic_complete"
            and _same_id(manifest.get("diagnostic_run_id"), CALIBRATION_RUN)
            and manifest.get("launch_head_sha") == manifest.get("diagnostic_workflow_sha") == calibration["head_sha"]
            and manifest.get("launch_event") == "push"
            and manifest.get("request_id") == original["request_id"]
            and manifest.get("source_context_sha256") == original["source_context_sha256"]
            and _same_id(manifest.get("original_controller_run_id"), FAILED_CONTROLLER)
            and _same_id(manifest.get("original_worker_run_id"), FAILED_WORKER)
            and manifest.get("original_implementation_sha") == FAILED_IMPLEMENTATION
            and manifest.get("original_technical_decision_key") == cpu["decision_key"]
            and manifest.get("worker_process_invocations") == 1 and manifest.get("maximum_full_takes") == 1
            and manifest.get("automatic_retries") == manifest.get("asr_provider_calls") == 0
            and manifest.get("returncode") == 0 and manifest.get("timed_out") is False
            and manifest.get("original_files_unchanged") is True
            and all(manifest.get(key) is False for key in
                    ("production_retry", "quality_pass_claimed", "production_gates_executed",
                     "post_speed_transform", "silence_padding")), "NATIVE_PROFILE_DIAGNOSTIC_MANIFEST_INVALID")
    runtime = manifest.get("runtime_before")
    require(isinstance(runtime, dict) and runtime == manifest.get("runtime_after")
            and runtime.get("worker", {}).get("sha256") == WORKER_SHA256
            and runtime.get("package_commit") == PACKAGE_COMMIT and runtime.get("model_revision") == MODEL_REVISION,
            "NATIVE_PROFILE_DIAGNOSTIC_RUNTIME_CHANGED")
    for group, expected in (("dependencies", DEPENDENCY_HASHES), ("models", MODEL_HASHES)):
        records = runtime.get(group)
        require(isinstance(records, dict) and set(records) == set(expected)
                and all(records[name].get("sha256") == digest_ for name, digest_ in expected.items()),
                "NATIVE_PROFILE_DIAGNOSTIC_RUNTIME_HASH_MISMATCH:" + group)
    reference = manifest.get("reference") or {}
    require(reference.get("source_commit") == VOICE_PROFILE["reference_commit"]
            and reference.get("source_sha256") == VOICE_PROFILE["reference_source_sha256"]
            and reference.get("pcm_sha256") == VOICE_PROFILE["reference_pcm_sha256"]
            and reference.get("sample_rate") == 24000 and reference.get("channels") == 1
            and reference.get("frames") == 221696
            and reference.get("reference_reconstructed_from_pinned_source") is True,
            "NATIVE_PROFILE_REFERENCE_IDENTITY_CHANGED")
    archive_files, original_files = manifest.get("files") or {}, manifest.get("original_files") or {}
    for name in CALIBRATION_FILES[1:]:
        require(archive_files.get(name, {}).get("sha256") == calibration["files"][name]["file_sha256"],
                "NATIVE_PROFILE_ARCHIVE_FILE_HASH_MISMATCH:" + name)
        if name.startswith("baseline/"):
            require(original_files.get(name.removeprefix("baseline/"), {}).get("sha256")
                    == calibration["files"][name]["file_sha256"],
                    "NATIVE_PROFILE_RETAINED_INPUT_HASH_MISMATCH:" + name)
    require(archive_files.get("baseline/youtube_shorts/voice_chatterbox_input.txt", {}).get("sha256")
            == original_files.get("youtube_shorts/voice_chatterbox_input.txt", {}).get("sha256")
            == text["file_sha256"], "NATIVE_PROFILE_SPOKEN_INPUT_FILE_UNBOUND")
    require(generator.get("passed") is True and generator.get("provider") == "chatterbox_multilingual"
            and generator.get("model_version") == generator.get("requested_model_version") == "v3"
            and generator.get("model_version_fallback") is False and generator.get("language_id") == "de"
            and generator.get("reference_audio_used") is True and generator.get("chunks") == [spoken]
            and generator.get("chunk_count") == 1 and generator.get("cfg_weight") == 0.30
            and generator.get("exaggeration") == 0.50 and generator.get("sample_rate") == 24000
            and generator.get("audio_container") == "wav-pcm16-standard-library",
            "NATIVE_PROFILE_GENERATOR_INPUT_OR_SETTINGS_CHANGED")
    raw = calibration.get("raw_audio")
    require(isinstance(raw, dict) and _sha(raw.get("file_sha256")) and _sha(raw.get("pcm_sha256"))
            and type(raw.get("frames")) is int and raw["frames"] > 0
            and raw.get("sample_rate") == 24000 and raw.get("channels") == 1 and raw.get("sample_width") == 2,
            "NATIVE_PROFILE_RAW_PCM_UNPROVEN")
    measured = _number(raw.get("duration_seconds"), "NATIVE_PROFILE_RAW_DURATION_INVALID")
    require(measured == raw["frames"] / 24000 and 0 < measured < 30.8
            and duration["minimum_duration_seconds"] == 30.8 and duration["maximum_duration_seconds"] == 39.2,
            "CALIBRATED_NATIVE_ORIGINAL_DURATION_FAILURE_CHANGED")
    declared = manifest.get("raw_audio") or {}
    require(declared.get("sha256") == raw["file_sha256"]
            and all(declared.get(key) == raw[key] for key in
                    ("pcm_sha256", "frames", "sample_rate", "channels", "duration_seconds"))
            and manifest.get("duration_in_existing_target_window") is False
            and archive_files.get("calibration-raw.wav", {}).get("sha256") == raw["file_sha256"]
            and archive_files.get("calibration-raw.wav", {}).get("bytes") == raw.get("bytes")
            and generator.get("output_bytes") == raw.get("bytes")
            and abs(_number(generator.get("duration_seconds"), "NATIVE_PROFILE_GENERATOR_DURATION_INVALID") - measured) <= 0.001,
            "NATIVE_PROFILE_MEASURED_AUDIO_BINDING_MISMATCH")
    require(_number(generator.get("total_seconds"), "NATIVE_PROFILE_GENERATOR_TIME_INVALID") <= 480
            and 0 < _number(manifest.get("process_budget_seconds"), "NATIVE_PROFILE_PROCESS_BUDGET_INVALID") <= 480
            and 0 < _number(manifest.get("wall_seconds"), "NATIVE_PROFILE_PROCESS_TIME_INVALID") <= 480
            and 0 < _number(manifest.get("elapsed_seconds"), "NATIVE_PROFILE_TOTAL_TIME_INVALID") <= 600,
            "NATIVE_PROFILE_CALIBRATION_BUDGET_EXCEEDED")
    from tayvoriq_spoken_claim_contract_v1 import compile_editorial_checkpoint
    original_compiled = compile_editorial_checkpoint(canonical_job, source)
    require(digest(original_compiled) == original["compiled_plan_sha256"]
            and original_compiled["before_script_sha256_by_platform"] == original["before_script_sha256_by_platform"]
            and original_compiled["after_script_sha256_by_platform"] == original["after_script_sha256_by_platform"]
            and original_compiled["variants"]["youtube_shorts"]["text_package"] == package,
            "CALIBRATED_NATIVE_ORIGINAL_COMPILED_PLAN_CHANGED")
    measured_words = len(re.findall(r"\b[\wÄÖÜäöüß'-]+\b", spoken, flags=re.UNICODE))
    measurement = proof.get("measurement")
    expected_measurement = {"spoken_word_count": measured_words, "duration_seconds": measured,
                            "words_per_minute": measured_words * 60 / measured, "planning_only": True,
                            "raw_audio_sha256": raw["file_sha256"], "spoken_text_sha256": _text_hash(spoken)}
    require(measured_words == duration["word_count"] == 80
            and isinstance(measurement, dict) and measurement == expected_measurement,
            "CALIBRATED_NATIVE_EMPIRICAL_RATE_UNBOUND")
    return {"failed_documents": failed_docs, "package": package, "input_text": spoken,
            "original_plan": original, "consumed_cpu_record": cpu, "raw_audio": raw,
            "canonical_job": canonical_job, "measurement": measurement,
            "voice_profile": copy.deepcopy(VOICE_PROFILE), "calibration_run_id": CALIBRATION_RUN}


def _request_binding(request, evidence, *, controller=None, worker=None):
    original, cpu = evidence["original_plan"], evidence["consumed_cpu_record"]
    require(isinstance(request, dict) and request.get("request_id") == original["request_id"]
            and request.get("source_context_sha256") == original["source_context_sha256"]
            and digest(request.get("source_context")) == original["source_context_sha256"]
            and _sha(request.get("contract_sha256")) and request.get("contract_sha256") == cpu.get("contract_sha256")
            and _same_id(request.get("golden_path_run_id"), FAILED_CONTROLLER)
            and _same_id(controller if controller is not None else FAILED_CONTROLLER, FAILED_CONTROLLER)
            and _same_id(worker if worker is not None else FAILED_WORKER, FAILED_WORKER)
            and request.get("status") == "DISPATCHED"
            and request.get("approval_required_before_youtube_publish") is True
            and request.get("quality_gates_weakened") is not True,
            "NATIVE_PROFILE_CURRENT_APPROVED_REQUEST_MISMATCH")
    require(request.get("quality_recovery") == request.get("editorial_recovery") == original
            and request.get("editorial_cpu_recovery") == cpu, "NATIVE_PROFILE_CONSUMED_CLAIMS_CHANGED")


@_evidence_guard
def validate_rate_measurement_inputs(proof, request, *, controller=None, worker=None):
    """Validate authentic source, lineage and measured PCM before one ASR call."""
    evidence = _calibration_inputs(proof)
    _request_binding(request, evidence, controller=controller, worker=worker)
    return copy.deepcopy(evidence)


def _corroborate_terminal_cta(proof, evidence, primary, fold):
    """Resolve only the observed terminal braucht/brauchst ASR disagreement.

    The primary facts and full-transcript gates have already passed. This separate
    unprompted measurement never replaces that report or approves the short audio.
    """
    expected = fold(evidence["package"]["editorial_spoken_text"]).split()
    observed = fold(primary["document"]["transcript"]).split()
    require(len(expected) == len(observed) and expected[:-1] == observed[:-1]
            and (expected[-1], observed[-1]) == ("brauchst", "braucht"),
            "NATIVE_PROFILE_CTA_DISAGREEMENT_NOT_SCOPED")
    record = proof.get("cta_corroboration")
    require(isinstance(record, dict) and _sha(record.get("file_sha256"))
            and isinstance(record.get("document"), dict)
            and record.get("content_sha256") == digest(record["document"]),
            "NATIVE_PROFILE_CTA_CORROBORATION_UNBOUND")
    doc = record["document"]
    require(doc.get("schema") == "tayvoriq-local-cta-corroboration-v1"
            and doc.get("request_id") == proof["request_id"]
            and doc.get("source_context_sha256") == proof["source_context_sha256"]
            and doc.get("calibration_run_id") == CALIBRATION_RUN
            and doc.get("raw_audio_sha256") == evidence["raw_audio"]["file_sha256"]
            and doc.get("audio_duration_seconds") == evidence["raw_audio"]["duration_seconds"]
            and doc.get("primary_report_content_sha256") == primary["content_sha256"]
            and doc.get("primary_report_file_sha256") == primary["file_sha256"],
            "NATIVE_PROFILE_CTA_CORROBORATION_MEDIA_MISMATCH")
    require(doc.get("asr_model") == LOCAL_CTA_MODEL and doc.get("model_revision") == LOCAL_CTA_MODEL_REVISION
            and doc.get("model_hashes") == LOCAL_CTA_MODEL_HASHES
            and doc.get("faster_whisper_version") == LOCAL_CTA_ASR_VERSION
            and doc.get("runner_sha256") == LOCAL_CTA_RUNNER_SHA256
            and doc.get("decoder") == LOCAL_CTA_DECODER
            and doc.get("runtime") == {"device": "cpu", "compute_type": "int8", "cpu_threads": 4, "num_workers": 1}
            and doc.get("expected_script_prompt_used") is False and doc.get("provider_calls") == 0
            and doc.get("offline") is True and doc.get("audio_mutated") is False
            and doc.get("planning_only") is True and doc.get("quality_approved") is False,
            "NATIVE_PROFILE_CTA_CORROBORATION_PROVENANCE_INVALID")
    segments = doc.get("segments")
    require(isinstance(segments, list) and bool(segments)
            and all(isinstance(s, dict) and isinstance(s.get("text"), str) for s in segments)
            and doc.get("transcript") == " ".join(s["text"].strip() for s in segments),
            "NATIVE_PROFILE_CTA_CORROBORATION_TRANSCRIPT_INVALID")
    # Orthography is compared separately, never written back into either report.
    # The retained local observation also has "Vergleiche deiner Nettokaltmiete";
    # only that non-factual inflection is tolerated alongside apostrophes/hyphens.
    join_letters = lambda s: re.sub(r"(?<=[A-Za-zÄÖÜäöüß])[-'’](?=[A-Za-zÄÖÜäöüß])", "", s)
    local_tokens = fold(join_letters(doc["transcript"])).split()
    input_tokens = fold(join_letters(evidence["package"]["editorial_spoken_text"])).split()
    require(len(local_tokens) == len(input_tokens) and all(
        a == b or (a, b) == ("deine", "deiner")
        and input_tokens[max(0, i - 1):i + 2] == ["vergleiche", "deine", "nettokaltmiete"]
        for i, (a, b) in enumerate(zip(input_tokens, local_tokens))),
        "NATIVE_PROFILE_CTA_CORROBORATION_OTHER_DISAGREEMENT")
    cta = fold(evidence["package"]["cta"])
    last = segments[-1]
    require(fold(doc["transcript"]).endswith(cta) and fold(last["text"]) == cta,
            "NATIVE_PROFILE_FULL_CTA_MISSING")
    duration = evidence["raw_audio"]["duration_seconds"]
    previous_end = 0.0
    for segment in segments:
        start = _number(segment.get("start"), "NATIVE_PROFILE_CTA_TIME_INVALID")
        end = _number(segment.get("end"), "NATIVE_PROFILE_CTA_TIME_INVALID")
        require(previous_end <= start < end <= duration, "NATIVE_PROFILE_CTA_TIME_INVALID")
        previous_end = end
    words = last.get("words")
    require(isinstance(words, list) and len(words) == len(cta.split())
            and all(isinstance(w, dict) and isinstance(w.get("word"), str) for w in words)
            and fold(" ".join(w["word"] for w in words)) == cta,
            "NATIVE_PROFILE_CTA_WORDS_INCOMPLETE")
    previous_end = last["start"]
    for word in words:
        start = _number(word.get("start"), "NATIVE_PROFILE_CTA_TIME_INVALID")
        end = _number(word.get("end"), "NATIVE_PROFILE_CTA_TIME_INVALID")
        probability = _number(word.get("probability"), "NATIVE_PROFILE_CTA_CONFIDENCE_INVALID")
        require(previous_end <= start < end <= last["end"], "NATIVE_PROFILE_CTA_TIME_INVALID")
        require(0.80 <= probability <= 1.0, "NATIVE_PROFILE_CTA_CONFIDENCE_INVALID")
        previous_end = end
    require(words[0]["start"] == last["start"] and words[-1]["end"] == last["end"]
            and duration - last["end"] <= 0.50, "NATIVE_PROFILE_CTA_TIME_INVALID")
    require(-0.75 <= _number(last.get("avg_logprob"), "NATIVE_PROFILE_CTA_CONFIDENCE_INVALID") <= 0.0
            and 0 <= _number(last.get("no_speech_prob"), "NATIVE_PROFILE_CTA_CONFIDENCE_INVALID") < 0.60,
            "NATIVE_PROFILE_CTA_CONFIDENCE_INVALID")
    return {"status": "CTA_CORROBORATED_BY_UNPROMPTED_LOCAL_ASR",
            "primary_report_content_sha256": primary["content_sha256"],
            "corroboration_content_sha256": record["content_sha256"],
            "observed_terminal_word": observed[-1], "corroborated_terminal_word": expected[-1],
            "planning_only": True, "quality_approved": False}


def _transcript(proof, evidence):
    from tayvoriq_spoken_claim_contract_v1 import evaluate_spoken_claims, spoken_text
    record = proof.get("transcript")
    require(isinstance(record, dict) and record.get("provider") == "groq"
            and record.get("model") == "whisper-large-v3" and record.get("prompt") == ""
            and record.get("audio_sha256") == evidence["raw_audio"]["file_sha256"]
            and _sha(record.get("file_sha256")) and isinstance(record.get("document"), dict)
            and record.get("content_sha256") == digest(record["document"]),
            "NATIVE_PROFILE_UNPROMPTED_TRANSCRIPT_UNBOUND")
    # This incident uses the retained actual provider report. Rehashing edited
    # text must never turn its disputed final word into a primary CTA pass.
    require(record["file_sha256"] == CANONICAL_RATE_ASR_FILE_SHA256
            and record["content_sha256"] == CANONICAL_RATE_ASR_CONTENT_SHA256,
            "NATIVE_PROFILE_CANONICAL_TRANSCRIPT_CHANGED")
    transcript = record["document"]
    text = transcript.get("transcript")
    require(isinstance(text, str) and bool(text.strip()) and transcript.get("passed") is True
            and transcript.get("blockers") == [] and transcript.get("provider_calls") == 1
            and 0.95 <= _number(transcript.get("similarity"), "NATIVE_PROFILE_TRANSCRIPT_SIMILARITY_INVALID") <= 1.0,
            "NATIVE_PROFILE_FULL_TRANSCRIPT_FAILED")
    require(isinstance(transcript.get("provider_response"), dict)
            and transcript["provider_response"].get("text", "").strip() == text,
            "NATIVE_PROFILE_PROVIDER_TRANSCRIPT_INCONSISTENT")
    claims = evaluate_spoken_claims(evidence["package"], text=text)
    require(claims.get("applicable") is True and claims.get("passed") is True
            and claims.get("issues") == [], "NATIVE_PROFILE_SOURCE_CLAIMS_FAILED")
    fold = lambda value: re.sub(r"[^\wäöüß]+", " ", spoken_text(value).casefold()).strip()
    resolution = None
    if not fold(text).endswith(fold(evidence["package"]["cta"])):
        resolution = _corroborate_terminal_cta(proof, evidence, record, fold)
    return {"transcript_content_sha256": digest(transcript), "spoken_claims": claims,
            "raw_audio_sha256": evidence["raw_audio"]["file_sha256"],
            "calibration_duration_seconds": evidence["raw_audio"]["duration_seconds"],
            "cta_resolution": resolution}


@_evidence_guard
def validate_rate_measurement(proof, request, *, controller=None, worker=None):
    """Planning evidence only; this recording still fails its original duration."""
    evidence = validate_rate_measurement_inputs(proof, request, controller=controller, worker=worker)
    transcript = _transcript(proof, evidence)
    return {**_summary(evidence, proof), **transcript, "verified_rate": _verified_rate(evidence, proof)}


def _verified_rate(evidence, proof):
    return {"schema": "tayvoriq-verified-native-rate-v1", "measurement_proof_sha256": digest(proof),
            "calibration_run_id": CALIBRATION_RUN, **copy.deepcopy(evidence["measurement"]),
            "voice_profile_id": PROFILE_ID, "original_duration_passed": False, "quality_approved": False}


def _compiled(evidence, proof):
    from tayvoriq_calibrated_editorial_compiler_v1 import compile_calibrated_editorial_checkpoint
    compiled = compile_calibrated_editorial_checkpoint(evidence["canonical_job"], _verified_rate(evidence, proof),
                                                      evidence["package"]["source_context"])
    original = evidence["original_plan"]
    require(compiled.get("original_compiled_plan_sha256") == original["compiled_plan_sha256"]
            and compiled.get("original_checkpoint_script_sha256_by_platform") == original["before_script_sha256_by_platform"]
            and compiled.get("before_script_sha256_by_platform") == original["after_script_sha256_by_platform"]
            and compiled.get("required_invalidations") == original["required_invalidations"]
            and compiled.get("reuse_policy") == "source_and_compatible_assets_only"
            and compiled.get("requires_fresh_media_and_audits") is True,
            "CALIBRATED_NATIVE_REVISED_COMPILER_LINEAGE_CHANGED")
    require(set(compiled.get("variants") or {}) == PLATFORMS
            and set(compiled.get("after_script_sha256_by_platform") or {}) == PLATFORMS
            and all(compiled["after_script_sha256_by_platform"][p] != original["after_script_sha256_by_platform"][p]
                    for p in PLATFORMS), "CALIBRATED_NATIVE_NEW_SCRIPT_REQUIRED")
    return compiled


def _summary(evidence, proof):
    original, cpu = evidence["original_plan"], evidence["consumed_cpu_record"]
    return {"request_id": original["request_id"], "source_context_sha256": original["source_context_sha256"],
            "failed_controller_run_id": FAILED_CONTROLLER, "failed_worker_run_id": FAILED_WORKER,
            "failed_worker_run_attempt": 1, "failed_implementation_sha": FAILED_IMPLEMENTATION,
            "failure_code": "NATIVE_VOICE_DURATION_OUTSIDE_TARGET", "calibration_run_id": CALIBRATION_RUN,
            "original_decision_key": original["decision_key"], "original_plan_content_sha256": digest(original),
            "consumed_cpu_record_content_sha256": digest(cpu),
            "checkpoint_content_sha256": original["checkpoint_content_sha256"],
            "original_compiled_plan_sha256": original["compiled_plan_sha256"],
            "original_checkpoint_script_sha256_by_platform": copy.deepcopy(original["before_script_sha256_by_platform"]),
            "previous_editorial_script_sha256_by_platform": copy.deepcopy(original["after_script_sha256_by_platform"]),
            "rate_measurement_proof_content_sha256": digest(proof),
            "preserved_claims_content_sha256": {"quality_recovery": digest(original),
                "editorial_recovery": digest(original), "editorial_cpu_recovery": digest(cpu)}}


def _verified_green(green):
    if not isinstance(green, dict) or not (
            green.get("schema") == "tayvoriq-production-green-v1"
            and green.get("implementation_repository") == STUDIO and _sha(green.get("implementation_sha"), 40)
            and green["implementation_sha"] != FAILED_IMPLEMENTATION
            and green.get("full_preflight_passed") is True and green.get("calibrated_native_delivery_verified") is True
            and green.get("calibrated_native_voice_profile") == VOICE_PROFILE
            and green.get("calibrated_native_delivery_budget") == RUNTIME_BUDGET_CONTRACT
            and green.get("calibrated_native_delivery_contract_hashes") == shared_contract_hashes()
            and green.get("quality_gates_weakened") is False and _id(green.get("verification_run_id"))):
        return None
    fields = ("schema", "implementation_repository", "implementation_sha", "full_preflight_passed",
              "calibrated_native_delivery_verified", "calibrated_native_voice_profile", "calibrated_native_delivery_budget",
              "calibrated_native_delivery_contract_hashes", "quality_gates_weakened", "verification_run_id")
    return {key: copy.deepcopy(green[key]) for key in fields}


def _core(evidence, proof, green, contract):
    compiled = _compiled(evidence, proof)
    return {"schema": SCHEMA, "repair_kind": KIND, **_summary(evidence, proof),
            "contract_sha256": contract, "next_implementation_sha": green["implementation_sha"],
            "planned_calibrated_native_deliveries": 1, "voice_profile": copy.deepcopy(VOICE_PROFILE),
            "verified_rate": _verified_rate(evidence, proof), "compiled_plan_sha256": digest(compiled),
            "calibrated_compiled_plan": compiled,
            "before_script_sha256_by_platform": copy.deepcopy(compiled["before_script_sha256_by_platform"]),
            "after_script_sha256_by_platform": copy.deepcopy(compiled["after_script_sha256_by_platform"]),
            "runtime_budget_contract": copy.deepcopy(RUNTIME_BUDGET_CONTRACT),
            "voice_reuse_allowed": False, "quality_gates_weakened": False,
            "calibrated_native_delivery_verified": True, "verified_green": copy.deepcopy(green),
            "rate_measurement_proof": copy.deepcopy(proof)}


@_evidence_guard
def build_calibrated_native_delivery(request, proof, green, *, controller, worker):
    if proof is None:
        return None
    evidence = validate_rate_measurement_inputs(proof, request, controller=controller, worker=worker)
    _transcript(proof, evidence)
    require("calibrated_native_delivery" not in request and not request.get("calibrated_native_delivery_history"),
            "CALIBRATED_NATIVE_DELIVERY_ALREADY_USED")
    ready = _verified_green(green)
    if ready is None:
        return None
    core = _core(evidence, proof, ready, request["contract_sha256"])
    return {**core, "decision_key": digest(core), "state": "RETRY_ELIGIBLE"}


def _runtime_delivery(delivery, *, controller, worker, implementation):
    require(isinstance(delivery, dict) and delivery.get("schema") == SCHEMA and delivery.get("repair_kind") == KIND,
            "NATIVE_PROFILE_DELIVERY_SCHEMA_INVALID")
    proof = delivery.get("rate_measurement_proof")
    evidence = _calibration_inputs(proof)
    _transcript(proof, evidence)
    require(delivery.get("state") == "DISPATCHED"
            and _same_id(delivery.get("controller_run_id"), controller)
            and _same_id(delivery.get("worker_run_id"), worker)
            and not _same_id(controller, FAILED_CONTROLLER) and not _same_id(worker, FAILED_WORKER)
            and not _same_id(controller, evidence["original_plan"]["controller_run_id"])
            and _sha(delivery.get("contract_sha256"))
            and delivery.get("contract_sha256") == evidence["consumed_cpu_record"].get("contract_sha256"),
            "NATIVE_PROFILE_FRESH_DURABLE_EXECUTION_REQUIRED")
    green = _verified_green(delivery.get("verified_green"))
    require(green is not None and green["implementation_sha"] == implementation,
            "NATIVE_PROFILE_VERIFIED_IMPLEMENTATION_MISMATCH")
    core = _core(evidence, proof, green, delivery["contract_sha256"])
    actual = {key: value for key, value in delivery.items() if key not in BINDING_FIELDS | {"decision_key"}}
    require(digest(actual) == digest(core) and delivery.get("decision_key") == digest(core),
            "NATIVE_PROFILE_DELIVERY_PLAN_CHANGED")
    return evidence


@_evidence_guard
def verify_runtime_delivery(original_plan, delivery, *, controller, worker, implementation):
    evidence = _runtime_delivery(delivery, controller=controller, worker=worker, implementation=implementation)
    require(original_plan == evidence["original_plan"], "NATIVE_PROFILE_RUNTIME_ORIGINAL_PLAN_CHANGED")
    compiled = delivery["calibrated_compiled_plan"]
    # This is a separate explicit plan. The historical plan stays unchanged in
    # the durable request and in the checkpoint's retained evidence.
    effective = {key: copy.deepcopy(original_plan[key]) for key in
                 ("request_id", "source_context_sha256", "topic", "target_duration", "parent_run_id",
                  "implementation_sha", "checkpoint_content_sha256", "required_invalidations", "reuse_policy")}
    effective.update(schema="tayvoriq-calibrated-editorial-runtime-plan-v1", repair_kind=KIND, planned_attempts=1,
        next_implementation_sha=implementation, decision_key=delivery["decision_key"], controller_run_id=int(controller),
        worker_run_id=int(worker), original_plan_content_sha256=digest(original_plan),
        original_decision_key=original_plan["decision_key"], original_compiled_plan_sha256=original_plan["compiled_plan_sha256"],
        compiled_plan_sha256=digest(compiled), before_script_sha256_by_platform=copy.deepcopy(compiled["before_script_sha256_by_platform"]),
        after_script_sha256_by_platform=copy.deepcopy(compiled["after_script_sha256_by_platform"]),
        calibrated_native_delivery_verified=True, voice_reuse_allowed=False, quality_gates_weakened=False)
    return effective


@_evidence_guard
def profile_for_package(delivery, package):
    """Select a profile only from the fully verified explicit delivery record."""
    require(isinstance(delivery, dict), "NATIVE_PROFILE_EXPLICIT_DELIVERY_REQUIRED")
    evidence = _runtime_delivery(delivery, controller=delivery.get("controller_run_id"),
        worker=delivery.get("worker_run_id"), implementation=delivery.get("next_implementation_sha"))
    compiled = delivery["calibrated_compiled_plan"]
    platform = package.get("platform") if isinstance(package, dict) else None
    require(platform in PLATFORMS and package == compiled["variants"][platform]["text_package"],
            "CALIBRATED_NATIVE_PACKAGE_NOT_EXACT_COMPILED_OUTPUT")
    return copy.deepcopy(VOICE_PROFILE)


@_evidence_guard
def verified_model_identity(delivery):
    """Bind the new offline native call to the model used for rate measurement."""
    require(isinstance(delivery, dict), "NATIVE_PROFILE_EXPLICIT_DELIVERY_REQUIRED")
    _runtime_delivery(delivery, controller=delivery.get("controller_run_id"),
        worker=delivery.get("worker_run_id"), implementation=delivery.get("next_implementation_sha"))
    runtime = delivery["rate_measurement_proof"]["calibration"]["files"]["diagnostic-manifest.json"]["document"]["runtime_before"]
    return {"worker_sha256": WORKER_SHA256, "package_commit": PACKAGE_COMMIT, "model_revision": MODEL_REVISION,
            "dependency_hashes": copy.deepcopy(DEPENDENCY_HASHES), "model_hashes": copy.deepcopy(MODEL_HASHES),
            "optional_model_records": copy.deepcopy(runtime.get("optional_models") or {})}
