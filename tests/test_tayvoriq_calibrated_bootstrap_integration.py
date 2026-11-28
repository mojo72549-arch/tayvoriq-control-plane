"""Real failed parent -> one separate controller child -> terminal diagnosis."""
import base64
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock
from urllib.error import HTTPError

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import tayvoriq_calibrated_bootstrap_continuation_v1 as bootstrap
import tayvoriq_contabo_handoff as handoff
import tayvoriq_contabo_recovery_decision as routing
import tayvoriq_contabo_terminal_failure as terminal
from tayvoriq_contabo_operator_event import build_event
from tayvoriq_lifecycle_controller_v1 import decide
from test_tayvoriq_editorial_cpu_integration import preparation_code, write_json

NEXT_CONTROLLER, NEXT_WORKER = 46189999001, 46189999002  # Synthetic child IDs only.
NEXT_IMPLEMENTATION = "a" * 40
NEXT_PIN = "b" * 40


def fixture():
    saved = json.loads((ROOT / "tests/fixtures/tayvoriq_calibrated_bootstrap_failure_46184954716.json").read_text())
    metadata = json.loads((ROOT / "tests/fixtures/tayvoriq_calibrated_bootstrap_controller_46184954716.json").read_text())
    request = {**saved["request"], **metadata["request_control_metadata"]}
    green = {**request["calibrated_native_delivery"]["verified_green"],
        "implementation_sha": NEXT_IMPLEMENTATION, "verification_run_id": "46189999003",
        "verification_policy_version": "recovery-contract-v14",
        "calibrated_native_bootstrap_continuation_verified": True,
        "calibrated_native_bootstrap_contract_hashes": bootstrap.bootstrap_contract_hashes()}
    contract = {"schema": bootstrap.WORKER_SCHEMA, "reusable_workflow_pin": NEXT_PIN,
        "workflow_file_sha256": hashlib.sha256((ROOT / ".github/workflows/tayvoriq-deliver-video-now.yml").read_bytes()).hexdigest(),
        "implementation_export_verified": True, "bootstrap_cli_verified": True}
    return [metadata["pointer"], request, metadata["controller"], green, metadata["receipt"]], saved["evidence"], contract


def classify(args, evidence, contract):
    forbidden = Mock(side_effect=AssertionError("Historical recovery must remain consumed"))
    lookup, readiness = Mock(return_value=evidence), Mock(return_value=contract)
    result = routing.contabo_decision(*args, diagnostics=forbidden, editorial_cpu_lookup=forbidden,
        native_rate_lookup=forbidden, terminal_failure_lookup=lookup, bootstrap_worker_contract=readiness)
    forbidden.assert_not_called()
    lookup.assert_called_once_with(args[0]["execution_run_id"])
    return result, readiness


def test_real_parent_requires_new_green_and_transport_before_one_append_only_child():
    args, evidence, contract = fixture()
    before = copy.deepcopy(args)
    decision, readiness = classify(args, evidence, contract)
    assert decision["state"] == "RETRY_ELIGIBLE" and decision["repair_kind"] == bootstrap.KIND
    assert decision["zero_generation_verified"] is True and decision["parent_local_claim_consumed"] is True
    assert decision["failure_code"] == "NATIVE_PROFILE_ACTUAL_EXECUTION_CHANGED"
    assert decision["bootstrap_native_plan"]["parent_calibrated_delivery_content_sha256"] == bootstrap.PARENT_SHA256
    readiness.assert_called_once_with()
    assert args == before
    result = decide(args[0], args[1], args[2], contabo=decision)
    assert result["action"] == "CONTABO_QUALITY_RECOVERY"
    event = build_event(result)
    assert "vor der ersten Sprecheraufnahme" in event["cause"]
    assert "kein Reparaturjob eingeplant" in event["next"] and "wird geprüft" not in event["text"]
    later = {**decision, "checked_at": "2026-11-28T23:00:00Z"}
    assert build_event({"contabo_repair": later})["id"] == event["id"]
    args[3]["calibrated_native_bootstrap_continuation_verified"] = False
    waiting, _ = classify(args, evidence, contract)
    assert waiting["state"] == "AWAITING_VERIFIED_CALIBRATED_BOOTSTRAP_FIX" and "decision_key" not in waiting
    args[3]["calibrated_native_bootstrap_continuation_verified"] = True
    waiting, _ = classify(args, evidence, {})
    assert "decision_key" not in waiting and "bootstrap_native_plan" not in waiting
    assert decide(args[0], args[1], args[2], contabo=waiting)["action"] == "NONE"


