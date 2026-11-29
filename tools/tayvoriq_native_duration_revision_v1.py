"""Append-only duration revision after independently proved full native speech.

No provider calls, model downloads, request writes, or dispatches. Admission and
runtime re-evaluate the unchanged independent transcript with the pinned original
completeness evaluator. The old claims, physical checkpoint and native profile
remain bound; one new separate claim permits one full take per platform only.
"""
from __future__ import annotations

import copy
from functools import wraps
import hashlib
import math
from pathlib import Path
import re

import tayvoriq_calibrated_native_delivery_v1 as native
import tayvoriq_native_completeness_repair_v1 as completeness
import tayvoriq_native_duration_revision_plan_v1 as compiler

KIND = "NATIVE_DURATION_REVISION"
SCHEMA = "tayvoriq-native-duration-revision-authority-v1"
EXECUTION_SCHEMA = "tayvoriq-native-duration-revision-execution-v1"
CLAIM_FIELD = "native_duration_revision"
NAMESPACE = "native-duration-revision"
POLICY_VERSION = "recovery-contract-v16"
WORKER_SCHEMA = "tayvoriq-native-duration-revision-worker-contract-v1"
PRESERVED_FIELDS = (*completeness.PRESERVED_FIELDS, completeness.CLAIM_FIELD)
BINDING_FIELDS = {"state", "controller_run_id", "worker_run_id"}
VOICE_PROFILE = copy.deepcopy(completeness.VOICE_PROFILE)
RUNTIME_BUDGET_CONTRACT = copy.deepcopy(completeness.RUNTIME_BUDGET_CONTRACT)
EVALUATOR_SHA256 = "46e882a106d19ce4e716b3e597d7cdc2b20c0932b3cebc941212ec5a7c80ac1c"
CORROBORATION_IDENTITY = ("request_id", "source_context_sha256", "controller_run_id", "worker_run_id",
    "worker_run_attempt", "artifact_id", "artifact_digest", "raw_audio_sha256", "input_sha256",
    "implementation_sha", "decision_key", "operation_version", "parent_diagnostic_key",
    "parent_diagnostic_result_sha256")
REPORT_BINDING_FIELDS = ("native_duration_revision_kind", "native_duration_revision_decision_key",
    "native_duration_revision_content_sha256", "native_duration_revision_execution_content_sha256",
    "parent_calibrated_delivery_content_sha256", "parent_bootstrap_continuation_content_sha256",
    "parent_completeness_repair_content_sha256")
digest = compiler.digest
sentence_blocks = completeness.sentence_blocks


class NativeDurationRevisionError(ValueError):
    pass


def require(condition, code):
    if not condition:
        raise NativeDurationRevisionError(code)


