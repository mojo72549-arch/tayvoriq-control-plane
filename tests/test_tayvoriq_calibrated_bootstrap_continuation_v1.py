"""The evidence is real; only proposed future run IDs/Green/pins are test values."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import sys

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import tayvoriq_calibrated_bootstrap_continuation_v1 as policy
import tayvoriq_calibrated_native_delivery_v1 as native

FIXTURE = Path(__file__).with_name("fixtures") / "tayvoriq_calibrated_bootstrap_failure_46184954716.json"
NEW_IMPLEMENTATION = "1" * 40
NEW_WORKFLOW_PIN = "2" * 40
NEW_CONTROLLER = 46190001001
NEW_WORKER = 46190001002


@pytest.fixture
def actual():
    return json.loads(FIXTURE.read_bytes())


def proposed_green(request):
    """Synthetic future promotion metadata; authentic media evidence is unchanged."""
    value = copy.deepcopy(request[policy.PARENT_FIELD]["verified_green"])
    value.update(implementation_sha=NEW_IMPLEMENTATION, verification_run_id="46190000001",
        verification_policy_version=policy.POLICY_VERSION,
        calibrated_native_bootstrap_continuation_verified=True,
        calibrated_native_bootstrap_contract_hashes=policy.bootstrap_contract_hashes())
    return value


def proposed_worker_contract():
    return {"schema": policy.WORKER_SCHEMA, "reusable_workflow_pin": NEW_WORKFLOW_PIN,
        "workflow_file_sha256": "3" * 64, "implementation_export_verified": True,
        "bootstrap_cli_verified": True}


def build(actual, **overrides):
    options = {"controller": policy.FAILED_CONTROLLER, "worker": policy.FAILED_WORKER,
        "worker_attempt": 1, "worker_contract": proposed_worker_contract()}
    options.update(overrides)
    return policy.build_bootstrap_continuation(actual["request"], actual["evidence"],
        proposed_green(actual["request"]), **options)


def bound_child(actual):
    value = build(actual)
    value.update(state="DISPATCHED", controller_run_id=NEW_CONTROLLER, worker_run_id=NEW_WORKER)
    return value


def project(actual, child, **overrides):
    options = {"controller": NEW_CONTROLLER, "worker": NEW_WORKER, "worker_attempt": 1,
        "implementation": NEW_IMPLEMENTATION, "reusable_workflow_pin": NEW_WORKFLOW_PIN}
    options.update(overrides)
    request = actual["request"]
    return policy.project_bootstrap_delivery(request["editorial_recovery"],
        request[policy.PARENT_FIELD], child, **options)


def reseal(child):
    child["decision_key"] = policy.digest({k: v for k, v in child.items()
        if k not in policy.BINDING_FIELDS | {"decision_key"}})


def test_authentic_incident_is_bound_without_invented_local_marker(actual):
    facts = policy.validate_bootstrap_failure(actual["request"], actual["evidence"],
        controller=policy.FAILED_CONTROLLER, worker=policy.FAILED_WORKER, worker_attempt=1)
    assert facts["zero_generation_verified"] is True
    assert facts["parent_local_claim_consumed"] is True
    assert facts["failure_code"] == "NATIVE_PROFILE_ACTUAL_EXECUTION_CHANGED"
    assert facts["preserved_claims_content_sha256"] == policy.PRESERVED_CONTENT_HASHES
    assert actual["provenance"]["original_local_claim_bytes_available"] is False
    assert not any("local_claim_file" in key for key in facts)
    assert policy.digest(actual["request"][policy.PARENT_FIELD]) == policy.PARENT_SHA256
    for name, record in actual["evidence"]["files"].items():
        file_sha, content_sha = policy.FILE_HASHES[name]
        assert (record["file_sha256"], record["content_sha256"]) == (file_sha, content_sha)
        assert policy.digest(record["document"]) == content_sha


def test_build_preserves_all_four_consumed_claims_and_does_not_mutate_inputs(actual):
    before = copy.deepcopy(actual)
    child = build(actual)
    assert child["state"] == "RETRY_ELIGIBLE"
    assert child["planned_bootstrap_continuations"] == child["worker_run_attempt"] == 1
    assert child["worker_contract"] == proposed_worker_contract()
    assert child["parent_calibrated_delivery_content_sha256"] == policy.PARENT_SHA256
    assert child["parent_calibrated_decision_key"] == policy.PARENT_DECISION_KEY
    assert child["decision_key"] != policy.PARENT_DECISION_KEY
    assert set(child["preserved_claims_content_sha256"]) == set(policy.PRESERVED_FIELDS)
    assert child["bootstrap_failure_evidence"] == actual["evidence"]
    assert policy.digest(actual) == policy.digest(before)


def test_fresh_projection_preserves_the_exact_authorized_media_work(actual):
    before = copy.deepcopy(actual)
    child = bound_child(actual)
    child_before = copy.deepcopy(child)
    delivery = project(actual, child)
    parent = actual["request"][policy.PARENT_FIELD]
    allowed = {"next_implementation_sha", "verified_green", "decision_key", "controller_run_id", "worker_run_id"}
    assert {k: v for k, v in delivery.items() if k not in allowed} == {
        k: v for k, v in parent.items() if k not in allowed}
    assert delivery["compiled_plan_sha256"] == "9dd8682f20a812e65a37e2509f9353ba81213877a2bf5763ce17167301bcf712"
    assert delivery["rate_measurement_proof_content_sha256"] == "20cdbecc1aa4fdfb9652ee14e13c066631976988a67d91f2ba21386e82a5722a"
    assert delivery["decision_key"] == child["projected_delivery_core_sha256"]
    effective = native.verify_runtime_delivery(actual["request"]["editorial_recovery"], delivery,
        controller=NEW_CONTROLLER, worker=NEW_WORKER, implementation=NEW_IMPLEMENTATION)
    assert effective["planned_attempts"] == 1
    assert delivery["runtime_budget_contract"]["maximum_takes"] == 1
    assert delivery["runtime_budget_contract"]["worker_timeout_seconds"] == 480
    assert policy.digest(actual) == policy.digest(before)
    assert policy.digest(child) == policy.digest(child_before)


@pytest.mark.parametrize("name", policy.PRESERVED_FIELDS)
def test_any_consumed_claim_change_is_rejected(actual, name):
    actual["request"][name]["attempt_used"] = "changed"
    with pytest.raises(policy.BootstrapContinuationError, match="PRESERVED_CLAIMS_CHANGED"):
        build(actual)


@pytest.mark.parametrize("value", [None, {}, {"state": "FAILED"}, {"state": "DISPATCHED"}])
def test_any_existing_child_slot_is_already_used(actual, value):
    actual["request"][policy.CLAIM_FIELD] = value
    with pytest.raises(policy.BootstrapContinuationError, match="ALREADY_USED"):
        build(actual)


def test_even_empty_child_history_cannot_clear_the_one_use_gate(actual):
    actual["request"][policy.CLAIM_FIELD + "_history"] = []
    with pytest.raises(policy.BootstrapContinuationError, match="ALREADY_USED"):
        build(actual)


@pytest.mark.parametrize("field,value", [
    ("source_context_sha256", "0" * 64), ("contract_sha256", "0" * 64),
    ("approval_required_before_youtube_publish", False), ("quality_gates_weakened", True),
    ("request_id", "another-request"), ("status", "FAILED"),
    ("golden_path_run_id", NEW_CONTROLLER),
])
def test_current_approved_parent_request_is_required(actual, field, value):
    actual["request"][field] = value
    with pytest.raises(policy.BootstrapContinuationError):
        build(actual)


def test_source_document_change_is_rejected_even_if_a_new_hash_is_supplied(actual):
    actual["request"]["source_context"]["extra_claim"] = "new fact"
    actual["request"]["source_context_sha256"] = policy.digest(actual["request"]["source_context"])
    with pytest.raises(policy.BootstrapContinuationError, match="APPROVED_REQUEST_CHANGED"):
        build(actual)


@pytest.mark.parametrize("field,value", [
    ("controller_run_id", NEW_CONTROLLER), ("worker_run_id", NEW_WORKER), ("run_attempt", 2),
    ("artifact_id", policy.FAILED_ARTIFACT_ID + 1), ("artifact_digest", "sha256:" + "0" * 64),
    ("implementation_sha", NEW_IMPLEMENTATION), ("request_id", "other"),
    ("source_context_sha256", "0" * 64), ("quality_gates_weakened", True),
    ("proof_source", "unverified"), ("controller_run_id", float(policy.FAILED_CONTROLLER)),
    ("worker_run_id", float(policy.FAILED_WORKER)), ("run_attempt", True),
])
def test_only_exact_authenticated_parent_artifact_is_eligible(actual, field, value):
    actual["evidence"][field] = value
    with pytest.raises(policy.BootstrapContinuationError):
        build(actual)


@pytest.mark.parametrize("field,value", [
    ("id", NEW_WORKER), ("id", float(policy.FAILED_WORKER)), ("run_attempt", 2),
    ("status", "in_progress"), ("conclusion", "success"), ("head_branch", "feature/other"),
    ("path", ".github/workflows/another.yml"), ("updated_at", "2026-11-28T20:12:23Z"),
])
def test_worker_completion_api_binding_cannot_be_changed(actual, field, value):
    actual["evidence"]["worker"][field] = value
    with pytest.raises(policy.BootstrapContinuationError):
        build(actual)


@pytest.mark.parametrize("name", policy.FILE_HASHES)
@pytest.mark.parametrize("edit", ["file_hash", "content_hash", "rehash_changed_document"])
def test_each_retained_document_is_pinned_even_against_rehash(actual, name, edit):
    record = actual["evidence"]["files"][name]
    if edit == "file_hash":
        record["file_sha256"] = "0" * 64
    elif edit == "content_hash":
        record["content_sha256"] = "0" * 64
    else:
        record["document"]["reason"] = "NATIVE_DURATION_OUTSIDE_TARGET:raw_voice:26.4"
        record["content_sha256"] = policy.digest(record["document"])
    with pytest.raises(policy.BootstrapContinuationError, match="PINNED_TERMINAL_DOCUMENT_CHANGED"):
        build(actual)


def test_future_media_error_with_recomputed_report_hash_cannot_open_bootstrap(actual):
    record = actual["evidence"]["files"]["self-heal/report.json"]
    record["document"]["reason"] = "PUBLICATION_GATE_FAILED"
    record["content_sha256"] = policy.digest(record["document"])
    record["file_sha256"] = "a" * 64
    with pytest.raises(policy.BootstrapContinuationError):
        build(actual)


def test_arbitrary_private_log_payload_is_not_copied_into_public_child(actual):
    actual["evidence"]["job_logs"] = "unrelated private payload"
    with pytest.raises(policy.BootstrapContinuationError, match="EVIDENCE_FIELDS_INVALID"):
        build(actual)


@pytest.mark.parametrize("field,value", [
    ("calibrated_native_bootstrap_continuation_verified", False),
    ("calibrated_native_bootstrap_contract_hashes", {}),
    ("verification_policy_version", "recovery-contract-v13"),
    ("implementation_sha", policy.FAILED_IMPLEMENTATION),
    ("full_preflight_passed", False), ("quality_gates_weakened", True),
])
def test_unverified_or_old_green_never_grants_child(actual, field, value):
    green = proposed_green(actual["request"])
    green[field] = value
    result = policy.build_bootstrap_continuation(actual["request"], actual["evidence"], green,
        controller=policy.FAILED_CONTROLLER, worker=policy.FAILED_WORKER, worker_attempt=1,
        worker_contract=proposed_worker_contract())
    assert result is None


def test_new_contract_hash_is_separate_from_the_six_historical_contracts(actual):
    assert len(native.SHARED_FILES) == 6
    assert set(policy.bootstrap_contract_hashes()) == {"tayvoriq_calibrated_bootstrap_continuation_v1.py"}
    assert native.shared_contract_hashes() == actual["request"][policy.PARENT_FIELD]["verified_green"][
        "calibrated_native_delivery_contract_hashes"]


@pytest.mark.parametrize("field,value", [
    ("reusable_workflow_pin", policy.FAILED_REUSABLE_WORKFLOW_PIN),
    ("reusable_workflow_pin", "main"), ("workflow_file_sha256", "unknown"),
    ("implementation_export_verified", False), ("bootstrap_cli_verified", False),
])
def test_readiness_requires_new_immutable_workflow_with_both_markers(actual, field, value):
    contract = proposed_worker_contract()
    contract[field] = value
    with pytest.raises(policy.BootstrapContinuationError, match="WORKER_CONTRACT_UNVERIFIED"):
        build(actual, worker_contract=contract)


def test_boolean_readiness_is_insufficient_and_absent_readiness_waits(actual):
    with pytest.raises(policy.BootstrapContinuationError):
        build(actual, worker_contract=True)
    assert build(actual, worker_contract=None) is None
    assert build(actual, worker_contract={}) is None


@pytest.mark.parametrize("overrides", [
    {"controller": NEW_CONTROLLER + 1}, {"worker": NEW_WORKER + 1}, {"worker_attempt": 2},
    {"worker_attempt": True}, {"implementation": "4" * 40},
    {"reusable_workflow_pin": "5" * 40}, {"reusable_workflow_pin": ""},
])
def test_projector_checks_actual_execution_and_independently_supplied_pin(actual, overrides):
    with pytest.raises(policy.BootstrapContinuationError):
        project(actual, bound_child(actual), **overrides)


@pytest.mark.parametrize("state", ["RETRY_ELIGIBLE", "STARTED", "FAILED", "PROMOTED"])
def test_only_durably_dispatched_child_can_open_runtime(actual, state):
    child = bound_child(actual)
    child["state"] = state
    with pytest.raises(policy.BootstrapContinuationError, match="FRESH_EXECUTION_REQUIRED"):
        project(actual, child)


@pytest.mark.parametrize("field,value", [
    ("planned_bootstrap_continuations", 2), ("worker_run_attempt", 2),
    ("parent_calibrated_delivery_content_sha256", "0" * 64),
    ("parent_calibrated_decision_key", "0" * 64),
    ("projected_delivery_core_sha256", "0" * 64),
    ("zero_generation_verified", False), ("parent_local_claim_consumed", False),
    ("bootstrap_failure_evidence_content_sha256", "0" * 64),
    ("worker_contract_content_sha256", "0" * 64), ("quality_gates_weakened", True),
])
def test_changed_child_contract_is_rejected_even_with_resealed_decision(actual, field, value):
    child = bound_child(actual)
    child[field] = value
    reseal(child)
    with pytest.raises(policy.BootstrapContinuationError):
        project(actual, child)


def test_preserved_claim_hashes_cannot_be_rewritten_inside_child(actual):
    child = bound_child(actual)
    child["preserved_claims_content_sha256"]["editorial_cpu_recovery"] = "0" * 64
    reseal(child)
    with pytest.raises(policy.BootstrapContinuationError, match="CHILD_CONTRACT_CHANGED"):
        project(actual, child)


@pytest.mark.parametrize("controller,worker", [
    (policy.FAILED_CONTROLLER, NEW_WORKER), (NEW_CONTROLLER, policy.FAILED_WORKER),
    (native.FAILED_CONTROLLER, NEW_WORKER), (NEW_CONTROLLER, native.FAILED_WORKER),
    (NEW_CONTROLLER, NEW_CONTROLLER),
])
def test_consumed_execution_ids_cannot_be_rebound_as_the_new_child(actual, controller, worker):
    child = bound_child(actual)
    child.update(controller_run_id=controller, worker_run_id=worker)
    with pytest.raises(policy.BootstrapContinuationError, match="FRESH_EXECUTION_REQUIRED"):
        project(actual, child, controller=controller, worker=worker)


def test_parent_or_original_plan_substitution_is_rejected_at_runtime(actual):
    child = bound_child(actual)
    request = actual["request"]
    changed_parent = copy.deepcopy(request[policy.PARENT_FIELD])
    changed_parent["controller_run_id"] = NEW_CONTROLLER
    with pytest.raises(policy.BootstrapContinuationError, match="CONSUMED_PARENT_CHANGED"):
        policy.project_bootstrap_delivery(request["editorial_recovery"], changed_parent, child,
            controller=NEW_CONTROLLER, worker=NEW_WORKER, worker_attempt=1,
            implementation=NEW_IMPLEMENTATION, reusable_workflow_pin=NEW_WORKFLOW_PIN)
    request["editorial_recovery"]["target_duration"] = 40
    with pytest.raises(policy.BootstrapContinuationError, match="ORIGINAL_PLAN_CHANGED"):
        project(actual, child)


def test_json_round_trip_keeps_valid_projected_child_and_parent(actual):
    child = json.loads(json.dumps(bound_child(actual), ensure_ascii=False))
    delivery = project(actual, child)
    assert delivery["runtime_budget_contract"] == native.RUNTIME_BUDGET_CONTRACT
    assert policy.digest(actual["request"][policy.PARENT_FIELD]) == policy.PARENT_SHA256