def test_actual_controller_prepares_once_binds_worker_and_preserves_all_four_parents(tmp_path, monkeypatch):
    args, evidence, contract = fixture()
    decision, _ = classify(args, evidence, contract)
    preserved = {key: copy.deepcopy(args[1][key]) for key in bootstrap.PRESERVED_FIELDS}
    request_path = tmp_path / "requests" / (args[1]["request_id"] + ".json")
    write_json(request_path, args[1])
    write_json(tmp_path / handoff.POINTER, args[0])
    write_json(tmp_path / ".github/state/tayvoriq-production-green.json", args[3])
    write_json(tmp_path / f"run-status/contabo/{bootstrap.FAILED_CONTROLLER}.json", args[4])
    monkeypatch.chdir(tmp_path)
    for key, value in {"QUALITY_PARENT_RUN_ID": str(bootstrap.FAILED_CONTROLLER), "GITHUB_RUN_ID": str(NEXT_CONTROLLER),
        "REQUEST_ID": args[1]["request_id"], "ORCHESTRATOR_DECISION_KEY": decision["decision_key"],
        "GITHUB_REPOSITORY": "mojo72549-arch/tayvoriq-control-plane", "CONTROL_TOKEN": "test-control",
        "GH_TOKEN": "test-private"}.items():
        monkeypatch.setenv(key, value)
    lookup = Mock(return_value=evidence)
    ready = Mock(return_value=contract)
    monkeypatch.setattr(terminal, "read_terminal_failure", lookup)
    monkeypatch.setattr(routing, "private_bootstrap_worker_contract", ready)
    def api(command, **kwargs):
        assert command == ["gh", "api", "repos/mojo72549-arch/tayvoriq-control-plane/actions/runs/" + str(bootstrap.FAILED_CONTROLLER)]
        return json.dumps(args[2])
    remote = Mock(side_effect=api)
    monkeypatch.setattr(subprocess, "check_output", remote)
    code = preparation_code()
    with pytest.raises(SystemExit) as done:
        exec(code, {"__name__": "__main__"})
    assert done.value.code == 0
    request, pointer = handoff.read(request_path), handoff.read(handoff.POINTER)
    child = request[bootstrap.CLAIM_FIELD]
    assert child["state"] == "DISPATCHED" and child["controller_run_id"] == NEXT_CONTROLLER and child["worker_run_id"] == 0
    assert all(request[key] == preserved[key] for key in bootstrap.PRESERVED_FIELDS)
    before = request_path.read_bytes(), handoff.POINTER.read_bytes()
    remote.reset_mock(); lookup.reset_mock(); ready.reset_mock()
    with pytest.raises(SystemExit) as repeated:
        exec(code, {"__name__": "__main__"})
    assert repeated.value.code == 0
    assert (request_path.read_bytes(), handoff.POINTER.read_bytes()) == before
    remote.assert_not_called(); lookup.assert_not_called(); ready.assert_not_called()
    monkeypatch.setenv("GITHUB_RUN_ID", str(NEXT_CONTROLLER + 1))
    with pytest.raises(AssertionError, match="QUALITY_REPAIR_ALREADY_CLAIMED"):
        exec(code, {"__name__": "__main__"})
    assert (request_path.read_bytes(), handoff.POINTER.read_bytes()) == before
    handoff.bind(request, pointer, NEXT_CONTROLLER, NEXT_WORKER, "artifact:fixture-current")
    handoff.verify(request, pointer, NEXT_CONTROLLER, NEXT_WORKER)
    assert all(request[key] == preserved[key] for key in bootstrap.PRESERVED_FIELDS)
    assert request[bootstrap.CLAIM_FIELD]["worker_run_id"] == NEXT_WORKER
    with pytest.raises(AssertionError, match="BOOTSTRAP_WORKER_ALREADY_BOUND"):
        handoff.bind(request, pointer, NEXT_CONTROLLER, NEXT_WORKER + 1, "artifact:fixture-current")


