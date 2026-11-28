"""One incident-bound repair of incomplete native speech, after a spent take.

This policy never reopens the five historical claims. The failed production
really generated audio. The separate operation grants one additional full take
per platform, comprising three native sentence blocks in the unchanged worker.
The retained offline analysis is diagnosis only; all future media gates remain
mandatory. No provider, dispatch, request write, or runtime patch occurs here.
"""
from __future__ import annotations

import copy
from functools import wraps
import hashlib
from pathlib import Path
import re

import tayvoriq_calibrated_bootstrap_continuation_v1 as bootstrap
import tayvoriq_calibrated_native_delivery_v1 as native

KIND = "NATIVE_SPEECH_COMPLETENESS_REPAIR"
SCHEMA = "tayvoriq-native-speech-completeness-repair-v1"
EXECUTION_SCHEMA = "tayvoriq-native-speech-completeness-execution-v1"
PROOF_SCHEMA = "tayvoriq-native-speech-completeness-diagnostic-proof-v1"
CLAIM_FIELD = "native_speech_completeness_repair"
NAMESPACE = "native-speech-completeness"
POLICY_VERSION = "recovery-contract-v15"
WORKER_SCHEMA = "tayvoriq-native-speech-completeness-worker-contract-v1"
PROFILE_ID = "chatterbox-v3-native-de-cfg030-three-sentence-blocks-v1"
FAILED_CONTROLLER = 46188944904
FAILED_WORKER = 46188966653
FAILED_ATTEMPT = 1
FAILED_IMPLEMENTATION = "94b24b4d894236d1abece8c58213fca1d3c16109"
FAILED_REUSABLE_WORKFLOW_PIN = "480d4dbd96153c44aea37e7053d06ee2791d02bf"
FAILED_ARTIFACT_ID = 15280788964
FAILED_ARTIFACT_DIGEST = "sha256:f20b8dcaf59447f83f0c01c823fe9bd540167b262265bf0a1ec6b8b962757424"
FAILED_RAW_SHA256 = "5c4dc2db387d9836947319aa68677d9ea6b07257b0c0abf81cbc6cc7b2305575"
FAILED_INPUT_SHA256 = "2d3d47bad0dc88649114e3d9c41d2af42a24617700ef3be80b5bec7337028182"
FAILED_PROJECTED_DELIVERY_SHA256 = "4b4ce7a666557b9c89806e128378c8b4b371eac5695ed8d024a1f32460124418"
FAILED_BOOTSTRAP_SHA256 = "a3bf9f42fabe095e0da8349896145f7606e7155763a0c21583b1ac1d7d80a812"
FAILURE_REASON = "NATIVE_DURATION_OUTSIDE_TARGET:raw_voice:30.320000:expected=30.800000..39.200000"
PROOF_PATH = "run-status/contabo/native-speech-completeness/46188944904.json"
PROOF_CONTENT_SHA256 = "75c20bf2fccde64f779ba30dadf599e7c7a60a71bb0669bba565c27c4fa8cc54"
REQUEST_ID = bootstrap.REQUEST_ID
SOURCE_SHA256 = bootstrap.SOURCE_SHA256
CONTRACT_SHA256 = bootstrap.CONTRACT_SHA256
PRESERVED_FIELDS = (*bootstrap.PRESERVED_FIELDS, bootstrap.CLAIM_FIELD)
PRESERVED_CONTENT_HASHES = {**bootstrap.PRESERVED_CONTENT_HASHES,
                          bootstrap.CLAIM_FIELD: FAILED_BOOTSTRAP_SHA256}
BINDING_FIELDS = {"state", "controller_run_id", "worker_run_id"}
RUNTIME_BUDGET_CONTRACT = copy.deepcopy(native.RUNTIME_BUDGET_CONTRACT)
VOICE_PROFILE = {**native.VOICE_PROFILE, "profile_id": PROFILE_ID, "chunk_count": 3,
    "worker_max_chars": 300, "worker_max_chunks": 3, "inter_chunk_pause_ms": 0,
    "maximum_worker_invocations": 1, "maximum_generate_calls": 3}
