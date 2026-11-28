"""Exercise the actual central decision, controller claim and terminal boundary."""
import base64
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import tayvoriq_native_completeness_repair_v1 as policy
import tayvoriq_contabo_handoff as handoff
import tayvoriq_contabo_recovery_decision as routing
import tayvoriq_contabo_terminal_failure as terminal
from tayvoriq_contabo_operator_event import build_event
from tayvoriq_lifecycle_controller_v1 import decide
from tayvoriq_lifecycle_handoff_v1 import await_completion
from test_tayvoriq_editorial_cpu_integration import preparation_code, write_json
from test_tayvoriq_native_completeness_repair_v1 import (
    actual_fixture, proposed_green, proposed_worker_contract, NEW_CONTROLLER, NEW_WORKER,
    NEW_IMPLEMENTATION, NEW_WORKFLOW_PIN)


def fixture():
    actual = actual_fixture()
    request, proof = actual["request"], actual["evidence"]
    pointer = {key: request[key] for key in ("request_id", "source_context_sha256", "contract_sha256", "approval_key")}
    pointer.update(schema="tayvoriq-active-production-request-v1", state="ACTIVE",
        golden_path_run_id=policy.FAILED_CONTROLLER, execution_run_id=policy.FAILED_WORKER,
        execution_backend="contabo_private_runner", execution_repository=handoff.STUDIO, allow_recovery=False)
    receipt = dict(schema="tayvoriq-contabo-worker-v1", status="FAILED", request_id=request["request_id"],
        controller_run_id=policy.FAILED_CONTROLLER, worker_run_id=policy.FAILED_WORKER, worker_run_attempt=1,
        source_context_sha256=request["source_context_sha256"], failed_step="Assert publishable production output")
    caller_sha = hashlib.sha256((ROOT / ".github/workflows/tayvoriq-deliver-video-now.yml").read_bytes()).hexdigest()
    return [pointer, request, proof["controller"], proposed_green(request, caller_file_sha=caller_sha), receipt], proof, proposed_worker_contract(caller_file_sha=caller_sha)


def classify(args, proof, contract):
    forbidden = Mock(side_effect=AssertionError("A consumed historical route must not run"))
    lookup = Mock(return_value=proof)
    ready = Mock(return_value=contract)
    decision = routing.contabo_decision(*args, diagnostics=forbidden, native_rate_lookup=forbidden,
        editorial_cpu_lookup=forbidden, bootstrap_worker_contract=forbidden,
        completeness_lookup=lookup, completeness_worker_contract=ready,
        terminal_failure_lookup=lambda _: proof["terminal_proof"])
    forbidden.assert_not_called()
    return decision


def test_genuine_used_take_requires_new_verified_runtime_and_caller():
    args, proof, contract = fixture()
    before = copy.deepcopy(args)
    decision = classify(args, proof, contract)
    assert decision["state"] == "RETRY_ELIGIBLE" and decision["repair_kind"] == policy.KIND
    assert decision["spent_parent_generation"]["native_take_generated_by_platform"]["youtube_shorts"] == 1
    assert not decision["spent_parent_generation"]["unused_setup_budget_claimed"]
    assert decision["native_completeness_plan"]["additional_generation_authority"] is True
    assert args == before
    result = decide(args[0], args[1], args[2], contabo=decision)
    assert result["action"] == "CONTABO_QUALITY_RECOVERY"
    event = build_event(result)
    assert "lokale Sprachanalyse" in event["cause"]
    assert "kein Reparaturjob eingeplant" in event["next"]
    assert event.get("next_check_at") is None
    args[3]["native_speech_completeness_repair_verified"] = False
    waiting = classify(args, proof, contract)
    assert waiting["state"] == "AWAITING_VERIFIED_NATIVE_SPEECH_COMPLETENESS_FIX"
    assert "decision_key" not in waiting and "native_completeness_plan" not in waiting
    assert decide(args[0], args[1], args[2], contabo=waiting)["action"] == "NONE"
    args[3]["native_speech_completeness_repair_verified"] = True
    assert classify(args, proof, {})["state"] == "AWAITING_VERIFIED_NATIVE_SPEECH_COMPLETENESS_FIX"