def child_failure():
    args, evidence, contract = fixture()
    decision, _ = classify(args, evidence, contract)
    child = {**decision["bootstrap_native_plan"], "state": "DISPATCHED",
             "controller_run_id": NEXT_CONTROLLER, "worker_run_id": NEXT_WORKER}
    args[1][bootstrap.CLAIM_FIELD] = child
    projected = bootstrap.project_bootstrap_delivery(args[1]["editorial_recovery"], args[1]["calibrated_native_delivery"], child,
        controller=NEXT_CONTROLLER, worker=NEXT_WORKER, worker_attempt=1,
        implementation=NEXT_IMPLEMENTATION, reusable_workflow_pin=NEXT_PIN)
    args[1]["golden_path_run_id"] = NEXT_CONTROLLER
    args[1]["contabo_handoff"].update(controller_run_id=NEXT_CONTROLLER, worker_run_id=NEXT_WORKER)
    args[0].update(golden_path_run_id=NEXT_CONTROLLER, execution_run_id=NEXT_WORKER)
    args[2]["id"] = NEXT_CONTROLLER
    args[4].update(controller_run_id=NEXT_CONTROLLER, worker_run_id=NEXT_WORKER)
    evidence.update(controller_run_id=NEXT_CONTROLLER, worker_run_id=NEXT_WORKER,
        implementation_sha=NEXT_IMPLEMENTATION, artifact_id=15279999999, artifact_digest="sha256:" + "9" * 64)
    evidence["worker"].update(id=NEXT_WORKER, updated_at="2026-11-28T23:00:00Z")
    manifest, report, result = (evidence["files"][name]["document"] for name in terminal.FILES)
    manifest.update(run_id=str(NEXT_CONTROLLER), execution_run_id=str(NEXT_WORKER),
                    implementation_sha=NEXT_IMPLEMENTATION, implementation_ref=NEXT_IMPLEMENTATION)
    report.update(run_id=str(NEXT_CONTROLLER), execution_controller_run_id=NEXT_CONTROLLER,
        execution_worker_run_id=NEXT_WORKER, calibrated_delivery_decision_key=projected["decision_key"],
        calibrated_delivery_content_sha256=terminal.digest(projected),
        bootstrap_continuation_kind=bootstrap.KIND, bootstrap_decision_key=child["decision_key"],
        bootstrap_continuation_content_sha256=terminal.digest(child),
        parent_calibrated_delivery_content_sha256=bootstrap.PARENT_SHA256,
        reason="NATIVE_DURATION_OUTSIDE_TARGET:raw_voice:29.750000:expected=30.800000..39.200000")
    result["run_id"] = NEXT_CONTROLLER
    for row in evidence["files"].values():
        row["content_sha256"] = terminal.digest(row["document"])
        row["file_sha256"] = hashlib.sha256(json.dumps(row["document"]).encode()).hexdigest()
    return args, evidence