PACKAGE_CONTENT_HASHES = {
    "youtube_shorts": "a8e6a97f0eb8969cdd47e456c1af78956c77491fa0e51ad5285551e6fe381f75",
    "tiktok": "f1a20dfa6711f3988e1f4302ecdc59dc074b29d843d20aaf9b2e4eb2339136d9",
}
WORKER_CONTRACT_FIELDS = {"schema", "reusable_workflow_pin", "workflow_file_sha256",
                         "implementation_export_verified", "completeness_cli_verified"}
REPORT_BINDING_FIELDS = ("native_completeness_repair_kind", "native_completeness_decision_key",
    "native_completeness_repair_content_sha256", "native_completeness_execution_content_sha256",
    "parent_calibrated_delivery_content_sha256", "parent_bootstrap_continuation_content_sha256")
QUALIFICATION_CLAUSE = "Für den Vergleich deiner Wohnung zählen neben der Größe auch Ausstattung, Baujahr und Lage."
ACTION_CLAUSE = "Vergleiche deine Nettokaltmiete mit der passenden Wohnungskategorie."
METHODOLOGY_CLAUSE = "Die Stadt hat Mietverhältnisse ausgewertet und den Mietspiegel fortgeschrieben."


class NativeCompletenessError(ValueError):
    """The exact used-generation failure or its new one-use repair is unproved."""


