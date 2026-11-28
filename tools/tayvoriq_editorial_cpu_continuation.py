"""One verified CPU continuation of an already fixed native editorial plan.

No dispatch, provider call, request mutation or checkpoint rebinding occurs here.
The trusted private transport verifies the diagnostic ZIP's raw digest and file
hashes; this module verifies every normalized document and its cross-bindings.
The controller must atomically persist one returned plan in editorial_cpu_recovery
before dispatch, and the runtime must receive that exact current request record.
"""
from __future__ import annotations

import copy
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re

KIND = "EDITORIAL_CPU_TECHNICAL_CONTINUATION"
SCHEMA = "tayvoriq-editorial-cpu-continuation-v1"
PROOF_SCHEMA = "tayvoriq-editorial-cpu-stop-proof-v1"
FAILURE_CODE = "NATIVE_VOICE_CPU_BUDGET_EXHAUSTED"
EDITORIAL_KIND = "EDITORIAL_CHECKPOINT_REPAIR"
STUDIO = "mojo72549-arch/shorts-agent-studio"
FILES = ("control-plane/production-manifest.json", "recovery-checkpoint-meta.json",
         "control-plane/editorial-repair-plan.json", "self-heal/report.json",
         "control-plane/contabo-result.json")
SHARED_FILES = ("tayvoriq_spoken_claim_contract_v1.py", "tayvoriq_editorial_duration_v1.py",
                "tayvoriq_editorial_retention_v1.py", "tayvoriq_editorial_cpu_continuation.py")
PLATFORMS = {"youtube_shorts", "tiktok"}
RUNTIME_BUDGET_CONTRACT = {"worker_timeout_seconds": 360, "maximum_takes": 2,
                           "voice_phase_budget_seconds": 720, "combined_voice_budget_seconds": 1440,
                           "controller_budget_seconds": 2160, "final_stage_reserve_seconds": 720}
BUDGET = RUNTIME_BUDGET_CONTRACT
EXHAUSTED_REASON = "POST_AUDIO_QUALITY_GATE_BLOCKED:pre-render-voice-synthesis-exhausted"
BINDING_FIELDS = {"state", "controller_run_id", "worker_run_id"}


class CpuContinuationError(ValueError):
    """An invalid or already consumed exact technical continuation."""


def require(condition, code):
    if not condition:
        raise CpuContinuationError(code)


def digest(value):
    try:
        raw = json.dumps(value, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False).encode()
    except (TypeError, ValueError) as error:
        raise CpuContinuationError("CPU_EVIDENCE_NOT_CANONICAL_JSON") from error
    return hashlib.sha256(raw).hexdigest()


def shared_contract_hashes():
    """The four provider-free modules must be identical in both repositories."""
    return {name: hashlib.sha256((Path(__file__).parent / name).read_bytes()).hexdigest()
            for name in SHARED_FILES}


def _sha(value, size=64):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{" + str(size) + "}", value) is not None


def _id(value):
    return type(value) in (int, str) and re.fullmatch(r"[1-9][0-9]*", str(value)) is not None


def _same_id(value, expected):
    return _id(value) and _id(expected) and str(value) == str(expected)


def _timeout_events(console, report):
    require(isinstance(console, dict) and isinstance(console.get("text"), str),
            "CPU_CONSOLE_EVIDENCE_MISSING")
    text = console["text"]
    require(len(text.encode()) <= 1024 * 1024
            and hashlib.sha256(text.encode()).hexdigest() == console.get("file_sha256"),
            "CPU_CONSOLE_HASH_MISMATCH")
    events, terminal = [], []
    for line in text.splitlines():
        try:
            item = json.loads(line)
        except (ValueError, TypeError):
            continue
        if not isinstance(item, dict):
            continue
        if "pre_render_voice_attempt" in item:
            take = item["pre_render_voice_attempt"]
            require(isinstance(take, dict) and item.get("quality_gates_weakened") is False
                    and take.get("stage") == "synthesis"
                    and take.get("reason") == "Chatterbox exceeded its 240-second budget"
                    and type(take.get("attempt")) is int, "CPU_TIMEOUT_EVENT_INVALID")
            events.append({"attempt": take["attempt"], "timeout_seconds": 240})
        if item.get("repair_kind") == EDITORIAL_KIND and item.get("schema_version") == 2:
            terminal.append(item)
    expected = [{"attempt": n, "timeout_seconds": 240} for n in (1, 2, 3)]
    require(events == expected, "CPU_EXACT_THREE_TIMEOUTS_UNPROVEN")
    require(terminal == [report], "CPU_CONSOLE_TERMINAL_REPORT_MISMATCH")
    return events