def test_duration_only_and_tampered_offline_diagnosis_never_admit():
    args, proof, contract = fixture()
    for key in ("offline_analysis", "raw_audio", "input"):
        changed = copy.deepcopy(proof)
        del changed[key]
        decision = classify(args, changed, contract)
        assert decision["state"] != "RETRY_ELIGIBLE" and "native_completeness_plan" not in decision
    args[4]["worker_run_attempt"] = 2
    assert classify(args, proof, contract)["state"] != "RETRY_ELIGIBLE"


def test_actual_controller_claim_is_append_only_idempotent_and_single_worker(tmp_path, monkeypatch):
    args, proof, contract = fixture()
    decision = classify(args, proof, contract)
    preserved = {key: copy.deepcopy(args[1][key]) for key in policy.PRESERVED_FIELDS}
    path = tmp_path / "requests" / (args[1]["request_id"] + ".json")
    write_json(path, args[1])
    write_json(tmp_path / handoff.POINTER, args[0])
    write_json(tmp_path / ".github/state/tayvoriq-production-green.json", args[3])
    write_json(tmp_path / f"run-status/contabo/{policy.FAILED_CONTROLLER}.json", args[4])
    monkeypatch.chdir(tmp_path)
    for key, value in {"QUALITY_PARENT_RUN_ID": str(policy.FAILED_CONTROLLER), "GITHUB_RUN_ID": str(NEW_CONTROLLER),
        "REQUEST_ID": args[1]["request_id"], "ORCHESTRATOR_DECISION_KEY": decision["decision_key"],
        "GITHUB_REPOSITORY": "mojo72549-arch/tayvoriq-control-plane", "CONTROL_TOKEN": "test-control",
        "GH_TOKEN": "test-private"}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(terminal, "read_terminal_failure", Mock(return_value=proof["terminal_proof"]))
    lookup, ready = Mock(return_value=proof), Mock(return_value=contract)
    monkeypatch.setattr(routing, "private_native_completeness_failure", lookup)
    monkeypatch.setattr(routing, "private_native_completeness_worker_contract", ready)
    api = Mock(return_value=json.dumps(args[2]))
    monkeypatch.setattr(subprocess, "check_output", api)
    code = preparation_code()
    with pytest.raises(SystemExit) as first:
        exec(code, {"__name__": "__main__"})
    assert first.value.code == 0
    request, pointer = handoff.read(path), handoff.read(handoff.POINTER)
    assert request[policy.CLAIM_FIELD]["controller_run_id"] == NEW_CONTROLLER
    assert request[policy.CLAIM_FIELD]["worker_run_id"] == 0
    assert all(request[key] == preserved[key] for key in policy.PRESERVED_FIELDS)
    assert path.stat().st_size < 1024 * 1024
    before = path.read_bytes(), handoff.POINTER.read_bytes()
    api.reset_mock(); lookup.reset_mock(); ready.reset_mock()
    with pytest.raises(SystemExit) as again:
        exec(code, {"__name__": "__main__"})
    assert again.value.code == 0
    assert (path.read_bytes(), handoff.POINTER.read_bytes()) == before
    api.assert_not_called(); lookup.assert_not_called(); ready.assert_not_called()
    monkeypatch.setenv("GITHUB_RUN_ID", str(NEW_CONTROLLER + 1))
    with pytest.raises(AssertionError, match="QUALITY_REPAIR_ALREADY_CLAIMED"):
        exec(code, {"__name__": "__main__"})
    handoff.bind(request, pointer, NEW_CONTROLLER, NEW_WORKER, "fixture-original-checkpoint")
    handoff.verify(request, pointer, NEW_CONTROLLER, NEW_WORKER)
    assert request[policy.CLAIM_FIELD]["worker_run_id"] == NEW_WORKER
    assert all(request[key] == preserved[key] for key in policy.PRESERVED_FIELDS)
    with pytest.raises(AssertionError, match="NATIVE_COMPLETENESS_WORKER_ALREADY_BOUND"):
        handoff.bind(request, pointer, NEW_CONTROLLER, NEW_WORKER + 1, "fixture-original-checkpoint")


