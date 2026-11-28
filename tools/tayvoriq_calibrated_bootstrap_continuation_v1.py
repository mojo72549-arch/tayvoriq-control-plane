"""One explicit child for the authenticated, zero-generation bootstrap incident.

The original calibrated claim remains consumed. This incident-specific policy
accepts only the retained three-document terminal proof for 46184954716 /
46184987193. Its known implementation guard failed before synthesis. No generic
media failure, changed report, or second bootstrap child can open this route.

The six historical shared contracts remain unchanged. A separate promoted
bootstrap contract authorizes a fresh execution namespace and a projection of
the same media work onto the independently verified new workflow/runtime.
"""
from __future__ import annotations

import copy
from functools import wraps
import hashlib
from pathlib import Path
import re

import tayvoriq_calibrated_native_delivery_v1 as native

KIND = "CALIBRATED_NATIVE_BOOTSTRAP_CONTINUATION"
SCHEMA = "tayvoriq-calibrated-native-bootstrap-continuation-v1"
CLAIM_FIELD = "calibrated_native_bootstrap_continuation"
PARENT_FIELD = "calibrated_native_delivery"
PRESERVED_FIELDS = (*native.CLAIM_FIELDS, PARENT_FIELD)
NAMESPACE = "calibrated-bootstrap"
WORKER_SCHEMA = "tayvoriq-calibrated-bootstrap-worker-contract-v1"
POLICY_VERSION = "recovery-contract-v14"
FAILED_CONTROLLER = 46184954716
FAILED_WORKER = 46184987193
FAILED_ATTEMPT = 1
FAILED_IMPLEMENTATION = "4eb101a0c6268a841efee10867b633a0626d2cf0"
FAILED_REUSABLE_WORKFLOW_PIN = "025f9628f66efb29de0375361745d0a8ec74cb81"
FAILED_ARTIFACT_ID = 15279635439
FAILED_ARTIFACT_DIGEST = "sha256:5d54cbca571254130ba4b9b3b6976df0d269dd342dd83e6801c35d0a8afbe36d"
FAILURE_CODE = "NATIVE_PROFILE_ACTUAL_EXECUTION_CHANGED"
REQUEST_ID = "telegram-3888-trend-2"
SOURCE_SHA256 = "7011313a93db6bdb4eb62561eb6f0b6090b330ad11722aa6c120b0d86c49dbf4"
CONTRACT_SHA256 = "345ea8597080d0fd93716255bd1446beb899052b2507aaa7bd5f302c7882cd4c"
PARENT_SHA256 = "f326469bfc20f6a4c14e2ff3cd4be525fd04b2661f984ca7c1e37c280a0cb623"
PARENT_DECISION_KEY = "321a1f25fcb5183ef708b48c6b1cbc5cbccd856c7271c96b7ec44e6254564ae8"
PRESERVED_CONTENT_HASHES = {
    "quality_recovery": "dfbf43e6d23861d4e2c164245a736465b13334cbb4a6d8b7bbe4dc040df942b4",
    "editorial_recovery": "dfbf43e6d23861d4e2c164245a736465b13334cbb4a6d8b7bbe4dc040df942b4",
    "editorial_cpu_recovery": "fbea8fbeb36e699d08916b3048facea1afedfcce633b6ab41f1c99974edba19c",
    PARENT_FIELD: PARENT_SHA256,
}
FILE_HASHES = {
    "control-plane/production-manifest.json": (
        "2c9a969d0e33ed34d5a4d849989b275a5bfca0f53af20e36d4ee966a7ccb8d5f",
        "1b8df728fde099b7a80007df7a7d672f666d75c3a46f5b235862b4639f30c485"),
    "self-heal/report.json": (
        "e63e571a80aa96a3ecef0542f8ffd58f501cee6e4dca90b65070bff170f835b0",
        "c20ba235eb80c3965510afaaf76c62287e1156372868571f2da89d7fba1870cf"),
    "control-plane/contabo-result.json": (
        "16c3c5d0d732fc47a328a596708718faa942bb57f4c1f9f5bf44b7316e183c11",
        "72779e75e64aae84d152ba7058a4e6251dae73807916fd7402775d958ff3e1c3"),
}
EVIDENCE_FIELDS = {"schema", "proof_source", "controller_run_id", "worker_run_id", "run_attempt",
    "request_id", "source_context_sha256", "quality_gates_weakened", "implementation_sha",
    "artifact_id", "artifact_digest", "worker", "files"}