def _guard(function):
    @wraps(function)
    def guarded(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except NativeDurationRevisionError:
            raise
        except (ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError) as error:
            raise NativeDurationRevisionError("NATIVE_DURATION_REVISION_EVIDENCE_INVALID:" + type(error).__name__) from error
    return guarded


def _sha(value, length=64):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{" + str(length) + "}", value) is not None


def _id(value):
    require(type(value) in (int, str) and re.fullmatch(r"[1-9][0-9]*", str(value)) is not None,
            "NATIVE_DURATION_REVISION_EXECUTION_ID_INVALID")
    return int(value)


def revision_contract_hashes():
    return {name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest() for name in
        (Path(__file__).name, "tayvoriq_native_duration_revision_plan_v1.py", "tayvoriq_native_audio_adjudication_v1.py")}


def _parents(original_plan, parent_delivery, prior_bootstrap, prior_completeness):
    require(prior_completeness.get("state") == "DISPATCHED", "NATIVE_DURATION_REVISION_SPENT_PARENT_REQUIRED")
    verified = completeness.verify_runtime_completeness(original_plan, parent_delivery, prior_completeness,
        controller=prior_completeness["controller_run_id"], worker=prior_completeness["worker_run_id"],
        implementation=prior_completeness["next_implementation_sha"],
        reusable_workflow_pin=prior_completeness["reusable_workflow_pin"], bootstrap_continuation=prior_bootstrap)
    return verified["projected_delivery"]


def _parent_packages(request):
    original = request["editorial_recovery"]
    parent = request["calibrated_native_delivery"]
    bootstrap = request["calibrated_native_bootstrap_continuation"]
    prior = request[completeness.CLAIM_FIELD]
    execution = _parents(original, parent, bootstrap, prior)
    require(all(digest(request[name]) == expected for name, expected in prior["preserved_claims_content_sha256"].items()
                if name in request), "NATIVE_DURATION_REVISION_OLD_REQUEST_CLAIM_CHANGED")
    packages = {platform: row["text_package"] for platform, row in parent["calibrated_compiled_plan"]["variants"].items()}
    require(set(packages) == compiler.PLATFORMS and request["request_id"] == prior["request_id"]
        and request["source_context_sha256"] == prior["source_context_sha256"] == digest(request["source_context"])
        and request["contract_sha256"] == prior["contract_sha256"]
        and request.get("approval_required_before_youtube_publish") is True
        and request.get("quality_gates_weakened") is not True,
        "NATIVE_DURATION_REVISION_REQUEST_CHANGED")
    require(all(package["source_context"] == request["source_context"] for package in packages.values()),
            "NATIVE_DURATION_REVISION_SOURCE_CHANGED")
    return packages, execution


def _verify_groq_complete(request, proof):
    """Authenticate the complete observation, never turn a diagnostic flag into rate authority."""
    require(isinstance(proof, dict) and set(proof) ==
        {"job", "result", "parent_diagnostic_result", "failure_receipt"},
        "NATIVE_DURATION_REVISION_COMPLETE_PROOF_REQUIRED")
    packages, execution = _parent_packages(request)
    job, result, local, receipt = (proof[k] for k in ("job", "result", "parent_diagnostic_result", "failure_receipt"))
    require(hashlib.sha256(Path(completeness.__file__).read_bytes()).hexdigest() == EVALUATOR_SHA256,
            "NATIVE_DURATION_REVISION_ORIGINAL_EVALUATOR_CHANGED")
    require(job.get("schema") == "tayvoriq-native-voice-corroboration-job-v1"
        and job.get("operation_version") == "retained-native-groq-v1"
        and job.get("decision_key") == digest({k: job[k] for k in CORROBORATION_IDENTITY if k != "decision_key"})
        and job.get("state") == "PENDING" and job.get("maximum_provider_calls") == 1
        and type(job["maximum_provider_calls"]) is int
        and all(job.get(k) is False for k in ("quality_approved", "audio_mutated", "quality_gates_weakened"))
        and job.get("diagnostic_only") is True and type(job.get("voice_generation_calls")) is int
        and job["voice_generation_calls"] == 0, "NATIVE_DURATION_REVISION_CORROBORATION_JOB_CHANGED")
    local_core = {key: job[key] for key in CORROBORATION_IDENTITY
                  if key not in {"decision_key", "parent_diagnostic_key", "parent_diagnostic_result_sha256"}}
    local_core["operation_version"] = "retained-native-offline-v1"
    require(job["parent_diagnostic_key"] == digest(local_core)
        and digest(local) == job["parent_diagnostic_result_sha256"]
        and local.get("decision_key") == job["parent_diagnostic_key"]
        and local.get("schema") == "tayvoriq-native-voice-diagnostic-result-v1"
        and local.get("status") == "COMPLETED" and local.get("diagnostic_only") is True
        and local.get("voice_generation_calls") == 0
        and all(local.get(k) is False for k in ("quality_approved", "audio_mutated", "quality_gates_weakened"))
        and (local.get("utterance_completeness") or {}).get("status") == "UNVERIFIED"
        and all(local.get(key) == value for key, value in local_core.items()),
        "NATIVE_DURATION_REVISION_LOCAL_PARENT_CHANGED")
    prior = request[completeness.CLAIM_FIELD]
    require(all(job[key] == prior[key] for key in ("request_id", "source_context_sha256", "controller_run_id",
                "worker_run_id", "worker_run_attempt")) and job["implementation_sha"] == prior["next_implementation_sha"]
        and _id(job["worker_run_attempt"]) == 1 and _id(job["artifact_id"])
        and re.fullmatch(r"sha256:[a-f0-9]{64}", str(job["artifact_digest"]))
        and all(_sha(job[k]) for k in ("raw_audio_sha256", "input_sha256")),
        "NATIVE_DURATION_REVISION_ORIGINAL_PRODUCTION_UNBOUND")
    require(result.get("schema") == "tayvoriq-native-voice-corroboration-result-v1"
        and all(type(result.get(k)) is type(job[k]) and result[k] == job[k] for k in CORROBORATION_IDENTITY)
        and result.get("status") == "COMPLETED" and result.get("diagnostic_only") is True
        and type(result.get("voice_generation_calls")) is int and result["voice_generation_calls"] == 0
        and type(result.get("actual_provider_calls")) is int and result["actual_provider_calls"] == 1
        and type(result.get("maximum_provider_calls")) is int and result["maximum_provider_calls"] == 1
        and all(result.get(k) is False for k in ("quality_approved", "audio_mutated", "quality_gates_weakened"))
        and _id(result["executor_run_id"]) and _id(result["executor_run_attempt"]) == 1,
        "NATIVE_DURATION_REVISION_INDEPENDENT_RESULT_CHANGED")
    evidence, utterance, raw = (result.get(k) or {} for k in ("transcript_evidence", "utterance_completeness", "raw_audio"))
    text, response = evidence.get("transcript"), evidence.get("raw_provider_response")
    expected = {"schema": "tayvoriq-native-groq-asr-v1", "provider": "groq", "model": "whisper-large-v3",
        "language": "de", "temperature": 0, "response_format": "verbose_json", "provider_calls": 1,
        "http_status": 200, "raw_audio_sha256": job["raw_audio_sha256"], "input_sha256": job["input_sha256"]}
    require(all(evidence.get(k) == v for k, v in expected.items())
        and evidence.get("whole_recording") is True and evidence.get("audio_mutated") is False
        and evidence.get("expected_script_prompt_used") is False and isinstance(text, str) and text.strip()
        and evidence.get("transcript_sha256") == compiler.sha256(text)
        and isinstance(response, dict) and response.get("text") == text
        and evidence.get("raw_provider_response_sha256") == digest(response),
        "NATIVE_DURATION_REVISION_INDEPENDENT_TRANSCRIPT_UNBOUND")
    require(result.get("evaluator") == {"module": "tayvoriq_native_completeness_repair_v1.py",
        "implementation_sha": job["implementation_sha"], "module_sha256": EVALUATOR_SHA256},
        "NATIVE_DURATION_REVISION_INDEPENDENT_EVALUATOR_UNBOUND")
    matches = [(p, package) for p, package in packages.items()
               if completeness.package_block_plan(package)["input_file_sha256"] == job["input_sha256"]]
    require(len(matches) == 1, "NATIVE_DURATION_REVISION_EXACT_TEXT_PARENT_REQUIRED")
    platform, package = matches[0]
    evaluation = completeness.evaluate_completeness_transcript(package, text)
    require(utterance.get("status") == "COMPLETE" and utterance.get("diagnostic_only") is True
        and all(utterance.get(k) is False for k in ("quality_approved", "rate_recalibration_allowed", "quality_gates_weakened"))
        and all(utterance.get(k) == job[k] for k in ("raw_audio_sha256", "input_sha256", "source_context_sha256"))
        and digest(utterance.get("evaluation")) == digest(evaluation)
        and evaluation.get("passed") is True and evaluation.get("complete_ordered_utterance") is True,
        "NATIVE_DURATION_REVISION_COMPLETE_ORDERED_UTTERANCE_REQUIRED")
    return _verified_observation_inputs(request, job, result, local, receipt, packages, execution,
        package, platform, evidence, raw, asr_model="whisper-large-v3")


def _verified_observation_inputs(request, job, result, local, receipt, packages, execution,
                                 package, platform, evidence, raw, *, asr_model, verification_extra=None):
    prior = request[completeness.CLAIM_FIELD]
    text = evidence["transcript"]
    require(all(type(raw.get(k)) is int and raw[k] > 0 for k in ("frames", "sample_rate", "channels"))
        and raw["channels"] == 1 and type(raw.get("duration_seconds")) in (float, int)
        and math.isfinite(raw["duration_seconds"]) and 0 < raw["duration_seconds"] <= 65
        and abs(raw["duration_seconds"] - raw["frames"] / raw["sample_rate"]) < 1e-6,
        "NATIVE_DURATION_REVISION_MEASURED_DURATION_UNPROVEN")
    require(all((local.get("raw_audio") or {}).get(k) == raw[k]
                for k in ("frames", "sample_rate", "channels", "duration_seconds")),
            "NATIVE_DURATION_REVISION_RETAINED_MEDIA_METADATA_CHANGED")
    require(receipt.get("schema") == "tayvoriq-rejected-native-voice-diagnostic-v1"
        and receipt.get("production_state") == "FAILED" and receipt.get("quality_approved") is False
        and receipt.get("quality_gates_weakened") is False and receipt.get("platform") == platform
        and all(str(receipt.get(k)) == str(job[k]) for k in ("request_id", "source_context_sha256",
            "controller_run_id", "worker_run_id", "worker_run_attempt", "implementation_sha"))
        and receipt.get("editorial_checkpoint_contract") == package["editorial_checkpoint_contract"]
        and receipt.get("native_completeness_repair_content_sha256") == digest(prior)
        and receipt.get("native_completeness_execution_content_sha256") == digest(execution)
        and receipt["files"]["voice_chatterbox_raw.wav"]["sha256"] == job["raw_audio_sha256"]
        and receipt["files"]["voice_chatterbox_input.txt"]["sha256"] == job["input_sha256"]
        and all(receipt["raw_audio"][k] == raw[k] for k in ("frames", "sample_rate", "channels"))
        and receipt["raw_audio"].get("sample_width_bytes") == 2
        and abs(receipt["raw_audio"]["measured_seconds"] - raw["duration_seconds"]) < 1e-6,
        "NATIVE_DURATION_REVISION_RETAINED_RECEIPT_CHANGED")
    generated = receipt.get("generator_report") or {}
    expected_blocks = [row["text"] for row in completeness.package_block_plan(package)["chunks"]]
    require(generated.get("provider") == "chatterbox_multilingual" and generated.get("passed") is True
        and generated.get("model_version") == VOICE_PROFILE["model_version"]
        and generated.get("requested_model_version") == VOICE_PROFILE["model_version"]
        and generated.get("model_version_fallback") is False and generated.get("language_id") == VOICE_PROFILE["language_id"]
        and generated.get("cfg_weight") == VOICE_PROFILE["cfg_weight"]
        and generated.get("exaggeration") == VOICE_PROFILE["exaggeration"]
        and generated.get("reference_audio_used") is True and generated.get("chunk_count") == 3
        and generated.get("chunks") == expected_blocks and generated.get("sample_rate") == raw["sample_rate"]
        and generated.get("duration_seconds") == raw["duration_seconds"]
        and receipt.get("duration_contract") == package["editorial_duration_contract"]
        and (receipt.get("error") or {}).get("code") == "NATIVE_DURATION_OUTSIDE_TARGET",
        "NATIVE_DURATION_REVISION_MEASURED_NATIVE_PROFILE_CHANGED")
    # This derived view is not the provider response; that response remains
    # intact in complete_proof with its independently checked content hash.
    asr = {**copy.deepcopy(evidence), "asr_model": asr_model,
           "audio_duration_seconds": raw["duration_seconds"]}
    bindings = {"request_id": request["request_id"], "source_context_sha256": request["source_context_sha256"],
        "raw_audio_sha256": job["raw_audio_sha256"], "input_sha256": job["input_sha256"],
        "script_sha256": compiler.sha256(package["script"]),
        "spoken_text_sha256": compiler.sha256(package["editorial_spoken_text"]),
        **{k: receipt[k] for k in ("controller_run_id", "worker_run_id", "worker_run_attempt", "implementation_sha")}}
    verification = {"schema": compiler.VERIFICATION_SCHEMA, "status": "VERIFIED_COMPLETE", **bindings,
        "verifier_sha256": EVALUATOR_SHA256, "report_content_sha256": digest(asr),
        "transcript_sha256": compiler.sha256(text), "complete_ordered_utterance": True,
        "source_claims_passed": True, "tail_present": True, "quality_approved": False,
        "independent_job_sha256": digest(job), "independent_result_sha256": digest(result),
        **copy.deepcopy(verification_extra or {})}
    speech = package["editorial_spoken_text"]
    if platform == "tiktok":
        speech = speech.replace("Folge diesem Kanal", "Folge dem Kanal")
    require(compiler.surface(text) == compiler.surface(speech), "NATIVE_DURATION_REVISION_COMPLETE_SURFACE_CHANGED")
    words = len(re.findall(r"\b[\wÄÖÜäöüß'-]+\b", speech))
    measured = raw["frames"] / raw["sample_rate"]
    rate = {**bindings, "verification_content_sha256": digest(verification), "report_content_sha256": digest(asr),
        "spoken_word_count": words, "duration_seconds": measured, "frames": raw["frames"], "sample_rate": raw["sample_rate"],
        "words_per_minute": words * 60 / measured, "planning_only": True, "quality_approved": False,
        "original_duration_passed": False}
    bounds = compiler.duration_plan(package["target_duration"], speech, estimated_wpm=rate["words_per_minute"])
    require(not bounds["minimum_duration_seconds"] <= measured <= bounds["maximum_duration_seconds"],
            "NATIVE_DURATION_REVISION_DURATION_DEFECT_REQUIRED")
    return {"parent_packages": packages, "measured_platform": platform, "asr_report": asr,
            "verification": verification, "rate": rate, "receipt": receipt}


def _verify_adjudicated_complete(request, proof):
    import tayvoriq_native_audio_adjudication_v1 as adjudication
    require(isinstance(proof, dict) and set(proof) == {"job", "result", "parent_diagnostic_result",
        "parent_corroboration_result", "failure_receipt"}, "NATIVE_DURATION_REVISION_ADJUDICATION_PROOF_REQUIRED")
    packages, execution = _parent_packages(request)
    job, result = proof["job"], proof["result"]
    summary = adjudication.summarize_result(job, result, request=request,
        parent_diagnostic_result=proof["parent_diagnostic_result"],
        parent_corroboration_result=proof["parent_corroboration_result"])
    require(summary.get("status") == "COMPLETED" and summary.get("voice_completeness_state") == "COMPLETE",
            "NATIVE_DURATION_REVISION_COMPLETE_ORDERED_ADJUDICATION_REQUIRED")
    matches = [(platform, package) for platform, package in packages.items()
        if completeness.package_block_plan(package)["input_file_sha256"] == job["input_sha256"]]
    require(len(matches) == 1, "NATIVE_DURATION_REVISION_EXACT_TEXT_PARENT_REQUIRED")
    platform, package = matches[0]
    utterance = result["utterance_completeness"]
    extra = {"verification_operation": adjudication.OPERATION_VERSION,
        "adjudication_contract_sha256": adjudication.contract_sha256(),
        "evaluation_view": "canonical_orthography", "requested_asr_model": adjudication.MODEL,
        "resolved_asr_model": result["transcript_evidence"]["resolved_model"],
        "raw_evaluation_sha256": digest(utterance["raw_evaluation"]),
        "canonical_evaluation_sha256": digest(utterance["canonical_evaluation"]),
        "normalization_sha256": digest(utterance["normalization"])}
    return _verified_observation_inputs(request, job, result, proof["parent_diagnostic_result"],
        proof["failure_receipt"], packages, execution, package, platform, result["transcript_evidence"],
        result["raw_audio"], asr_model=adjudication.MODEL, verification_extra=extra)


def _verify_complete(request, proof):
    job = proof.get("job") if isinstance(proof, dict) else None
    if isinstance(job, dict) and job.get("operation_version") == "retained-native-gemini-v1":
        return _verify_adjudicated_complete(request, proof)
    return _verify_groq_complete(request, proof)


@_guard
def verified_complete_inputs(request, complete_proof):
    return copy.deepcopy(_verify_complete(request, complete_proof))


def _checked_plan(request, proof, plan, *, runtime=False):
    inputs = _verify_complete(request, proof)
    proposed = {p: row["text_package"] for p, row in plan["variants"].items()}
    recompiled = compiler._compile_verified_revision(request, inputs["parent_packages"], inputs["receipt"],
        inputs["asr_report"], inputs["verification"], proposed, inputs["rate"])
    if runtime:
        # Admission authenticated the complete request. Runtime receives its
        # immutable parent records separately, without duplicating the request.
        for key in ("parent_request_sha256", "parent_claims_sha256"):
            recompiled[key] = copy.deepcopy(plan[key])
        recompiled["decision_key"] = digest({k: v for k, v in recompiled.items() if k != "decision_key"})
    require(recompiled == plan, "NATIVE_DURATION_REVISION_COMPILED_PLAN_CHANGED")
    return inputs


def _green(green):
    base = native._verified_green(green)
    fields = ("verification_policy_version", "native_duration_revision_verified",
        "native_duration_revision_contract_hashes", "native_duration_revision_voice_profile",
        "native_duration_revision_budget", "native_duration_revision_caller_guard_verified",
        "native_duration_revision_caller_file_sha256")
    if (base is None or green.get("verification_policy_version") != POLICY_VERSION
        or green.get("native_duration_revision_verified") is not True
        or green.get("native_duration_revision_contract_hashes") != revision_contract_hashes()
        or green.get("native_duration_revision_voice_profile") != VOICE_PROFILE
        or green.get("native_duration_revision_budget") != RUNTIME_BUDGET_CONTRACT
        or green.get("native_duration_revision_caller_guard_verified") is not True
        or not _sha(green.get("native_duration_revision_caller_file_sha256"))):
        return None
    return {**base, **{k: copy.deepcopy(green[k]) for k in fields}}


def _worker_contract(value):
    require(isinstance(value, dict) and set(value) == {"schema", "reusable_workflow_pin", "workflow_file_sha256",
        "implementation_export_verified", "duration_revision_cli_verified"}
        and value.get("schema") == WORKER_SCHEMA and _sha(value.get("reusable_workflow_pin"), 40)
        and _sha(value.get("workflow_file_sha256")) and value.get("implementation_export_verified") is True
        and value.get("duration_revision_cli_verified") is True, "NATIVE_DURATION_REVISION_CALLER_UNVERIFIED")
    return copy.deepcopy(value)



def proposal_path(controller):
    return "run-status/contabo/native-duration-revision/" + str(_id(controller)) + ".json"


def _proposal_document(proof, plan):
    return {"complete_proof": copy.deepcopy(proof), "revision_plan": copy.deepcopy(plan)}


@_guard
def build_proposal(request, complete_proof, revision_plan):
    """Return a private-only proposal document. This is not a public claim."""
    _checked_plan(request, complete_proof, revision_plan)
    return _proposal_document(complete_proof, revision_plan)



@_guard
def compile_proposal(request, complete_proof, proposed_packages):
    """Compile caller-proposed packages only after independently proved speech.

    Caller-supplied text must pass the compiler's exact source-derived reductions.
    No writes, execution claim, provider call or request mutation occurs here.
    """
    inputs = _verify_complete(request, complete_proof)
    plan = compiler._compile_verified_revision(request, inputs["parent_packages"], inputs["receipt"],
        inputs["asr_report"], inputs["verification"], proposed_packages, inputs["rate"])
    return _proposal_document(complete_proof, plan)


def _proposal_inputs(proposal):
    proof, plan = proposal["complete_proof"], proposal["revision_plan"]
    require(proposal == _proposal_document(proof, plan), "NATIVE_DURATION_REVISION_PRIVATE_PROPOSAL_CHANGED")
    return proof, plan


def _core(request, proof, plan, ready, contract, *, preserved=None):
    require(contract["workflow_file_sha256"] == ready["native_duration_revision_caller_file_sha256"],
            "NATIVE_DURATION_REVISION_TESTED_CALLER_CHANGED")
    original, parent = request["editorial_recovery"], request["calibrated_native_delivery"]
    return {"schema": SCHEMA, "repair_kind": KIND, "request_id": request["request_id"],
        "source_context_sha256": request["source_context_sha256"], "contract_sha256": request["contract_sha256"],
        "failed_controller_run_id": proof["job"]["controller_run_id"],
        "failed_worker_run_id": proof["job"]["worker_run_id"],
        "failed_worker_run_attempt": proof["job"]["worker_run_attempt"],
        "failed_implementation_sha": proof["job"]["implementation_sha"],
        "next_implementation_sha": ready["implementation_sha"], "planned_duration_revisions": 1,
        "worker_run_attempt": 1, "additional_generation_authority": True,
        "new_native_take_limit_by_platform": {p: 1 for p in sorted(compiler.PLATFORMS)},
        "maximum_generate_calls_per_native_take": 3, "voice_profile": copy.deepcopy(VOICE_PROFILE),
        "runtime_budget_contract": copy.deepcopy(RUNTIME_BUDGET_CONTRACT),
        "original_plan_content_sha256": digest(original), "checkpoint_content_sha256": original["checkpoint_content_sha256"],
        "physical_before_script_sha256_by_platform": copy.deepcopy(original["before_script_sha256_by_platform"]),
        "text_parent_script_sha256_by_platform": copy.deepcopy(parent["after_script_sha256_by_platform"]),
        "after_script_sha256_by_platform": {p: compiler.sha256(row["text_package"]["script"]) for p, row in plan["variants"].items()},
        "preserved_claims_sha256": preserved or {k: digest(request[k]) for k in PRESERVED_FIELDS},
        "proposal_reference": {"repository": native.STUDIO, "path": proposal_path(proof["job"]["controller_run_id"]),
            "payload_content_sha256": digest(_proposal_document(proof, plan))},
        "complete_proof_content_sha256": digest(proof), "complete_result_content_sha256": digest(proof["result"]),
        "verified_complete_summary": {"status": "COMPLETE", "complete_ordered_utterance": True,
            "verification_operation": proof["job"]["operation_version"],
            "asr_model": plan["asr_report"]["asr_model"],
            "resolved_asr_model": plan["asr_report"].get("resolved_model", plan["asr_report"]["asr_model"]),
            "evaluation_view": plan["complete_utterance_verification"].get("evaluation_view", "original"),
            "raw_audio_sha256": proof["job"]["raw_audio_sha256"], "input_sha256": proof["job"]["input_sha256"],
            "duration_seconds": plan["verified_planning_rate"]["duration_seconds"],
            "spoken_word_count": plan["verified_planning_rate"]["spoken_word_count"],
            "words_per_minute": plan["verified_planning_rate"]["words_per_minute"], "quality_approved": False},
        "compiled_plan_sha256": digest(plan), "worker_contract": contract,
        "reusable_workflow_pin": contract["reusable_workflow_pin"], "verified_green": ready,
        "voice_reuse_allowed": False, "quality_gates_weakened": False}


@_guard
def build_revision(request, complete_proof, compact_plan, green, *, controller, worker, worker_attempt, worker_contract):
    require(CLAIM_FIELD not in request and CLAIM_FIELD + "_history" not in request,
            "NATIVE_DURATION_REVISION_ALREADY_USED")
    require(all(isinstance(request.get(k), dict) for k in PRESERVED_FIELDS),
            "NATIVE_DURATION_REVISION_ALL_PARENT_CLAIMS_REQUIRED")
    _checked_plan(request, complete_proof, compact_plan)
    job = complete_proof["job"]
    require((_id(controller), _id(worker), _id(worker_attempt)) ==
        (_id(job["controller_run_id"]), _id(job["worker_run_id"]), 1)
        and request.get("status") == "DISPATCHED" and _id(request.get("golden_path_run_id")) == _id(controller),
        "NATIVE_DURATION_REVISION_CURRENT_FAILED_EXECUTION_CHANGED")
    ready = _green(green)
    if ready is None or not worker_contract:
        return None
    contract = _worker_contract(worker_contract)
    require(ready["implementation_sha"] != job["implementation_sha"], "NATIVE_DURATION_REVISION_FRESH_IMPLEMENTATION_REQUIRED")
    core = _core(request, complete_proof, compact_plan, ready, contract)
    return {**core, "decision_key": digest(core), "state": "RETRY_ELIGIBLE"}


def _runtime_request(original, parent, bootstrap, prior):
    packages = parent["calibrated_compiled_plan"]["variants"]
    source = next(iter(packages.values()))["text_package"]["source_context"]
    return {"request_id": prior["request_id"], "source_context_sha256": prior["source_context_sha256"],
        "source_context": source, "contract_sha256": prior["contract_sha256"],
        "approval_required_before_youtube_publish": True, "quality_gates_weakened": False,
        "editorial_recovery": original, "calibrated_native_delivery": parent,
        "calibrated_native_bootstrap_continuation": bootstrap, completeness.CLAIM_FIELD: prior}


def _validated_revision(original, parent, bootstrap, prior, revision, *, controller, worker, implementation, reusable_workflow_pin, proposal):
    require(revision.get("schema") == SCHEMA and revision.get("repair_kind") == KIND
        and revision.get("state") == "DISPATCHED" and type(revision.get("worker_run_attempt")) is int
        and revision["worker_run_attempt"] == 1 and type(revision.get("controller_run_id")) is int
        and type(revision.get("worker_run_id")) is int
        and revision["controller_run_id"] == _id(controller) and revision["worker_run_id"] == _id(worker),
        "NATIVE_DURATION_REVISION_EXPLICIT_FRESH_EXECUTION_REQUIRED")
    request = _runtime_request(original, parent, bootstrap, prior)
    old_ids = {_id(value[key]) for value in (original, parent, bootstrap, prior) for key in ("controller_run_id", "worker_run_id")}
    require(_id(controller) not in old_ids and _id(worker) not in old_ids and _id(controller) != _id(worker),
            "NATIVE_DURATION_REVISION_SPENT_EXECUTION_REUSED")
    hashes = revision.get("preserved_claims_sha256") or {}
    expected_hashes = {**prior["preserved_claims_content_sha256"], completeness.CLAIM_FIELD: digest(prior)}
    require(hashes == expected_hashes and set(hashes) == set(PRESERVED_FIELDS)
        and all(_sha(value) for value in hashes.values())
        and all(digest(value) == hashes[key] for key, value in request.items() if key in PRESERVED_FIELDS),
        "NATIVE_DURATION_REVISION_PRESERVED_CLAIM_CHANGED")
    proof, plan = _proposal_inputs(proposal)
    require(revision.get("proposal_reference") == {"repository": native.STUDIO,
        "path": proposal_path(prior["controller_run_id"]), "payload_content_sha256": digest(proposal)}
        and revision.get("complete_proof_content_sha256") == digest(proof)
        and revision.get("compiled_plan_sha256") == digest(plan),
        "NATIVE_DURATION_REVISION_PRIVATE_PROPOSAL_UNBOUND")
    _checked_plan(request, proof, plan, runtime=True)
    ready, contract = _green(revision.get("verified_green")), _worker_contract(revision.get("worker_contract"))
    require(ready is not None and _sha(implementation, 40)
        and implementation == ready["implementation_sha"] == revision["next_implementation_sha"]
        and implementation != prior["next_implementation_sha"]
        and reusable_workflow_pin == contract["reusable_workflow_pin"] == revision["reusable_workflow_pin"],
        "NATIVE_DURATION_REVISION_IMPLEMENTATION_OR_CALLER_CHANGED")
    core = _core(request, proof, plan, ready, contract, preserved=hashes)
    require(revision["decision_key"] == digest(core)
        and {k: v for k, v in revision.items() if k not in BINDING_FIELDS | {"decision_key"}} == core,
        "NATIVE_DURATION_REVISION_AUTHORITY_CHANGED")
    return request


def _projection(original, parent, bootstrap, prior, revision, proposal):
    return {"schema": EXECUTION_SCHEMA, "repair_kind": KIND, "request_id": revision["request_id"],
        "source_context_sha256": revision["source_context_sha256"], "contract_sha256": revision["contract_sha256"],
        "state": "DISPATCHED", "decision_key": revision["decision_key"],
        "controller_run_id": revision["controller_run_id"], "worker_run_id": revision["worker_run_id"],
        "worker_run_attempt": 1, "next_implementation_sha": revision["next_implementation_sha"],
        "original_editorial_plan": copy.deepcopy(original), "original_calibrated_delivery": copy.deepcopy(parent),
        "prior_bootstrap_continuation": copy.deepcopy(bootstrap), "prior_completeness_repair": copy.deepcopy(prior),
        CLAIM_FIELD: copy.deepcopy(revision), "native_duration_revision_proposal": copy.deepcopy(proposal),
        "revision_plan": copy.deepcopy(proposal["revision_plan"]),
        "calibrated_compiled_plan": copy.deepcopy(proposal["revision_plan"]),
        "voice_profile": copy.deepcopy(VOICE_PROFILE), "runtime_budget_contract": copy.deepcopy(RUNTIME_BUDGET_CONTRACT),
        "native_duration_revision_verified": True, "voice_reuse_allowed": False, "quality_gates_weakened": False}


@_guard
def verify_runtime_revision(original_plan, parent_delivery, prior_bootstrap, prior_completeness, revision,
                            *, controller, worker, implementation, reusable_workflow_pin, proposal):
    _validated_revision(original_plan, parent_delivery, prior_bootstrap, prior_completeness, revision,
        controller=controller, worker=worker, implementation=implementation, reusable_workflow_pin=reusable_workflow_pin, proposal=proposal)
    execution = _projection(original_plan, parent_delivery, prior_bootstrap, prior_completeness, revision, proposal)
    effective = {k: copy.deepcopy(original_plan[k]) for k in ("request_id", "source_context_sha256", "topic",
        "target_duration", "parent_run_id", "implementation_sha", "checkpoint_content_sha256", "required_invalidations", "reuse_policy")}
    effective.update(schema="tayvoriq-native-duration-revision-runtime-plan-v1", repair_kind=KIND, planned_attempts=1,
        next_implementation_sha=implementation, decision_key=revision["decision_key"], controller_run_id=int(controller),
        worker_run_id=int(worker), original_plan_content_sha256=digest(original_plan),
        original_decision_key=original_plan["decision_key"], original_compiled_plan_sha256=original_plan["compiled_plan_sha256"],
        compiled_plan_sha256=revision["compiled_plan_sha256"],
        before_script_sha256_by_platform=copy.deepcopy(revision["text_parent_script_sha256_by_platform"]),
        after_script_sha256_by_platform=copy.deepcopy(revision["after_script_sha256_by_platform"]),
        physical_before_script_sha256_by_platform=copy.deepcopy(revision["physical_before_script_sha256_by_platform"]),
        native_duration_revision_verified=True, voice_reuse_allowed=False, quality_gates_weakened=False)
    binding = {"native_duration_revision_kind": KIND, "native_duration_revision_decision_key": revision["decision_key"],
        "native_duration_revision_content_sha256": digest(revision),
        "native_duration_revision_execution_content_sha256": digest(execution),
        "parent_calibrated_delivery_content_sha256": digest(parent_delivery),
        "parent_bootstrap_continuation_content_sha256": digest(prior_bootstrap),
        "parent_completeness_repair_content_sha256": digest(prior_completeness)}
    return {"effective_plan": effective, "projected_delivery": execution, "repair_binding": binding}


def _execution(execution):
    require(isinstance(execution, dict) and execution.get("schema") == EXECUTION_SCHEMA
        and execution.get("repair_kind") == KIND, "NATIVE_DURATION_REVISION_EXPLICIT_EXECUTION_REQUIRED")
    original, parent, bootstrap, prior, revision = (execution[k] for k in ("original_editorial_plan",
        "original_calibrated_delivery", "prior_bootstrap_continuation", "prior_completeness_repair", CLAIM_FIELD))
    _validated_revision(original, parent, bootstrap, prior, revision, controller=execution["controller_run_id"],
        worker=execution["worker_run_id"], implementation=execution["next_implementation_sha"],
        reusable_workflow_pin=revision["reusable_workflow_pin"], proposal=execution["native_duration_revision_proposal"])
    require(execution == _projection(original, parent, bootstrap, prior, revision, execution["native_duration_revision_proposal"]),
            "NATIVE_DURATION_REVISION_EXECUTION_CHANGED")
    return parent, revision


@_guard
def profile_for_package(execution, package):
    _, revision = _execution(execution)
    compiler.validate_revision_package(package, execution["revision_plan"])
    return copy.deepcopy(VOICE_PROFILE)


@_guard
def verified_model_identity(execution):
    parent, _ = _execution(execution)
    return native.verified_model_identity(parent)
