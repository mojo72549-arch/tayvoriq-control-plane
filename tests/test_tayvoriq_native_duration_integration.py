"""Actual controller preparation, worker binding and nine-file terminal proof."""
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
from unittest.mock import Mock

import pytest

from test_tayvoriq_native_duration_admission import admission, classify, fixture, policy, routing, terminal
from test_tayvoriq_editorial_cpu_integration import install_state, preparation_code
import tayvoriq_contabo_handoff as handoff

NEXT_CONTROLLER, NEXT_WORKER = 99001, 99002


def preparation(tmp_path, monkeypatch, *, confirm=True):
    args, evidence, repair, docs, writes, read, create, contract = fixture()
    decision = classify(args, evidence, read, contract)
    install_state(tmp_path, args)
    monkeypatch.chdir(tmp_path)
    for key, value in {"QUALITY_PARENT_RUN_ID": str(args[2]["id"]), "GITHUB_RUN_ID": str(NEXT_CONTROLLER),
        "REQUEST_ID": args[1]["request_id"], "ORCHESTRATOR_DECISION_KEY": decision["decision_key"],
        "GITHUB_REPOSITORY": "mojo72549-arch/tayvoriq-control-plane", "CONTROL_TOKEN": "test-control",
        "GH_TOKEN": "test-private-read", "STUDIO_WAKE_TOKEN": "test-private-write"}.items():
        monkeypatch.setenv(key, value)
    def contents(token):
        assert token in {"test-private-read", "test-private-write"}
        def immutable_create(path, payload):
            assert token == "test-private-write"
            if confirm:
                create(path, payload)
                raise OSError("simulated lost acknowledgement after commit")
        return read, immutable_create
    monkeypatch.setattr(admission, "client", contents)
    monkeypatch.setattr(terminal, "read_terminal_failure", lambda *a, **kw: evidence)
    monkeypatch.setattr(routing, "private_native_duration_revision_worker_contract", lambda *a, **kw: contract)
    def api(command, **kwargs):
        assert command == ["gh", "api", "repos/mojo72549-arch/tayvoriq-control-plane/actions/runs/" + str(args[2]["id"])]
        return json.dumps(args[2])
    monkeypatch.setattr(subprocess, "check_output", api)
    return args, evidence, decision, docs, writes, read, preparation_code()


def test_actual_controller_confirms_private_proposal_before_appending_one_public_claim(tmp_path, monkeypatch):
    args, evidence, decision, docs, writes, read, code = preparation(tmp_path, monkeypatch)
    before = copy.deepcopy(args[1])
    with pytest.raises(SystemExit) as finished:
        exec(code, {"__name__": "__main__"})
    assert finished.value.code == 0
    path = Path("requests") / (args[1]["request_id"] + ".json")
    request, pointer = handoff.read(path), handoff.read(handoff.POINTER)
    authority = request[policy.CLAIM_FIELD]
    assert authority["controller_run_id"] == NEXT_CONTROLLER and authority["worker_run_id"] == 0
    assert authority["decision_key"] == decision["decision_key"]
    assert len(writes) == 1 and authority["proposal_reference"]["path"] == writes[0]
    assert all(request[name] == before[name] for name in policy.PRESERVED_FIELDS)
    assert path.stat().st_size < 1024 * 1024
    assert "complete_proof" not in authority and "revision_plan" not in authority
    unchanged = path.read_bytes(), Path(handoff.POINTER).read_bytes()
    with pytest.raises(SystemExit) as repeated:
        exec(code, {"__name__": "__main__"})
    assert repeated.value.code == 0 and len(writes) == 1
    assert (path.read_bytes(), Path(handoff.POINTER).read_bytes()) == unchanged
    handoff.bind(request, pointer, NEXT_CONTROLLER, NEXT_WORKER, "retained-checkpoint", proposal_reader=read)
    assert request[policy.CLAIM_FIELD]["worker_run_id"] == NEXT_WORKER
    assert all(request[name] == before[name] for name in policy.PRESERVED_FIELDS)
    with pytest.raises(AssertionError, match="NATIVE_DURATION_WORKER_ALREADY_BOUND"):
        handoff.bind(request, pointer, NEXT_CONTROLLER, NEXT_WORKER + 1, "retained-checkpoint", proposal_reader=read)


def test_actual_controller_never_changes_public_state_when_proposal_write_is_unconfirmed(tmp_path, monkeypatch):
    args, _, _, _, writes, _, code = preparation(tmp_path, monkeypatch, confirm=False)
    path = Path("requests") / (args[1]["request_id"] + ".json")
    before = path.read_bytes(), Path(handoff.POINTER).read_bytes()
    with pytest.raises(ValueError, match="PROPOSAL_UNCONFIRMED"):
        exec(code, {"__name__": "__main__"})
    assert (path.read_bytes(), Path(handoff.POINTER).read_bytes()) == before and not writes