WORKER_FIELDS = {"id", "run_attempt", "status", "conclusion", "head_branch", "path", "updated_at"}
WORKER_CONTRACT_FIELDS = {"schema", "reusable_workflow_pin", "workflow_file_sha256",
    "implementation_export_verified", "bootstrap_cli_verified"}
BINDING_FIELDS = {"state", "controller_run_id", "worker_run_id"}
REPORT_BINDING_FIELDS = ("bootstrap_continuation_kind", "bootstrap_decision_key",
    "bootstrap_continuation_content_sha256", "parent_calibrated_delivery_content_sha256")


class BootstrapContinuationError(ValueError):
    """The unique bootstrap continuation is unproved, changed, or already used."""


def _guard(function):
    @wraps(function)
    def guarded(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except BootstrapContinuationError:
            raise
        except native.CalibratedNativeDeliveryError as error:
            raise BootstrapContinuationError("BOOTSTRAP_PARENT_CONTRACT_INVALID:" + str(error)) from error
        except (KeyError, TypeError, AttributeError, IndexError, ValueError, RuntimeError, OverflowError) as error:
            raise BootstrapContinuationError("BOOTSTRAP_EVIDENCE_INVALID:" + type(error).__name__) from error
    return guarded


def require(condition, code):
    if not condition:
        raise BootstrapContinuationError(code)


def digest(value):
    return native.digest(value)


def _sha(value, length=64):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{" + str(length) + "}", value) is not None


def _id(value):
    require(type(value) in (int, str) and re.fullmatch(r"[1-9][0-9]*", str(value)) is not None,
        "BOOTSTRAP_EXECUTION_ID_INVALID")
    return int(value)


def bootstrap_contract_hashes():
    """A separate contract; never extend or rewrite the historical SHARED_FILES."""
    return {Path(__file__).name: hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}


def _parent(original_plan, parent_delivery):
    require(isinstance(parent_delivery, dict) and digest(parent_delivery) == PARENT_SHA256
        and parent_delivery.get("decision_key") == PARENT_DECISION_KEY,
        "BOOTSTRAP_CONSUMED_PARENT_CHANGED")
    require(isinstance(original_plan, dict)
        and digest(original_plan) == PRESERVED_CONTENT_HASHES["editorial_recovery"],
        "BOOTSTRAP_ORIGINAL_PLAN_CHANGED")
    evidence = native._runtime_delivery(parent_delivery, controller=FAILED_CONTROLLER,
        worker=FAILED_WORKER, implementation=FAILED_IMPLEMENTATION)
    require(original_plan == evidence["original_plan"], "BOOTSTRAP_ORIGINAL_PLAN_CHANGED")
    return evidence


def _request_parent(request):
    require(isinstance(request, dict) and request.get("request_id") == REQUEST_ID
        and request.get("source_context_sha256") == SOURCE_SHA256
        and digest(request.get("source_context")) == SOURCE_SHA256
        and request.get("contract_sha256") == CONTRACT_SHA256
        and request.get("approval_required_before_youtube_publish") is True
        and request.get("quality_gates_weakened") is not True,
        "BOOTSTRAP_APPROVED_REQUEST_CHANGED")
    require(all(isinstance(request.get(name), dict)
        and digest(request[name]) == expected for name, expected in PRESERVED_CONTENT_HASHES.items()),
        "BOOTSTRAP_PRESERVED_CLAIMS_CHANGED")
    return _parent(request["editorial_recovery"], request[PARENT_FIELD])


def _known_failure(evidence):
    # The transport is the existing private terminal-failure contents record.
    # Exact document hashes make the zero-generation exception incident-specific;
    # merely writing the same reason into a later failure never authorizes it.
    require(isinstance(evidence, dict) and set(evidence) == EVIDENCE_FIELDS,
        "BOOTSTRAP_TERMINAL_EVIDENCE_FIELDS_INVALID")
    require(evidence.get("schema") == "tayvoriq-contabo-terminal-failure-proof-v1"
        and evidence.get("proof_source") == "verified-diagnostic-artifact"
        and type(evidence.get("controller_run_id")) is int and evidence["controller_run_id"] == FAILED_CONTROLLER
        and type(evidence.get("worker_run_id")) is int and evidence["worker_run_id"] == FAILED_WORKER
        and type(evidence.get("run_attempt")) is int and evidence["run_attempt"] == FAILED_ATTEMPT
        and evidence.get("request_id") == REQUEST_ID
        and evidence.get("source_context_sha256") == SOURCE_SHA256
        and evidence.get("implementation_sha") == FAILED_IMPLEMENTATION
        and evidence.get("quality_gates_weakened") is False
        and type(evidence.get("artifact_id")) is int and evidence["artifact_id"] == FAILED_ARTIFACT_ID
        and evidence.get("artifact_digest") == FAILED_ARTIFACT_DIGEST,
        "BOOTSTRAP_AUTHENTICATED_INCIDENT_MISMATCH")
    worker = evidence.get("worker")
    require(isinstance(worker, dict) and set(worker) == WORKER_FIELDS
        and type(worker.get("id")) is int and worker["id"] == FAILED_WORKER and type(worker.get("run_attempt")) is int
        and worker["run_attempt"] == 1 and worker.get("status") == "completed"
        and worker.get("conclusion") == "failure" and worker.get("head_branch") == "main"
        and worker.get("path") == ".github/workflows/tayvoriq-contabo-produce.yml"
        and worker.get("updated_at") == "2026-11-28T20:12:22Z",
        "BOOTSTRAP_PARENT_WORKER_NOT_VERIFIED_STOPPED")
    records = evidence.get("files")
    require(isinstance(records, dict) and set(records) == set(FILE_HASHES),
        "BOOTSTRAP_TERMINAL_DOCUMENT_SET_CHANGED")
    for name, (file_sha, content_sha) in FILE_HASHES.items():
        record = records[name]
        require(isinstance(record, dict) and set(record) == {"document", "file_sha256", "content_sha256"}
            and isinstance(record.get("document"), dict)
            and record.get("file_sha256") == file_sha and record.get("content_sha256") == content_sha
            and digest(record["document"]) == content_sha,
            "BOOTSTRAP_PINNED_TERMINAL_DOCUMENT_CHANGED:" + name)
    report = records["self-heal/report.json"]["document"]
    require(report.get("reason") == FAILURE_CODE
        and report.get("calibrated_delivery_content_sha256") == PARENT_SHA256
        and report.get("calibrated_delivery_decision_key") == PARENT_DECISION_KEY
        and report.get("original_checkpoint_preserved") is True,
        "BOOTSTRAP_ZERO_GENERATION_UNPROVEN")
    return {
        "request_id": REQUEST_ID, "source_context_sha256": SOURCE_SHA256,
        "contract_sha256": CONTRACT_SHA256,
        "parent_calibrated_delivery_content_sha256": PARENT_SHA256,
        "parent_calibrated_decision_key": PARENT_DECISION_KEY,
        "failed_controller_run_id": FAILED_CONTROLLER, "failed_worker_run_id": FAILED_WORKER,
        "failed_worker_run_attempt": FAILED_ATTEMPT, "failed_implementation_sha": FAILED_IMPLEMENTATION,
        "failed_reusable_workflow_pin": FAILED_REUSABLE_WORKFLOW_PIN,
        "failure_code": FAILURE_CODE, "zero_generation_verified": True,
        # Proven by the exact retained report/code path. No original local marker
        # bytes or file hash are asserted, synthesized, or reset here.
        "parent_local_claim_consumed": True,
        "preserved_claims_content_sha256": dict(PRESERVED_CONTENT_HASHES),
    }


@_guard
def validate_bootstrap_failure(request, evidence, *, controller, worker, worker_attempt):
    """Authenticate only the known stopped parent; do not grant an execution."""
    require((_id(controller), _id(worker), _id(worker_attempt))
        == (FAILED_CONTROLLER, FAILED_WORKER, FAILED_ATTEMPT), "BOOTSTRAP_PARENT_EXECUTION_CHANGED")
    _request_parent(request)
    return _known_failure(evidence)


def _worker_contract(contract):
    require(isinstance(contract, dict) and set(contract) == WORKER_CONTRACT_FIELDS
        and contract.get("schema") == WORKER_SCHEMA
        and _sha(contract.get("reusable_workflow_pin"), 40)
        and contract["reusable_workflow_pin"] != FAILED_REUSABLE_WORKFLOW_PIN
        and _sha(contract.get("workflow_file_sha256"))
        and contract.get("implementation_export_verified") is True
        and contract.get("bootstrap_cli_verified") is True,
        "BOOTSTRAP_WORKER_CONTRACT_UNVERIFIED")
    return copy.deepcopy(contract)


def _green(green):
    if not isinstance(green, dict):
        return None
    base = native._verified_green(green)
    if (base is None or green.get("verification_policy_version") != POLICY_VERSION
            or green.get("implementation_sha") == FAILED_IMPLEMENTATION
            or green.get("calibrated_native_bootstrap_continuation_verified") is not True
            or green.get("calibrated_native_bootstrap_contract_hashes") != bootstrap_contract_hashes()):
        return None
    return {**base, "verification_policy_version": POLICY_VERSION,
        "calibrated_native_bootstrap_continuation_verified": True,
        "calibrated_native_bootstrap_contract_hashes": bootstrap_contract_hashes()}


def _projected_core(parent_delivery, evidence, green):
    base_green = native._verified_green(green)
    require(base_green is not None, "BOOTSTRAP_GREEN_UNVERIFIED")
    core = native._core(evidence, parent_delivery["rate_measurement_proof"], base_green, CONTRACT_SHA256)
    parent_core = {key: value for key, value in parent_delivery.items()
        if key not in BINDING_FIELDS | {"decision_key"}}
    permitted_changes = {"next_implementation_sha", "verified_green"}
    require(digest({k: v for k, v in core.items() if k not in permitted_changes})
        == digest({k: v for k, v in parent_core.items() if k not in permitted_changes}),
        "BOOTSTRAP_AUTHORIZED_MEDIA_WORK_CHANGED")
    return core


def _child_core(parent_delivery, evidence, facts, failure, green, worker_contract):
    projected = _projected_core(parent_delivery, evidence, green)
    return {"schema": SCHEMA, "repair_kind": KIND, **facts,
        "next_implementation_sha": green["implementation_sha"],
        "planned_bootstrap_continuations": 1, "worker_run_attempt": 1,
        "projected_delivery_core_sha256": digest(projected),
        "reusable_workflow_pin": worker_contract["reusable_workflow_pin"],
        "worker_contract": copy.deepcopy(worker_contract),
        "worker_contract_content_sha256": digest(worker_contract),
        "verified_green": copy.deepcopy(green),
        "bootstrap_failure_evidence": copy.deepcopy(failure),
        "bootstrap_failure_evidence_content_sha256": digest(failure),
        "quality_gates_weakened": False}


@_guard
def build_bootstrap_continuation(request, evidence, green, *, controller, worker,
                                 worker_attempt, worker_contract):
    """Offer exactly one explicit child after proven zero-generation failure."""
    require(isinstance(request, dict) and CLAIM_FIELD not in request
        and CLAIM_FIELD + "_history" not in request, "CALIBRATED_BOOTSTRAP_ALREADY_USED")
    facts = validate_bootstrap_failure(request, evidence, controller=controller,
        worker=worker, worker_attempt=worker_attempt)
    require(request.get("status") == "DISPATCHED"
        and _id(request.get("golden_path_run_id")) == FAILED_CONTROLLER,
        "BOOTSTRAP_CURRENT_PARENT_REQUEST_MISMATCH")
    ready = _green(green)
    if ready is None or worker_contract is None or worker_contract == {}:
        return None
    contract = _worker_contract(worker_contract)
    parent_evidence = _parent(request["editorial_recovery"], request[PARENT_FIELD])
    core = _child_core(request[PARENT_FIELD], parent_evidence, facts, evidence, ready, contract)
    return {**core, "decision_key": digest(core), "state": "RETRY_ELIGIBLE"}


@_guard
def project_bootstrap_delivery(original_plan, parent_delivery, continuation, *, controller,
                               worker, worker_attempt, implementation, reusable_workflow_pin):
    """Verify the child, then project unchanged media work onto actual new IDs.

    The workflow pin must come from independent inspection of the actual private
    worker workflow. There is intentionally no fallback to the child's value.
    """
    parent_evidence = _parent(original_plan, parent_delivery)
    require(isinstance(continuation, dict) and continuation.get("schema") == SCHEMA
        and continuation.get("repair_kind") == KIND, "BOOTSTRAP_CHILD_SCHEMA_INVALID")
    actual_controller, actual_worker = _id(controller), _id(worker)
    require(_id(worker_attempt) == 1 and continuation.get("state") == "DISPATCHED"
        and type(continuation.get("controller_run_id")) is int
        and type(continuation.get("worker_run_id")) is int
        and continuation["controller_run_id"] == actual_controller
        and continuation["worker_run_id"] == actual_worker
        and actual_controller not in {FAILED_CONTROLLER, native.FAILED_CONTROLLER, original_plan["controller_run_id"]}
        and actual_worker not in {FAILED_WORKER, native.FAILED_WORKER, original_plan["worker_run_id"]}
        and actual_controller != actual_worker, "BOOTSTRAP_FRESH_EXECUTION_REQUIRED")
    facts = _known_failure(continuation.get("bootstrap_failure_evidence"))
    contract = _worker_contract(continuation.get("worker_contract"))
    require(_sha(reusable_workflow_pin, 40) and reusable_workflow_pin == contract["reusable_workflow_pin"]
        == continuation.get("reusable_workflow_pin"), "BOOTSTRAP_ACTUAL_WORKFLOW_PIN_CHANGED")
    green = _green(continuation.get("verified_green"))
    require(green is not None and _sha(implementation, 40)
        and implementation == green["implementation_sha"] == continuation.get("next_implementation_sha"),
        "BOOTSTRAP_ACTUAL_IMPLEMENTATION_CHANGED")
    core = _child_core(parent_delivery, parent_evidence, facts,
        continuation["bootstrap_failure_evidence"], green, contract)
    actual = {key: value for key, value in continuation.items()
        if key not in BINDING_FIELDS | {"decision_key"}}
    require(digest(actual) == digest(core) and continuation.get("decision_key") == digest(core),
        "BOOTSTRAP_CHILD_CONTRACT_CHANGED")
    projected = _projected_core(parent_delivery, parent_evidence, green)
    require(digest(projected) == continuation["projected_delivery_core_sha256"],
        "BOOTSTRAP_PROJECTED_CORE_CHANGED")
    delivery = {**projected, "decision_key": digest(projected), "state": "DISPATCHED",
        "controller_run_id": actual_controller, "worker_run_id": actual_worker}
    native.verify_runtime_delivery(original_plan, delivery, controller=actual_controller,
        worker=actual_worker, implementation=implementation)
    return delivery