def _verified_documents(proof, *, controller, worker, worker_attempt):
    require(all(_id(v) for v in (controller, worker, worker_attempt)), "CPU_EXECUTION_ID_INVALID")
    require(_same_id(worker_attempt, 1), "CPU_UNAUTHORIZED_ORIGINAL_WORKER_ATTEMPT")
    require(isinstance(proof, dict) and proof.get("schema") == PROOF_SCHEMA
            and proof.get("proof_source") == "verified-diagnostic-artifact"
            and proof.get("quality_gates_weakened") is False, "CPU_STOP_PROOF_SCHEMA_INVALID")
    require(_same_id(proof.get("controller_run_id"), controller)
            and _same_id(proof.get("worker_run_id"), worker)
            and _same_id(proof.get("run_attempt"), worker_attempt), "CPU_STOP_PROOF_EXECUTION_MISMATCH")
    require(_same_id(proof.get("worker_run_attempt"), worker_attempt)
            and proof.get("worker_status") == "completed" and proof.get("worker_conclusion") == "failure"
            and proof.get("worker_workflow") == ".github/workflows/tayvoriq-contabo-produce.yml"
            and proof.get("worker_head_branch") == "main", "CPU_FAILED_WORKER_API_PROOF_INVALID")
    try:
        stopped = datetime.fromisoformat(str(proof.get("stopped_at") or "").replace("Z", "+00:00"))
    except ValueError as error:
        raise CpuContinuationError("CPU_FAILED_WORKER_STOP_TIME_INVALID") from error
    require(stopped.tzinfo is not None, "CPU_FAILED_WORKER_STOP_TIME_INVALID")
    require(_id(proof.get("artifact_id")) and isinstance(proof.get("artifact_digest"), str)
            and re.fullmatch(r"sha256:[a-f0-9]{64}", proof["artifact_digest"]),
            "CPU_DIAGNOSTIC_ARTIFACT_UNBOUND")
    records = proof.get("files")
    require(isinstance(records, dict) and set(records) == set(FILES), "CPU_REQUIRED_DOCUMENTS_MISSING")
    docs = {}
    for name in FILES:
        record = records[name]
        require(isinstance(record, dict) and isinstance(record.get("document"), dict)
                and _sha(record.get("file_sha256")), "CPU_DOCUMENT_INVALID:" + name)
        require(record.get("content_sha256") == digest(record["document"]),
                "CPU_DOCUMENT_HASH_MISMATCH:" + name)
        docs[name] = record["document"]
    manifest, checkpoint, original, report, result = (docs[name] for name in FILES)
    rid, source = proof.get("request_id"), proof.get("source_context_sha256")
    implementation = proof.get("implementation_sha")
    require(isinstance(rid, str) and re.fullmatch(r"[A-Za-z0-9_-]{4,80}", rid)
            and _sha(source) and _sha(implementation, 40), "CPU_REQUEST_IDENTITY_INVALID")
    require(manifest.get("source_request_id") == rid and manifest.get("source_context_sha256") == source
            and _same_id(manifest.get("run_id"), controller)
            and _same_id(manifest.get("execution_run_id"), worker)
            and _same_id(manifest.get("run_attempt"), worker_attempt)
            and manifest.get("implementation_sha") == implementation
            and manifest.get("implementation_ref") == implementation
            and manifest.get("implementation_binding") == "production-green-immutable-sha"
            and manifest.get("execution_backend") == "contabo_private_runner"
            and manifest.get("autocodefix_overlay_applied") is False
            and manifest.get("autocodefix_patch_sha256") is None
            and manifest.get("quality_gates_weakened") is False,
            "CPU_FAILED_MANIFEST_BINDING_MISMATCH")
    require(original.get("repair_kind") == EDITORIAL_KIND and type(original.get("planned_attempts")) is int
            and original.get("planned_attempts") == 1
            and original.get("editorial_checkpoint_repair_verified") is True
            and original.get("quality_gates_weakened") is False
            and original.get("voice_reuse_allowed") is False
            and original.get("request_id") == rid and original.get("source_context_sha256") == source
            and _same_id(original.get("controller_run_id"), controller)
            and original.get("next_implementation_sha") == implementation
            and _sha(original.get("decision_key")) and _sha(original.get("compiled_plan_sha256"))
            and _sha(original.get("checkpoint_content_sha256")), "CPU_ORIGINAL_EDITORIAL_PLAN_INVALID")
    for field in ("before_script_sha256_by_platform", "after_script_sha256_by_platform"):
        hashes = original.get(field)
        require(isinstance(hashes, dict) and set(hashes) == PLATFORMS
                and all(_sha(value) for value in hashes.values()), "CPU_ORIGINAL_SCRIPT_HASHES_INVALID")
    require(all(original["before_script_sha256_by_platform"][p] != original["after_script_sha256_by_platform"][p]
                for p in PLATFORMS), "CPU_ORIGINAL_EDITORIAL_PLAN_UNCHANGED_SCRIPT")
    require(checkpoint.get("source_request_id") == rid and checkpoint.get("source_context_sha256") == source
            and _same_id(checkpoint.get("run_id"), original.get("parent_run_id"))
            and not _same_id(checkpoint.get("run_id"), controller)
            and _id(checkpoint.get("run_attempt"))
            and checkpoint.get("implementation_sha") == original.get("implementation_sha")
            and _sha(checkpoint.get("implementation_sha"), 40)
            and checkpoint.get("quality_gates_weakened") is False
            and digest(checkpoint) == original["checkpoint_content_sha256"],
            "CPU_ORIGINAL_CHECKPOINT_LINEAGE_MISMATCH")
    hashes = checkpoint.get("files_sha256")
    needed = ("job.json", "source_context.resume.json", "short_youtube.mp4", "short_tiktok.mp4",
              *(f"{p}/{name}.json" for p in sorted(PLATFORMS) for name in ("text_package", "audio_report")))
    require(isinstance(hashes, dict) and all(_sha(hashes.get(name)) for name in needed),
            "CPU_ORIGINAL_CHECKPOINT_FILES_UNBOUND")
    require(report.get("schema_version") == 2 and _same_id(report.get("run_id"), controller)
            and report.get("request_id") == rid and report.get("source_context_sha256") == source
            and report.get("state") == "PUBLISHABLE_OUTPUT_RETRY_REQUIRED"
            and report.get("repair_kind") == EDITORIAL_KIND and type(report.get("attempt_count")) is int
            and report.get("attempt_count") == 1
            and report.get("reason") == EXHAUSTED_REASON
            and report.get("original_checkpoint_preserved") is True
            and all(report.get(key) is False for key in
                    ("render_reused", "voice_reused", "full_pipeline_restarted", "quality_gates_weakened")),
            "CPU_NATIVE_FAILURE_REPORT_INVALID")
    require(result.get("schema") == "tayvoriq-contabo-result-v1"
            and _same_id(result.get("run_id"), controller)
            and _same_id(result.get("run_attempt"), worker_attempt)
            and result.get("request_id") == rid and result.get("source_context_sha256") == source
            and result.get("quality_passed") is False and result.get("quality_gates_weakened") is False,
            "CPU_FAILED_RESULT_BINDING_MISMATCH")
    events = _timeout_events(proof.get("console_evidence"), report)
    require(proof.get("timed_out_takes") == events, "CPU_DECLARED_TIMEOUTS_MISMATCH")
    return docs