def future_failure_fixture():
    """Synthetic future failure, never production evidence or a quality pass."""
    args, proof, contract = fixture()
    decision = classify(args, proof, contract)
    child = {**decision["native_completeness_plan"], "state": "DISPATCHED",
             "controller_run_id": NEW_CONTROLLER, "worker_run_id": NEW_WORKER}
    request = args[1]
    request[policy.CLAIM_FIELD] = child
    view = policy.verify_runtime_completeness(request["editorial_recovery"], request["calibrated_native_delivery"], child,
        controller=NEW_CONTROLLER, worker=NEW_WORKER, implementation=NEW_IMPLEMENTATION,
        reusable_workflow_pin=NEW_WORKFLOW_PIN, bootstrap_continuation=request["calibrated_native_bootstrap_continuation"])
    request["golden_path_run_id"] = NEW_CONTROLLER
    request["contabo_handoff"].update(controller_run_id=NEW_CONTROLLER, worker_run_id=NEW_WORKER)
    args[0].update(golden_path_run_id=NEW_CONTROLLER, execution_run_id=NEW_WORKER)
    args[2]["id"] = NEW_CONTROLLER
    args[4].update(controller_run_id=NEW_CONTROLLER, worker_run_id=NEW_WORKER)
    evidence = copy.deepcopy(proof["terminal_proof"])
    evidence.update(controller_run_id=NEW_CONTROLLER, worker_run_id=NEW_WORKER, implementation_sha=NEW_IMPLEMENTATION,
        artifact_id=15300000001, artifact_digest="sha256:" + "9" * 64)
    evidence["worker"].update(id=NEW_WORKER, updated_at="2026-11-28T23:00:00Z")
    manifest, report, result = (evidence["files"][name]["document"] for name in terminal.FILES)
    manifest.update(run_id=str(NEW_CONTROLLER), execution_run_id=str(NEW_WORKER),
        implementation_sha=NEW_IMPLEMENTATION, implementation_ref=NEW_IMPLEMENTATION)
    for key in ("native_voice_failure", "voice_utterance_diagnosis"):
        report.pop(key, None)
    parent = request["calibrated_native_delivery"]
    report.update(run_id=str(NEW_CONTROLLER), execution_controller_run_id=NEW_CONTROLLER,
        execution_worker_run_id=NEW_WORKER, repair_kind=policy.KIND,
        calibrated_delivery_kind=parent["repair_kind"], calibrated_delivery_decision_key=parent["decision_key"],
        calibrated_delivery_content_sha256=policy.digest(parent), **view["repair_binding"],
        reason="NATIVE_SPEECH_COMPLETENESS_FINAL_TRANSCRIPT_FAILED")
    result["run_id"] = NEW_CONTROLLER
    documents = (request["editorial_recovery"], parent, request["calibrated_native_bootstrap_continuation"], child)
    for name, value in zip(terminal.COMPLETENESS_FILES, documents):
        evidence["files"][name] = {"document": copy.deepcopy(value)}
    for row in evidence["files"].values():
        raw = json.dumps(row["document"], ensure_ascii=False).encode()
        row.update(file_sha256=hashlib.sha256(raw).hexdigest(), content_sha256=policy.digest(row["document"]))
    return args, evidence


@pytest.mark.parametrize("failed_step", ["Collect Studio production outcome", "Assert publishable production output"])
def test_new_failure_exhausts_before_every_older_route_even_on_early_step(failed_step):
    args, evidence = future_failure_fixture()
    args[4]["failed_step"] = failed_step
    forbidden = Mock(side_effect=AssertionError("No old or new admission can run after this consumed operation"))
    decision = routing.contabo_decision(*args, diagnostics=forbidden, native_rate_lookup=forbidden,
        editorial_cpu_lookup=forbidden, bootstrap_worker_contract=forbidden, completeness_lookup=forbidden,
        completeness_worker_contract=forbidden, terminal_failure_lookup=lambda _: evidence)
    forbidden.assert_not_called()
    assert decision["state"] == "RECOVERY_EXHAUSTED" and decision["attempt_used"] is True
    assert decision["diagnostic_state"] == "VERIFIED"
    assert "native_completeness_plan" not in decision and "decision_key" not in decision
    assert decide(args[0], args[1], args[2], contabo=decision)["action"] == "NONE"


def test_terminal_requires_seven_archive_records_and_current_execution_hash():
    args, evidence = future_failure_fixture()
    facts = terminal.verify_terminal_failure(args[1], evidence, controller=NEW_CONTROLLER, worker=NEW_WORKER,
        attempt=1, claim_field=policy.CLAIM_FIELD)
    assert facts["diagnostic_state"] == "VERIFIED"
    for target in ("archive", "execution", "parent"):
        changed = copy.deepcopy(evidence)
        if target == "archive":
            changed["files"].pop(terminal.COMPLETENESS_FILES[-1])
        else:
            report = changed["files"]["self-heal/report.json"]
            key = "native_completeness_execution_content_sha256" if target == "execution" else "parent_bootstrap_continuation_content_sha256"
            report["document"][key] = "0" * 64
            report["content_sha256"] = policy.digest(report["document"])
        with pytest.raises(terminal.TerminalFailureError):
            terminal.verify_terminal_failure(args[1], changed, controller=NEW_CONTROLLER, worker=NEW_WORKER,
                attempt=1, claim_field=policy.CLAIM_FIELD)