def future_failure_fixture():
    args, old, repair, docs, writes, read, create, contract = fixture()
    request = args[1]
    proposal = admission.collect_proposal(request, repair, old, read)
    revision = classify(args, old, read, contract)["native_duration_revision_plan"]
    revision.update(state="DISPATCHED", controller_run_id=NEXT_CONTROLLER, worker_run_id=NEXT_WORKER)
    verified = policy.verify_runtime_revision(request["editorial_recovery"], request["calibrated_native_delivery"],
        request["calibrated_native_bootstrap_continuation"], request["native_speech_completeness_repair"], revision,
        controller=NEXT_CONTROLLER, worker=NEXT_WORKER, implementation=revision["next_implementation_sha"],
        reusable_workflow_pin=revision["reusable_workflow_pin"], proposal=proposal)
    request[policy.CLAIM_FIELD] = revision
    request["golden_path_run_id"] = NEXT_CONTROLLER
    request["contabo_handoff"].update(controller_run_id=NEXT_CONTROLLER, worker_run_id=NEXT_WORKER)
    args[0].update(golden_path_run_id=NEXT_CONTROLLER, execution_run_id=NEXT_WORKER)
    args[2].update(id=NEXT_CONTROLLER)
    args[4].update(controller_run_id=NEXT_CONTROLLER, worker_run_id=NEXT_WORKER)
    manifest = copy.deepcopy(old["files"][terminal.FILES[0]]["document"])
    manifest.update(run_id=str(NEXT_CONTROLLER), execution_run_id=str(NEXT_WORKER),
        implementation_sha=revision["next_implementation_sha"], implementation_ref=revision["next_implementation_sha"])
    report = {"schema_version": 2, "state": "PUBLISHABLE_OUTPUT_RETRY_REQUIRED", "repair_kind": policy.KIND,
        "request_id": request["request_id"], "run_id": str(NEXT_CONTROLLER), "source_context_sha256": request["source_context_sha256"],
        "execution_controller_run_id": NEXT_CONTROLLER, "execution_worker_run_id": NEXT_WORKER,
        "execution_worker_run_attempt": 1, "original_checkpoint_preserved": True, "quality_gates_weakened": False,
        "original_plan_content_sha256": policy.digest(request["editorial_recovery"]),
        "original_decision_key": request["editorial_recovery"]["decision_key"],
        "reason": "SYNTHETIC_TEST_ONLY_POST_REVISION_GATE_FAILED", **verified["repair_binding"]}
    result = copy.deepcopy(old["files"][terminal.FILES[2]]["document"])
    result.update(run_id=NEXT_CONTROLLER)
    documents = {**dict(zip(terminal.FILES, (manifest, report, result))),
        **dict(zip(terminal.COMPLETENESS_FILES, (request["editorial_recovery"], request["calibrated_native_delivery"],
            request["calibrated_native_bootstrap_continuation"], request["native_speech_completeness_repair"]))),
        terminal.DURATION_FILES[0]: revision, terminal.DURATION_FILES[1]: proposal}
    evidence = {**copy.deepcopy(old), "worker": {**old["worker"], "id": NEXT_WORKER},
        "controller_run_id": NEXT_CONTROLLER, "worker_run_id": NEXT_WORKER,
        "implementation_sha": revision["next_implementation_sha"], "files": {}}
    for name, document in documents.items():
        raw = json.dumps(document, ensure_ascii=False, indent=2).encode()
        evidence["files"][name] = {"document": document, "file_sha256": hashlib.sha256(raw).hexdigest(),
                                   "content_sha256": policy.digest(document)}
    return args, evidence


def test_nine_file_terminal_proof_reports_failed_new_take_without_resetting_budget():
    args, evidence = future_failure_fixture()
    before = copy.deepcopy((args, evidence))
    forbidden = Mock(side_effect=AssertionError("Consumed revision cannot plan any new generation"))
    value = routing.contabo_decision(*args, diagnostics=forbidden, terminal_failure_lookup=lambda _: evidence,
        duration_revision_lookup=forbidden, duration_revision_worker_contract=forbidden,
        completeness_lookup=forbidden, native_rate_lookup=forbidden)
    assert value["state"] == "RECOVERY_EXHAUSTED" and value["repair_kind"] == policy.KIND
    assert value["diagnostic_state"] == "VERIFIED" and value["attempt_used"] is True
    assert len(value["failure_evidence"]["file_sha256"]) == 9
    assert value["failure_code"] == "TERMINAL_CONTINUATION_FAILED"
    assert "native_duration_revision_plan" not in value and "complete_proof" not in json.dumps(value)
    forbidden.assert_not_called()
    assert (args, evidence) == before


@pytest.mark.parametrize("tamper", ["private_proposal", "old_parent", "current_claim", "execution_digest", "worker", "attempt", "missing_record"])
def test_terminal_proof_rejects_foreign_historical_and_current_bindings(tamper):
    args, evidence = future_failure_fixture()
    if tamper == "worker": evidence["worker"]["id"] += 1
    elif tamper == "attempt": evidence["worker"]["run_attempt"] = 2
    elif tamper == "missing_record": evidence["files"].pop(terminal.DURATION_FILES[1])
    else:
        if tamper == "private_proposal":
            row = evidence["files"][terminal.DURATION_FILES[1]]
            row["document"]["complete_proof"]["result"]["quality_approved"] = True
        elif tamper == "old_parent":
            row = evidence["files"][terminal.COMPLETENESS_FILES[2]]
            row["document"]["worker_run_id"] += 1
        elif tamper == "current_claim":
            row = evidence["files"][terminal.DURATION_FILES[0]]
            row["document"]["worker_run_attempt"] = 2
        else:
            row = evidence["files"][terminal.FILES[1]]
            row["document"]["native_duration_revision_execution_content_sha256"] = "0" * 64
        row["content_sha256"] = policy.digest(row["document"])
    with pytest.raises(terminal.TerminalFailureError):
        terminal.verify_terminal_failure(args[1], evidence, controller=NEXT_CONTROLLER,
            worker=NEXT_WORKER, attempt=1, claim_field=policy.CLAIM_FIELD)