def validate_cpu_stop_proof(request, proof, *, controller, worker, worker_attempt):
    """Authenticate the current failed run and its unchanged older parent plan."""
    docs = _verified_documents(proof, controller=controller, worker=worker, worker_attempt=worker_attempt)
    original = docs[FILES[2]]
    require(isinstance(request, dict) and request.get("request_id") == proof["request_id"]
            and request.get("source_context_sha256") == proof["source_context_sha256"]
            and isinstance(request.get("source_context"), dict)
            and digest(request["source_context"]) == proof["source_context_sha256"]
            and _sha(request.get("contract_sha256"))
            and _same_id(request.get("golden_path_run_id"), controller)
            and request.get("status") == "DISPATCHED"
            and request.get("approval_required_before_youtube_publish") is True,
            "CPU_CURRENT_APPROVED_REQUEST_MISMATCH")
    require(digest(request.get("quality_recovery")) == digest(original)
            and digest(request.get("editorial_recovery")) == digest(original),
            "CPU_CANONICAL_ORIGINAL_PLAN_CHANGED")
    return _summary(proof, docs)


def _summary(proof, docs):
    original = docs[FILES[2]]
    return {"request_id": proof["request_id"], "source_context_sha256": proof["source_context_sha256"],
            "failure_code": FAILURE_CODE, "failed_controller_run_id": int(proof["controller_run_id"]),
            "failed_worker_run_id": int(proof["worker_run_id"]), "failed_worker_run_attempt": int(proof["run_attempt"]),
            "failed_implementation_sha": proof["implementation_sha"],
            "original_decision_key": original["decision_key"], "original_plan_content_sha256": digest(original),
            "checkpoint_content_sha256": original["checkpoint_content_sha256"],
            "compiled_plan_sha256": original["compiled_plan_sha256"],
            "before_script_sha256_by_platform": copy.deepcopy(original["before_script_sha256_by_platform"]),
            "after_script_sha256_by_platform": copy.deepcopy(original["after_script_sha256_by_platform"]),
            "stop_proof_content_sha256": digest(proof),
            "file_content_sha256": {name: digest(docs[name]) for name in FILES}}