def test_actual_adapter_failure_archive_passes_real_terminal_reader_without_new_authority(monkeypatch):
    fixture_path = ROOT / "tests/fixtures/tayvoriq_native_completeness_adapter_failure.json"
    saved = json.loads(fixture_path.read_bytes())
    payload = base64.b64decode(saved["artifact_zip_base64"], validate=True)
    assert "sha256:" + hashlib.sha256(payload).hexdigest() == saved["artifact"]["digest"]
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        request = actual_fixture()["request"]
        repair = json.loads(archive.read("control-plane/native-speech-completeness-repair.json"))
        request[policy.CLAIM_FIELD] = repair
        report_raw = archive.read("self-heal/report.json")
        assert hashlib.sha256(report_raw).hexdigest() == saved["adapter_report_file_sha256"]
    controller, worker = saved["controller_run"]["id"], saved["worker_run"]["id"]
    request["golden_path_run_id"] = controller
    request["contabo_handoff"].update(controller_run_id=controller, worker_run_id=worker)
    def fake_api(command, **kwargs):
        path = command[2]
        if path.endswith("/actions/runs/" + str(worker)):
            return json.dumps(saved["worker_run"]).encode()
        if "/artifacts?name=" in path:
            return json.dumps({"artifacts": [saved["artifact"]]}).encode()
        assert path.endswith("/actions/artifacts/1/zip")
        return payload
    monkeypatch.setattr(subprocess, "check_output", fake_api)
    evidence = terminal.read_terminal_failure(worker, "test-private")
    assert set(evidence["files"]) == set(terminal.FILES + terminal.COMPLETENESS_FILES)
    facts = terminal.verify_terminal_failure(request, evidence, controller=controller, worker=worker,
        attempt=1, claim_field=policy.CLAIM_FIELD)
    assert facts["diagnostic_state"] == "VERIFIED"
    assert evidence["files"]["self-heal/report.json"]["document"]["native_completeness_execution_content_sha256"] == saved["adapter_execution_content_sha256"]


def test_private_contents_transport_uses_exact_new_path_and_hashes_actual_bytes(monkeypatch):
    proof = actual_fixture()["evidence"]
    raw = json.dumps(proof, ensure_ascii=False).encode()
    record = {"encoding": "base64", "content": base64.b64encode(raw).decode(),
        "sha": hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()}
    calls = []
    def open_response(request, timeout):
        calls.append(request.full_url)
        assert request.get_method() == "GET" and timeout == 15
        assert request.get_header("Authorization") == "Bearer test-private"
        assert request.full_url.endswith("/contents/" + policy.PROOF_PATH + "?ref=main")
        return io.BytesIO(json.dumps(record).encode())
    monkeypatch.setattr(routing, "build_opener", lambda *args: SimpleNamespace(open=open_response))
    assert routing.private_native_completeness_failure(policy.FAILED_CONTROLLER, "test-private") == proof
    record["sha"] = "0" * 40
    assert routing.private_native_completeness_failure(policy.FAILED_CONTROLLER, "test-private") == {}
    assert routing.private_native_completeness_failure(policy.FAILED_CONTROLLER + 1, "test-private") == {}
    assert len(calls) == 2


def test_correlated_controller_completion_uses_workflow_path_not_display_name():
    run = dict(id=NEW_CONTROLLER, run_attempt=1, name="TAYVORIQ lifecycle " + "a" * 64,
        display_title="TAYVORIQ lifecycle " + "a" * 64, path=".github/workflows/tayvoriq-contabo-controller.yml",
        status="completed", conclusion="failure")
    assert await_completion(lambda _: run, NEW_CONTROLLER, 1, polls=1) == "COMPLETED"
    run["path"] = ".github/workflows/unrelated.yml"
    with pytest.raises(ValueError, match="WORKFLOW_INVALID"):
        await_completion(lambda _: run, NEW_CONTROLLER, 1, polls=1)