def _guard(function):
    @wraps(function)
    def guarded(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except NativeCompletenessError:
            raise
        except (bootstrap.BootstrapContinuationError, native.CalibratedNativeDeliveryError) as error:
            raise NativeCompletenessError("NATIVE_COMPLETENESS_PARENT_INVALID:" + str(error)) from error
        except (KeyError, TypeError, AttributeError, IndexError, ValueError, RuntimeError, OverflowError) as error:
            raise NativeCompletenessError("NATIVE_COMPLETENESS_EVIDENCE_INVALID:" + type(error).__name__) from error
    return guarded


def require(condition, code):
    if not condition:
        raise NativeCompletenessError(code)


def digest(value):
    return native.digest(value)


def _sha(value, length=64):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{" + str(length) + "}", value) is not None


def _id(value):
    require(type(value) in (int, str) and re.fullmatch(r"[1-9][0-9]*", str(value)) is not None,
            "NATIVE_COMPLETENESS_EXECUTION_ID_INVALID")
    return int(value)


def completeness_contract_hashes():
    """A new separate contract; the historical six shared files stay unchanged."""
    return {Path(__file__).name: hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}


def _clean(text):
    require(isinstance(text, str), "NATIVE_COMPLETENESS_SPOKEN_TEXT_REQUIRED")
    return " ".join(text.split()).strip()


def sentence_blocks(spoken_text):
    """Reproduce b212's existing worker with max_chars=300/max_chunks=3.

    This is a conservative scope choice, not a claimed model API limit. Reject
    any plan whose worker tail-merging would violate the explicit block bound.
    """
    clean = _clean(spoken_text)
    require(bool(clean), "NATIVE_COMPLETENESS_EMPTY_SPOKEN_TEXT")
    sentences = [part.strip() for part in re.split(r"(?<=[.!?])\s+", clean) if part.strip()]
    chunks, current = [], ""
    for sentence in sentences:
        candidate = _clean(f"{current} {sentence}")
        cta_boundary = current and sentence.casefold().startswith(
            ("im nächsten teil", "folge ", "abonnier", "für den vergleich"))
        if current and (len(candidate) > 300 or cta_boundary):
            chunks.append(current)
            current = sentence
        else:
            current = candidate
    if current:
        chunks.append(current)
    while len(chunks) > 3:
        chunks[-2:] = [_clean(f"{chunks[-2]} {chunks[-1]}")]
    require(len(chunks) == 3 and all(0 < len(chunk) <= 300 for chunk in chunks)
            and " ".join(chunks) == clean, "NATIVE_COMPLETENESS_EXACT_THREE_BLOCK_PLAN_REQUIRED")
    return chunks


def package_block_plan(package):
    platform = package.get("platform") if isinstance(package, dict) else None
    require(platform in PACKAGE_CONTENT_HASHES and digest(package) == PACKAGE_CONTENT_HASHES[platform],
            "NATIVE_COMPLETENESS_ORIGINAL_PACKAGE_CHANGED")
    spoken = _clean(package["editorial_spoken_text"])
    routed = spoken
    if platform == "tiktok":
        require(spoken.count("Folge diesem Kanal ") == 1, "NATIVE_COMPLETENESS_TIKTOK_ALIAS_UNBOUND")
        routed = spoken.replace("Folge diesem Kanal ", "Folge dem Kanal ")
    chunks = sentence_blocks(routed)
    raw = lambda text: hashlib.sha256(text.encode()).hexdigest()
    return {"platform": platform, "package_content_sha256": digest(package),
        "script_sha256": package["editorial_checkpoint_contract"]["script_sha256"],
        "spoken_text_sha256": digest(spoken), "routed_spoken_text_sha256": digest(routed),
        "input_text": routed + "\n", "input_file_sha256": raw(routed + "\n"),
        "rejoined_text_sha256": raw(" ".join(chunks)), "worker_max_chars": 300,
        "worker_max_chunks": 3, "inter_chunk_pause_ms": 0,
        "chunks": [{"index": index, "text": text, "text_sha256": raw(text),
                    "character_count": len(text), "word_count": len(re.findall(r"\b[\wÄÖÜäöüß'-]+\b", text))}
                   for index, text in enumerate(chunks, 1)]}


@_guard
def evaluate_completeness_transcript(package, text):
    """Check actual complete ordered speech; uncertainty never grants a pass."""
    from tayvoriq_calibrated_editorial_compiler_v1 import (
        _contains_spoken_surface, evaluate_calibrated_spoken_claims)
    from tayvoriq_spoken_claim_contract_v1 import spoken_text
    block_plan = package_block_plan(package)
    require(isinstance(text, str), "NATIVE_COMPLETENESS_ACTUAL_TRANSCRIPT_REQUIRED")
    base = evaluate_calibrated_spoken_claims(package, text)
    issues = list(base["issues"])
    clauses = {}
    for name, clause in (("methodology", METHODOLOGY_CLAUSE), ("qualification", QUALIFICATION_CLAUSE),
                         ("practical_action", ACTION_CLAUSE)):
        present = _contains_spoken_surface(clause, text)
        negated = any(_contains_spoken_surface(prefix + " " + clause, text)
                      for prefix in ("nicht", "nie", "niemals", "keinesfalls"))
        clauses[name + "_clause_present"] = bool(present and not negated)
        if not present or negated:
            issues.append("native_completeness_" + name + "_clause_missing_or_negated")
    def ordered_surface(value):
        # Existing German number verbalization and typographic/compound breaks
        # only. Do not forgive omitted/changed/extra words or CTA inflections.
        value = str(value).replace("%", " Prozent ").replace("€", " Euro ")
        value = re.sub(r"\bm(?:²|2)\b", "Quadratmeter", value, flags=re.IGNORECASE)
        normalized = "".join(re.findall(r"\w+", spoken_text(value).casefold()))
        if package["platform"] == "tiktok":
            normalized = normalized.replace("folgediesemkanal", "folgedemkanal")
        return normalized
    expected_surface = ordered_surface(block_plan["input_text"])
    observed_surface = ordered_surface(text)
    ordered = observed_surface == expected_surface
    if not ordered:
        issues.append("native_completeness_ordered_full_utterance_mismatch")
    return {"passed": not issues, "issues": issues, "applicable": base["applicable"],
        "coverage_score": 100 if not issues else min(99, base["coverage_score"]),
        "calibrated_spoken_claims": base, **clauses, "complete_ordered_utterance": ordered,
        "expected_ordered_surface_sha256": hashlib.sha256(expected_surface.encode()).hexdigest(),
        "observed_ordered_surface_sha256": hashlib.sha256(observed_surface.encode()).hexdigest(),
        "evaluated_text_sha256": digest(text),
        "quality_gates_weakened": False}


def _parents(original_plan, parent_delivery, prior_bootstrap):
    require(digest(original_plan) == PRESERVED_CONTENT_HASHES["editorial_recovery"]
            and digest(parent_delivery) == PRESERVED_CONTENT_HASHES["calibrated_native_delivery"]
            and digest(prior_bootstrap) == FAILED_BOOTSTRAP_SHA256,
            "NATIVE_COMPLETENESS_CONSUMED_PARENT_CHANGED")
    prior = bootstrap.project_bootstrap_delivery(original_plan, parent_delivery, prior_bootstrap,
        controller=FAILED_CONTROLLER, worker=FAILED_WORKER, worker_attempt=1,
        implementation=FAILED_IMPLEMENTATION, reusable_workflow_pin=FAILED_REUSABLE_WORKFLOW_PIN)
    require(digest(prior) == FAILED_PROJECTED_DELIVERY_SHA256,
            "NATIVE_COMPLETENESS_FAILED_EXECUTION_CHANGED")
    return prior


def _request_parents(request):
    require(isinstance(request, dict) and request.get("request_id") == REQUEST_ID
            and request.get("source_context_sha256") == SOURCE_SHA256
            and digest(request.get("source_context")) == SOURCE_SHA256
            and request.get("contract_sha256") == CONTRACT_SHA256
            and request.get("approval_required_before_youtube_publish") is True
            and request.get("quality_gates_weakened") is not True,
            "NATIVE_COMPLETENESS_APPROVED_REQUEST_CHANGED")
    require(all(isinstance(request.get(name), dict) and digest(request[name]) == expected
                for name, expected in PRESERVED_CONTENT_HASHES.items()),
            "NATIVE_COMPLETENESS_PRESERVED_CLAIMS_CHANGED")
    return _parents(request["editorial_recovery"], request["calibrated_native_delivery"],
                    request[bootstrap.CLAIM_FIELD])


def _known_failure(proof):
    # The complete, reviewed envelope pins the genuine artifact plus both local
    # analyses. Duration alone, absent audio, or a rewritten diagnosis cannot
    # open this route. Top-level zero calls describes analysis, not production.
    require(isinstance(proof, dict) and digest(proof) == PROOF_CONTENT_SHA256,
            "NATIVE_COMPLETENESS_PINNED_DIAGNOSTIC_CHANGED")
    require(proof.get("schema") == PROOF_SCHEMA
            and proof.get("proof_source") == "verified-private-diagnostic-artifact-with-reviewed-local-offline-analysis"
            and proof.get("diagnostic_only") is True and proof.get("original_duration_passed") is False
            and proof.get("quality_approved") is False and proof.get("quality_gates_weakened") is False
            and proof.get("new_generation_authorized") is False and proof.get("existing_claims_mutated") is False
            and proof.get("production_state") == "FAILED"
            and proof.get("request_id") == REQUEST_ID and proof.get("source_context_sha256") == SOURCE_SHA256
            and proof.get("controller_run_id") == FAILED_CONTROLLER and proof.get("worker_run_id") == FAILED_WORKER
            and type(proof.get("worker_run_attempt")) is int and proof["worker_run_attempt"] == 1
            and proof.get("implementation_sha") == FAILED_IMPLEMENTATION,
            "NATIVE_COMPLETENESS_DIAGNOSTIC_IDENTITY_CHANGED")
    terminal, archive = proof["terminal_proof"], proof["archive"]
    require(terminal["artifact_id"] == archive["artifact_id"] == FAILED_ARTIFACT_ID
            and terminal["artifact_digest"] == archive["digest"] == FAILED_ARTIFACT_DIGEST
            and terminal["files"]["self-heal/report.json"]["document"]["reason"] == FAILURE_REASON
            and proof["lineage"]["preserved_claims_content_sha256"] == PRESERVED_CONTENT_HASHES
            and proof["lineage"]["projected_delivery_content_sha256"] == FAILED_PROJECTED_DELIVERY_SHA256,
            "NATIVE_COMPLETENESS_AUTHENTICATED_FAILURE_CHANGED")
    for record in (proof["package"], proof["generator_report"], *proof["offline_analysis"]["reports"].values()):
        require(record["content_sha256"] == digest(record["document"]) and _sha(record["file_sha256"]),
                "NATIVE_COMPLETENESS_DOCUMENT_HASH_MISMATCH")
    text = proof["input"]["text"]
    generator = proof["generator_report"]["document"]
    require(hashlib.sha256(text.encode()).hexdigest() == FAILED_INPUT_SHA256
            and proof["input"]["file_sha256"] == FAILED_INPUT_SHA256
            and len(text.encode()) == proof["input"]["bytes"] == 756
            and proof["input"]["word_count"] == 95 and proof["input"]["submitted_chunk_count"] == 1
            and proof["raw_audio"]["file_sha256"] == FAILED_RAW_SHA256
            and proof["raw_audio"]["frames"] == 727680 and proof["raw_audio"]["duration_seconds"] == 30.32
            and generator["chunk_count"] == 1 and generator["passed"] is True,
            "NATIVE_COMPLETENESS_SPENT_NATIVE_OUTPUT_UNPROVEN")
    require(proof["offline_analysis"]["origin"] == "reviewed-local-offline-analysis"
            and proof["offline_analysis"]["canonical_production_asr"] is False
            and proof["offline_analysis"]["independent_asr_model_count"] == 1
            and proof["assessment"]["classification"] == "incomplete_delivery_indicated_by_offline_asr"
            and proof["assessment"]["complete_spoken_delivery_established"] is False
            and proof["assessment"]["fixed_duration_cap_established"] is False,
            "NATIVE_COMPLETENESS_DIAGNOSIS_MISREPRESENTED")
    return {"request_id": REQUEST_ID, "source_context_sha256": SOURCE_SHA256,
        "contract_sha256": CONTRACT_SHA256, "failed_controller_run_id": FAILED_CONTROLLER,
        "failed_worker_run_id": FAILED_WORKER, "failed_worker_run_attempt": 1,
        "failed_implementation_sha": FAILED_IMPLEMENTATION,
        "failed_reusable_workflow_pin": FAILED_REUSABLE_WORKFLOW_PIN,
        "failure_code": "NATIVE_SPEECH_COMPLETENESS_DIAGNOSTIC_VERIFIED",
        "original_failure_reason": FAILURE_REASON, "original_duration_passed": False,
        "diagnostic_quality_approved": False, "diagnostic_classification": proof["assessment"]["classification"],
        "preserved_claims_content_sha256": copy.deepcopy(PRESERVED_CONTENT_HASHES),
        "failed_projected_delivery_content_sha256": FAILED_PROJECTED_DELIVERY_SHA256,
        "diagnostic_proof_path": PROOF_PATH, "diagnostic_proof_content_sha256": PROOF_CONTENT_SHA256,
        "spent_parent_generation": {"controller_run_id": FAILED_CONTROLLER, "worker_run_id": FAILED_WORKER,
            "worker_run_attempt": 1, "native_take_generated_by_platform": {"youtube_shorts": 1, "tiktok": 0},
            "youtube_raw_voice_sha256": FAILED_RAW_SHA256, "original_claim_remains_consumed": True,
            "unused_setup_budget_claimed": False}}


@_guard
def validate_completeness_failure(request, proof, *, controller, worker, worker_attempt):
    require((_id(controller), _id(worker), _id(worker_attempt)) == (FAILED_CONTROLLER, FAILED_WORKER, 1),
            "NATIVE_COMPLETENESS_CURRENT_FAILED_EXECUTION_CHANGED")
    prior = _request_parents(request)
    facts = _known_failure(proof)
    require(proof["package"]["document"] == prior["calibrated_compiled_plan"]["variants"]["youtube_shorts"]["text_package"]
            and _clean(proof["input"]["text"]) == proof["package"]["document"]["editorial_spoken_text"],
            "NATIVE_COMPLETENESS_DIAGNOSTIC_PACKAGE_UNBOUND")
    return facts


def _worker_contract(contract):
    require(isinstance(contract, dict) and set(contract) == WORKER_CONTRACT_FIELDS
            and contract.get("schema") == WORKER_SCHEMA and _sha(contract.get("reusable_workflow_pin"), 40)
            and contract["reusable_workflow_pin"] != FAILED_REUSABLE_WORKFLOW_PIN
            and _sha(contract.get("workflow_file_sha256"))
            and contract.get("implementation_export_verified") is True
            and contract.get("completeness_cli_verified") is True,
            "NATIVE_COMPLETENESS_WORKER_CONTRACT_UNVERIFIED")
    return copy.deepcopy(contract)


def _green(green):
    base = native._verified_green(green)
    if (base is None or green.get("verification_policy_version") != POLICY_VERSION
            or green.get("implementation_sha") == FAILED_IMPLEMENTATION
            or green.get("native_speech_completeness_repair_verified") is not True
            or green.get("native_speech_completeness_contract_hashes") != completeness_contract_hashes()
            or green.get("native_speech_completeness_voice_profile") != VOICE_PROFILE
            or green.get("native_speech_completeness_budget") != RUNTIME_BUDGET_CONTRACT
            or green.get("native_speech_completeness_caller_guard_verified") is not True
            or not _sha(green.get("native_speech_completeness_caller_file_sha256"))):
        return None
    fields = ("verification_policy_version", "native_speech_completeness_repair_verified",
              "native_speech_completeness_contract_hashes", "native_speech_completeness_voice_profile",
              "native_speech_completeness_budget", "native_speech_completeness_caller_guard_verified",
              "native_speech_completeness_caller_file_sha256")
    return {**base, **{key: copy.deepcopy(green[key]) for key in fields}}


def _core(parent_delivery, facts, proof, green, contract):
    require(contract["workflow_file_sha256"] == green["native_speech_completeness_caller_file_sha256"],
            "NATIVE_COMPLETENESS_TESTED_CALLER_CHANGED")
    compiled = parent_delivery["calibrated_compiled_plan"]
    return {"schema": SCHEMA, "repair_kind": KIND, **copy.deepcopy(facts),
        "next_implementation_sha": green["implementation_sha"], "planned_completeness_repairs": 1,
        "worker_run_attempt": 1, "additional_generation_authority": True,
        "new_native_take_limit_by_platform": {"youtube_shorts": 1, "tiktok": 1},
        "maximum_generate_calls_per_native_take": 3,
        "voice_profile": copy.deepcopy(VOICE_PROFILE), "runtime_budget_contract": copy.deepcopy(RUNTIME_BUDGET_CONTRACT),
        "compiled_plan_sha256": parent_delivery["compiled_plan_sha256"],
        "original_plan_content_sha256": parent_delivery["original_plan_content_sha256"],
        "checkpoint_content_sha256": parent_delivery["checkpoint_content_sha256"],
        "before_script_sha256_by_platform": copy.deepcopy(parent_delivery["before_script_sha256_by_platform"]),
        "after_script_sha256_by_platform": copy.deepcopy(parent_delivery["after_script_sha256_by_platform"]),
        "block_plan_by_platform": {platform: package_block_plan(row["text_package"])
                                   for platform, row in sorted(compiled["variants"].items())},
        "diagnostic_proof": copy.deepcopy(proof), "worker_contract": copy.deepcopy(contract),
        "reusable_workflow_pin": contract["reusable_workflow_pin"], "verified_green": copy.deepcopy(green),
        "voice_reuse_allowed": False, "quality_gates_weakened": False}


@_guard
def build_completeness_repair(request, proof, green, *, controller, worker, worker_attempt, worker_contract):
    require(isinstance(request, dict) and CLAIM_FIELD not in request and CLAIM_FIELD + "_history" not in request,
            "NATIVE_COMPLETENESS_REPAIR_ALREADY_USED")
    facts = validate_completeness_failure(request, proof, controller=controller, worker=worker,
                                          worker_attempt=worker_attempt)
    require(request.get("status") == "DISPATCHED" and _id(request.get("golden_path_run_id")) == FAILED_CONTROLLER,
            "NATIVE_COMPLETENESS_CURRENT_REQUEST_CHANGED")
    ready = _green(green)
    if ready is None or not worker_contract:
        return None
    contract = _worker_contract(worker_contract)
    core = _core(request["calibrated_native_delivery"], facts, proof, ready, contract)
    return {**core, "decision_key": digest(core), "state": "RETRY_ELIGIBLE"}


def _validated_repair(original_plan, parent_delivery, prior_bootstrap, repair, *, controller, worker,
                      implementation, reusable_workflow_pin):
    _parents(original_plan, parent_delivery, prior_bootstrap)
    require(isinstance(repair, dict) and repair.get("schema") == SCHEMA and repair.get("repair_kind") == KIND,
            "NATIVE_COMPLETENESS_REPAIR_SCHEMA_INVALID")
    actual_controller, actual_worker = _id(controller), _id(worker)
    old_ids = {FAILED_CONTROLLER, FAILED_WORKER, bootstrap.FAILED_CONTROLLER, bootstrap.FAILED_WORKER,
               native.FAILED_CONTROLLER, native.FAILED_WORKER, original_plan["controller_run_id"],
               original_plan["worker_run_id"]}
    require(repair.get("state") == "DISPATCHED" and type(repair.get("worker_run_attempt")) is int
            and repair["worker_run_attempt"] == 1 and type(repair.get("controller_run_id")) is int
            and type(repair.get("worker_run_id")) is int and repair["controller_run_id"] == actual_controller
            and repair["worker_run_id"] == actual_worker and actual_controller not in old_ids
            and actual_worker not in old_ids and actual_controller != actual_worker,
            "NATIVE_COMPLETENESS_FRESH_EXECUTION_REQUIRED")
    contract = _worker_contract(repair.get("worker_contract"))
    require(_sha(reusable_workflow_pin, 40) and reusable_workflow_pin == contract["reusable_workflow_pin"]
            == repair.get("reusable_workflow_pin"), "NATIVE_COMPLETENESS_ACTUAL_CALLER_CHANGED")
    green = _green(repair.get("verified_green"))
    require(green is not None and _sha(implementation, 40)
            and implementation == green["implementation_sha"] == repair.get("next_implementation_sha"),
            "NATIVE_COMPLETENESS_ACTUAL_IMPLEMENTATION_CHANGED")
    facts = _known_failure(repair.get("diagnostic_proof"))
    core = _core(parent_delivery, facts, repair["diagnostic_proof"], green, contract)
    actual = {key: value for key, value in repair.items() if key not in BINDING_FIELDS | {"decision_key"}}
    require(digest(actual) == digest(core) and repair.get("decision_key") == digest(core),
            "NATIVE_COMPLETENESS_REPAIR_PLAN_CHANGED")
    return core


def _projection(parent_delivery, prior_bootstrap, repair):
    return {"schema": EXECUTION_SCHEMA, "repair_kind": KIND, "request_id": REQUEST_ID,
        "source_context_sha256": SOURCE_SHA256, "contract_sha256": CONTRACT_SHA256,
        "decision_key": repair["decision_key"], "state": "DISPATCHED",
        "controller_run_id": repair["controller_run_id"], "worker_run_id": repair["worker_run_id"],
        "worker_run_attempt": 1, "next_implementation_sha": repair["next_implementation_sha"],
        "original_plan_content_sha256": repair["original_plan_content_sha256"],
        "original_calibrated_delivery": copy.deepcopy(parent_delivery),
        "prior_bootstrap_continuation": copy.deepcopy(prior_bootstrap),
        CLAIM_FIELD: copy.deepcopy(repair), "voice_profile": copy.deepcopy(VOICE_PROFILE),
        "runtime_budget_contract": copy.deepcopy(RUNTIME_BUDGET_CONTRACT),
        "block_plan_by_platform": copy.deepcopy(repair["block_plan_by_platform"]),
        "calibrated_compiled_plan": copy.deepcopy(parent_delivery["calibrated_compiled_plan"]),
        "compiled_plan_sha256": parent_delivery["compiled_plan_sha256"],
        "verified_rate": copy.deepcopy(parent_delivery["verified_rate"]),
        "native_speech_completeness_repair_verified": True, "voice_reuse_allowed": False,
        "quality_gates_weakened": False}


@_guard
def verify_runtime_completeness(original_plan, parent_delivery, repair, *, controller, worker,
                                implementation, reusable_workflow_pin, bootstrap_continuation):
    """Create a distinct execution view; never mutate or relabel the old claims."""
    _validated_repair(original_plan, parent_delivery, bootstrap_continuation, repair, controller=controller,
        worker=worker, implementation=implementation, reusable_workflow_pin=reusable_workflow_pin)
    execution = _projection(parent_delivery, bootstrap_continuation, repair)
    effective = {key: copy.deepcopy(original_plan[key]) for key in
        ("request_id", "source_context_sha256", "topic", "target_duration", "parent_run_id", "implementation_sha",
         "checkpoint_content_sha256", "required_invalidations", "reuse_policy")}
    effective.update(schema="tayvoriq-native-completeness-runtime-plan-v1", repair_kind=KIND,
        planned_attempts=1, next_implementation_sha=implementation, decision_key=repair["decision_key"],
        controller_run_id=int(controller), worker_run_id=int(worker),
        original_plan_content_sha256=digest(original_plan), original_decision_key=original_plan["decision_key"],
        original_compiled_plan_sha256=original_plan["compiled_plan_sha256"],
        compiled_plan_sha256=parent_delivery["compiled_plan_sha256"],
        before_script_sha256_by_platform=copy.deepcopy(parent_delivery["before_script_sha256_by_platform"]),
        after_script_sha256_by_platform=copy.deepcopy(parent_delivery["after_script_sha256_by_platform"]),
        calibrated_native_delivery_verified=True, native_speech_completeness_repair_verified=True,
        voice_reuse_allowed=False, quality_gates_weakened=False)
    binding = {"native_completeness_repair_kind": KIND, "native_completeness_decision_key": repair["decision_key"],
        "native_completeness_repair_content_sha256": digest(repair),
        "native_completeness_execution_content_sha256": digest(execution),
        "parent_calibrated_delivery_content_sha256": bootstrap.PARENT_SHA256,
        "parent_bootstrap_continuation_content_sha256": FAILED_BOOTSTRAP_SHA256}
    return {"effective_plan": effective, "projected_delivery": execution, "repair_binding": binding}


def _execution(execution):
    require(isinstance(execution, dict) and execution.get("schema") == EXECUTION_SCHEMA
            and execution.get("repair_kind") == KIND, "NATIVE_COMPLETENESS_EXPLICIT_EXECUTION_REQUIRED")
    parent = execution["original_calibrated_delivery"]
    evidence = bootstrap._parent(
        parent["rate_measurement_proof"]["failed_execution"]["files"]["control-plane/editorial-repair-plan.json"]["document"],
        parent)
    repair, prior_bootstrap = execution[CLAIM_FIELD], execution["prior_bootstrap_continuation"]
    _validated_repair(evidence["original_plan"], parent, prior_bootstrap, repair,
        controller=execution.get("controller_run_id"), worker=execution.get("worker_run_id"),
        implementation=execution.get("next_implementation_sha"), reusable_workflow_pin=repair.get("reusable_workflow_pin"))
    require(digest(execution) == digest(_projection(parent, prior_bootstrap, repair)),
            "NATIVE_COMPLETENESS_EXECUTION_VIEW_CHANGED")
    return parent, repair


@_guard
def profile_for_package(execution, package):
    parent, repair = _execution(execution)
    platform = package.get("platform") if isinstance(package, dict) else None
    require(platform in native.PLATFORMS
            and package == parent["calibrated_compiled_plan"]["variants"][platform]["text_package"]
            and package_block_plan(package) == repair["block_plan_by_platform"][platform],
            "NATIVE_COMPLETENESS_PACKAGE_OR_BLOCKS_CHANGED")
    return copy.deepcopy(VOICE_PROFILE)


@_guard
def verified_model_identity(execution):
    parent, _ = _execution(execution)
    # Same exact worker/package/model/weights/reference; only admitted block scope
    # changes. The worker hash is never rewritten to bless a different binary.
    return native.verified_model_identity(parent)