def test_child_failure_is_diagnosed_and_can_never_open_another_retry():
    args, evidence = child_failure()
    before = copy.deepcopy(args)
    forbidden = Mock(side_effect=AssertionError("The only child is now spent"))
    decision = routing.contabo_decision(*args, diagnostics=forbidden, editorial_cpu_lookup=forbidden,
        native_rate_lookup=forbidden, bootstrap_worker_contract=forbidden, terminal_failure_lookup=lambda _: evidence)
    forbidden.assert_not_called()
    assert decision["state"] == "RECOVERY_EXHAUSTED" and decision["attempt_used"] is True
    assert decision["diagnostic_state"] == "VERIFIED" and decision["voice_duration_seconds"] == 29.75
    assert "decision_key" not in decision and "bootstrap_native_plan" not in decision
    lifecycle = decide(args[0], args[1], args[2], contabo=decision)
    assert lifecycle["action"] == "NONE" and lifecycle["state"] == "REPAIR_REQUIRED"
    event = build_event(lifecycle)
    assert "29,75" in event["cause"] and "kein Reparaturjob eingeplant" in event["next"]
    assert "vor der ersten Sprecheraufnahme" not in event["text"]
    assert args == before


@pytest.mark.parametrize("failed_step", ["Hydrate previous verified checkpoint",
    "Verify immutable implementation checkout", "Reuse persistent Contabo environment"])
def test_consumed_child_is_terminal_even_when_setup_stops_before_media(failed_step):
    args, _ = child_failure()
    args[4]["failed_step"] = failed_step
    before = copy.deepcopy(args)
    forbidden = Mock(side_effect=AssertionError("The consumed child cannot reopen recovery"))
    decision = routing.contabo_decision(*args, diagnostics=forbidden, editorial_cpu_lookup=forbidden,
        native_rate_lookup=forbidden, bootstrap_worker_contract=forbidden)
    forbidden.assert_not_called()
    assert decision["state"] == "RECOVERY_EXHAUSTED" and decision["attempt_used"] is True
    assert decision["repair_kind"] == bootstrap.KIND and decision["diagnostic_state"] == "UNAVAILABLE"
    assert "decision_key" not in decision and "bootstrap_native_plan" not in decision
    lifecycle = decide(args[0], args[1], args[2], contabo=decision)
    assert lifecycle["action"] == "NONE" and lifecycle["state"] == "REPAIR_REQUIRED"
    assert "vor der ersten Sprecheraufnahme" not in build_event(lifecycle)["text"]
    assert args == before


@pytest.mark.parametrize("field", [*bootstrap.REPORT_BINDING_FIELDS,
    "calibrated_delivery_content_sha256", "calibrated_delivery_decision_key"])
def test_child_report_requires_parent_child_and_projected_delivery_bindings(field):
    args, evidence = child_failure()
    record = evidence["files"][terminal.FILES[1]]
    record["document"][field] = "f" * 64
    record["content_sha256"] = terminal.digest(record["document"])
    result, readiness = classify(args, evidence, {})
    assert result["state"] == "RECOVERY_EXHAUSTED" and result["diagnostic_state"] == "UNAVAILABLE"
    assert "failure_reason" not in result and "decision_key" not in result
    readiness.assert_not_called()


def contents_response(text):
    raw = text.encode()
    return json.dumps({"content": base64.b64encode(raw).decode(),
        "sha": hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()}).encode()