def _verified_green(green, failed_implementation):
    if not isinstance(green, dict):
        return None
    if not (green.get("schema") == "tayvoriq-production-green-v1"
            and green.get("implementation_repository") == STUDIO
            and _sha(green.get("implementation_sha"), 40)
            and green["implementation_sha"] != failed_implementation
            and green.get("full_preflight_passed") is True
            and green.get("editorial_checkpoint_repair_verified") is True
            and green.get("editorial_cpu_budget_verified") is True
            and green.get("editorial_cpu_budget_contract") == RUNTIME_BUDGET_CONTRACT
            and green.get("quality_gates_weakened") is False
            and green.get("editorial_contract_hashes") == shared_contract_hashes()
            and _id(green.get("verification_run_id"))):
        return None
    keys = ("schema", "implementation_repository", "implementation_sha", "full_preflight_passed",
            "editorial_checkpoint_repair_verified", "editorial_cpu_budget_verified", "quality_gates_weakened",
            "editorial_contract_hashes", "editorial_cpu_budget_contract", "verification_run_id")
    return {key: copy.deepcopy(green[key]) for key in keys}


def _core(summary, proof, green, contract):
    return {"schema": SCHEMA, "repair_kind": KIND, **copy.deepcopy(summary),
            "contract_sha256": contract, "next_implementation_sha": green["implementation_sha"],
            "planned_technical_continuations": 1, "voice_reuse_allowed": False,
            "quality_gates_weakened": False, "editorial_cpu_budget_verified": True,
            "runtime_budget_contract": dict(BUDGET), "verified_green": copy.deepcopy(green),
            "stop_proof": copy.deepcopy(proof)}


def build_cpu_continuation(request, proof, green, *, controller, worker, worker_attempt):
    """Return one proposal; unready code returns None, invalid proof fails closed."""
    if proof is None:
        return None
    verified = validate_cpu_stop_proof(request, proof, controller=controller, worker=worker,
                                       worker_attempt=worker_attempt)
    require("editorial_cpu_recovery" not in request
            and not request.get("editorial_cpu_recovery_history"), "CPU_TECHNICAL_CONTINUATION_ALREADY_USED")
    ready = _verified_green(green, verified["failed_implementation_sha"])
    if ready is None:
        return None
    plan = _core(verified, proof, ready, request["contract_sha256"])
    return {**plan, "decision_key": digest(plan), "state": "RETRY_ELIGIBLE"}


def verify_runtime_continuation(original_plan, continuation, *, controller, implementation):
    """Return a new plan with only its implementation changed by exact proof.

    The current canonical request must equal continuation before the caller writes
    the runtime file. A separate exclusive runtime claim must be consumed before
    providers; the original editorial claim is retained. This verifier neither
    edits that claim nor changes the original plan's parent/controller identity.
    """
    require(isinstance(continuation, dict) and continuation.get("schema") == SCHEMA
            and continuation.get("repair_kind") == KIND, "CPU_CONTINUATION_SCHEMA_INVALID")
    proof = continuation.get("stop_proof")
    docs = _verified_documents(proof, controller=continuation.get("failed_controller_run_id"),
        worker=continuation.get("failed_worker_run_id"), worker_attempt=continuation.get("failed_worker_run_attempt"))
    require(isinstance(original_plan, dict) and digest(original_plan) == digest(docs[FILES[2]]),
            "CPU_RUNTIME_ORIGINAL_PLAN_CHANGED")
    require(continuation.get("state") == "DISPATCHED"
            and _same_id(continuation.get("controller_run_id"), controller)
            and not _same_id(controller, continuation.get("failed_controller_run_id"))
            and _id(continuation.get("worker_run_id"))
            and not _same_id(continuation["worker_run_id"], continuation.get("failed_worker_run_id")),
            "CPU_RUNTIME_DURABLE_EXECUTION_BINDING_MISSING")
    require(_sha(continuation.get("contract_sha256")), "CPU_RUNTIME_CONTRACT_HASH_INVALID")
    ready = _verified_green(continuation.get("verified_green"), proof["implementation_sha"])
    require(ready is not None and ready["implementation_sha"] == implementation,
            "CPU_RUNTIME_VERIFIED_IMPLEMENTATION_MISMATCH")
    expected = _core(_summary(proof, docs), proof, ready, continuation["contract_sha256"])
    actual = {key: value for key, value in continuation.items() if key not in BINDING_FIELDS | {"decision_key"}}
    require(digest(actual) == digest(expected) and continuation.get("decision_key") == digest(expected),
            "CPU_RUNTIME_CONTINUATION_PLAN_CHANGED")
    effective = copy.deepcopy(original_plan)
    effective["next_implementation_sha"] = implementation
    return effective
