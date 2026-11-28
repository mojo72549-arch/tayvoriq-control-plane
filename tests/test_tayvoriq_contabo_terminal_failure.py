"""A spent production attempt still gets an authenticated, read-only diagnosis."""
import copy
import hashlib
import io
import json
from pathlib import Path
import sys
from unittest.mock import Mock
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import tayvoriq_contabo_terminal_failure as failure
from tayvoriq_contabo_recovery_decision import contabo_decision
from tayvoriq_contabo_operator_event import build_event
from tayvoriq_lifecycle_controller_v1 import decide


def fixture():
    data = json.loads((ROOT / "tests/fixtures/tayvoriq_consumed_cpu_failure_46170953648.json").read_text())
    request = data["request"]
    pointer = {key: request[key] for key in ("request_id", "source_context_sha256", "contract_sha256", "approval_key")}
    pointer.update(schema="tayvoriq-active-production-request-v1", state="ACTIVE", recovery_generation=0,
        execution_backend="contabo_private_runner", execution_repository="mojo72549-arch/shorts-agent-studio",
        golden_path_run_id=46170925621, execution_run_id=46170953648, allow_recovery=False)
    run = {"id": 46170925621, "status": "completed", "conclusion": "failure", "head_branch": "main",
           "path": ".github/workflows/tayvoriq-contabo-controller.yml", "updated_at": "2026-11-28T17:39:22Z"}
    return [pointer, request, run, {}, data["receipt"]], data["evidence"]


def route(args, evidence):
    legacy = Mock(side_effect=AssertionError("The old checkpoint is not new terminal evidence"))
    lookup = Mock(return_value=evidence)
    result = contabo_decision(*args, diagnostics=legacy, editorial_cpu_lookup=legacy,
                             terminal_failure_lookup=lookup)
    lookup.assert_called_once_with(46170953648)
    legacy.assert_not_called()
    return result


def test_real_consumed_worker_keeps_retry_closed_but_records_the_new_duration_failure():
    args, evidence = fixture()
    before = copy.deepcopy(args)
    repair = route(args, evidence)
    assert repair["state"] == "RECOVERY_EXHAUSTED" and repair["attempt_used"] is True
    assert repair["diagnostic_state"] == "VERIFIED"
    assert repair["failure_code"] == "NATIVE_DURATION_OUTSIDE_TARGET"
    assert repair["voice_duration_seconds"] == 26.4
    assert repair["minimum_voice_duration_seconds"] == 30.8
    assert repair["maximum_voice_duration_seconds"] == 39.2
    assert repair["decision_required"] == "VERIFY_SOURCE_BOUND_VOICE_DURATION_FIX"
    assert repair["failure_evidence"]["artifact_id"] == 15273509780
    assert repair["failure_evidence"]["worker_run_attempt"] == 1
    assert repair["owner"] == "TAYVORIQ-Produktionstechnik" and repair["next_check_at"] is None
    assert not {"decision_key", "editorial_cpu_plan", "next_implementation_sha"}.intersection(repair)
    result = decide(args[0], args[1], args[2], contabo=repair)
    assert result["action"] == "NONE" and result["state"] == "REPAIR_REQUIRED"
    event = build_event(result)
    assert "26,4 Sekunden" in event["cause"] and "30,8 bis 39,2 Sekunden" in event["cause"]
    assert "Rechenzeitlimit" not in event["text"] and "wird geprüft" not in event["text"]
    assert "kein Reparaturjob eingeplant" in event["next"]
    assert event["user_action_required"] is False
    repeated = route(args, evidence)
    assert build_event({"contabo_repair": repeated})["id"] == event["id"]
    assert args == before


@pytest.mark.parametrize("tamper", ["worker", "attempt", "request", "source", "implementation", "claim", "report_hash", "quality"])
def test_unrelated_or_changed_new_evidence_cannot_be_presented_as_verified(tamper):
    args, evidence = fixture()
    manifest = evidence["files"][failure.FILES[0]]["document"]
    report = evidence["files"][failure.FILES[1]]["document"]
    if tamper == "worker":
        evidence["worker"]["id"] = 46167059868
    elif tamper == "attempt":
        evidence["worker"]["run_attempt"] = 2
    elif tamper == "request":
        report["request_id"] = "unrelated-request"
    elif tamper == "source":
        report["source_context_sha256"] = "0" * 64
    elif tamper == "implementation":
        manifest["implementation_sha"] = "0" * 40
    elif tamper == "claim":
        report["technical_continuation_content_sha256"] = "0" * 64
    elif tamper == "quality":
        report["quality_gates_weakened"] = True
    else:
        report["reason"] = "STALE_PARENT_TIMEOUT"
    if tamper != "report_hash":
        for row in evidence["files"].values():
            row["content_sha256"] = failure.digest(row["document"])
    repair = route(args, evidence)
    assert repair["state"] == "RECOVERY_EXHAUSTED"
    assert repair["diagnostic_state"] == "UNAVAILABLE" and "failure_reason" not in repair
    assert repair["diagnostic_error_code"].startswith("TERMINAL_DIAGNOSTIC_")
    assert repair["decision_required"] == "RESTORE_VERIFIED_DIAGNOSTIC_EVIDENCE"
    event = build_event({"contabo_repair": repair})
    assert "26,4" not in event["text"] and "wird geprüft" not in event["text"]
    assert "noch nicht verifiziert" in event["cause"]


def test_missing_diagnostics_does_not_grant_another_attempt_or_invent_work():
    args, _ = fixture()
    repair = route(args, None)
    assert repair["state"] == "RECOVERY_EXHAUSTED" and repair["attempt_used"] is True
    assert repair["diagnostic_error_code"] == "TERMINAL_DIAGNOSTIC_EVIDENCE_MISSING"
    assert repair["next_check_at"] is None and "decision_key" not in repair


@pytest.mark.parametrize("corrupt_digest", [False, True])
def test_private_transport_reads_the_current_attempt_and_verifies_archive_digest(monkeypatch, corrupt_digest):
    _, evidence = fixture()
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name, row in evidence["files"].items():
            archive.writestr(name, json.dumps(row["document"]))
    payload = stream.getvalue()
    artifact = {"id": 15273509780, "name": "tayvoriq-x-diagnostics-46170953648-attempt-1", "expired": False,
                "size_in_bytes": len(payload), "workflow_run": {"id": 46170953648},
                "digest": "sha256:" + ("0" * 64 if corrupt_digest else hashlib.sha256(payload).hexdigest())}
    calls = []
    def api(command, **kwargs):
        calls.append(command)
        path = command[2]
        if path.endswith("/actions/runs/46170953648"):
            return json.dumps(evidence["worker"]).encode()
        if "/artifacts?name=" in path:
            return json.dumps({"artifacts": [artifact]}).encode()
        assert path.endswith("/actions/artifacts/15273509780/zip")
        return payload
    monkeypatch.setattr(failure.subprocess, "check_output", api)
    if corrupt_digest:
        with pytest.raises(failure.TerminalFailureError, match="ARTIFACT_DIGEST_MISMATCH"):
            failure.read_terminal_failure(46170953648, "test-token")
    else:
        read = failure.read_terminal_failure(46170953648, "test-token")
        assert read["files"][failure.FILES[1]]["document"] == evidence["files"][failure.FILES[1]]["document"]
    assert len(calls) == 3
    assert all(command[:2] == ["gh", "api"] and "--method" not in command for command in calls)