@pytest.mark.parametrize("mode", ["valid", "missing-export", "early-export", "comment-export", "missing-cli", "mutable-pin", "bad-blob"])
def test_readiness_proves_actual_private_pin_and_scoped_export_from_root_workflow(monkeypatch, mode):
    called = (ROOT / ".github/workflows/tayvoriq-deliver-video-now.yml").read_text()
    export = '          echo "TAYVORIQ_IMPLEMENTATION_SHA=$actual" >> "$GITHUB_ENV"\n'
    if mode in {"missing-export", "early-export", "comment-export"}:
        called = called.replace(export, "")
    if mode == "early-export":
        called = called.replace('          actual=$(git -C implementation rev-parse HEAD)\n', export + '          actual=$(git -C implementation rev-parse HEAD)\n')
    elif mode == "comment-export":
        called = called.replace('          echo "Immutable implementation verified: $actual"', '          # echo "TAYVORIQ_IMPLEMENTATION_SHA=$actual" >> "$GITHUB_ENV"\n          echo "Immutable implementation verified: $actual"')
    elif mode == "missing-cli":
        called = called.replace("--calibrated-native-bootstrap-continuation", "--unrelated")
    pin = "main" if mode == "mutable-pin" else NEXT_PIN
    private = "jobs:\n  produce:\n    needs: resolve\n    uses: mojo72549-arch/tayvoriq-control-plane/.github/workflows/tayvoriq-deliver-video-now.yml@" + pin + "\n    with:\n      compute_only: true\n"
    responses = [contents_response(private), contents_response(called)]
    if mode == "bad-blob":
        bad = json.loads(responses[1]); bad["sha"] = "0" * 40; responses[1] = json.dumps(bad).encode()
    api = Mock(side_effect=lambda request, timeout: io.BytesIO(responses.pop(0)))
    opener = Mock(open=api)
    monkeypatch.setattr(routing, "build_opener", Mock(return_value=opener))
    cli = Mock(side_effect=AssertionError("Contents transport must not require gh on Contabo"))
    monkeypatch.setattr(subprocess, "check_output", cli)
    worker_ref = "c" * 40
    contract = routing.private_bootstrap_worker_contract("test-token", "mojo72549-arch/tayvoriq-control-plane", worker_ref=worker_ref)
    cli.assert_not_called()
    private_request = api.call_args_list[0].args[0]
    assert private_request.full_url == ("https://api.github.com/repos/" + routing.STUDIO
        + "/contents/" + routing.STUDIO_WORKFLOW + "?ref=" + worker_ref)
    assert private_request.get_method() == "GET" and private_request.get_header("Authorization") == "Bearer test-token"
    assert all(call.kwargs["timeout"] == 15 for call in api.call_args_list)
    if api.call_count == 2:
        public_request = api.call_args_list[1].args[0]
        assert public_request.full_url.endswith("?ref=" + NEXT_PIN)
        assert public_request.get_method() == "GET" and not public_request.has_header("Authorization")
    if mode == "valid":
        assert contract["reusable_workflow_pin"] == NEXT_PIN
        assert contract["workflow_file_sha256"] == hashlib.sha256(called.encode()).hexdigest()
        assert contract["implementation_export_verified"] is contract["bootstrap_cli_verified"] is True
        assert api.call_count == 2
    else:
        assert contract == {}


@pytest.mark.parametrize("failure", ["oversize", "http-error", "timeout"])
def test_bootstrap_contents_transport_fails_closed_without_cli(monkeypatch, failure):
    if failure == "oversize":
        response = io.BytesIO(b"x" * (routing.ARTIFACT_LIMIT + 1))
        api = Mock(return_value=response)
    else:
        error = (HTTPError("https://api.github.com", 403, "Forbidden", {}, None)
                 if failure == "http-error" else TimeoutError("request timed out"))
        api = Mock(side_effect=error)
    monkeypatch.setattr(routing, "build_opener", Mock(return_value=Mock(open=api)))
    cli = Mock(side_effect=AssertionError("No CLI fallback"))
    monkeypatch.setattr(subprocess, "check_output", cli)
    assert routing.private_bootstrap_worker_contract("private-token",
        "mojo72549-arch/tayvoriq-control-plane", worker_ref="c" * 40) == {}
    cli.assert_not_called()
    api.assert_called_once()


def test_bootstrap_contents_never_follows_a_redirect_with_the_private_token():
    request = routing.Request("https://api.github.com/repos/" + routing.STUDIO,
                              headers={"Authorization": "Bearer private-token"})
    assert routing._BootstrapContentsNoRedirect().redirect_request(
        request, None, 302, "Found", {}, "https://example.invalid/") is None
