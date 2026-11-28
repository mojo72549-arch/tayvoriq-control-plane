"""A spent production attempt still gets an authenticated, read-only diagnosis."""
import base64
import copy
import hashlib
import io
import json
from pathlib import Path
import sys
import subprocess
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


def native_duration_case():
    """Bind a synthetic new diagnostic to the retained real failure contract."""
    import tayvoriq_calibrated_native_delivery_v1 as policy
    args, evidence = fixture()
    report = evidence["files"][failure.FILES[1]]["document"]
    report["reason"] = "NATIVE_DURATION_OUTSIDE_TARGET:raw_voice:30.320000:expected=30.800000..39.200000"
    binding = {"request_id": args[1]["request_id"], "controller_run_id": args[2]["id"],
               "worker_run_id": evidence["worker"]["id"], "worker_run_attempt": 1}
    hashes = {"raw_audio_sha256": "a" * 64, "input_sha256": "b" * 64,
              "script_sha256": "c" * 64, "spoken_text_sha256": "d" * 64,
              "source_context_sha256": args[1]["source_context_sha256"]}
    transcript = "Zum Vergleich Baden Württembergs Nettokaltmiete mit der passenden Wohnungskategorie."
    asr = {"schema": "tayvoriq-native-raw-asr-v1", "raw_audio_sha256": hashes["raw_audio_sha256"],
        "input_sha256": hashes["input_sha256"], "transcript": transcript,
        "transcript_sha256": hashlib.sha256(transcript.encode()).hexdigest(),
        "offline": True, "audio_mutated": False, "expected_script_prompt_used": False, "provider_calls": 0,
        "asr_model": policy.LOCAL_CTA_MODEL, "model_revision": policy.LOCAL_CTA_MODEL_REVISION,
        "model_hashes": policy.LOCAL_CTA_MODEL_HASHES, "faster_whisper_version": policy.LOCAL_CTA_ASR_VERSION,
        "decoder": policy.LOCAL_CTA_DECODER, "runner_sha256": failure.NATIVE_UTTERANCE_RUNNER_SHA256}
    report["native_voice_failure"] = {**binding,
        "implementation_sha": evidence["files"][failure.FILES[0]]["document"]["implementation_sha"],
        "source_context_sha256": hashes["source_context_sha256"],
        "files": {"voice_chatterbox_raw.wav": {"sha256": hashes["raw_audio_sha256"]},
                  "voice_chatterbox_input.txt": {"sha256": hashes["input_sha256"]}},
        "editorial_checkpoint_contract": hashes,
        "utterance_completeness": {**binding, **hashes,
            "schema": "tayvoriq-native-utterance-completeness-v1", "status": "INCOMPLETE",
            "diagnostic_only": True, "quality_approved": False, "quality_gates_weakened": False,
            "rate_recalibration_allowed": False, "evidence": asr, "word_coverage": 0.72,
            "missing_spans": ["stiegen um vier komma sechs prozent"], "tail_present": False,
            "source_claims": {"passed": False}}}
    return args, evidence, report


def seal_report(evidence):
    row = evidence["files"][failure.FILES[1]]
    row["content_sha256"] = failure.digest(row["document"])


def test_missing_speech_takes_precedence_without_deriving_a_false_95_word_rate():
    args, evidence, report = native_duration_case()
    seal_report(evidence)
    before = copy.deepcopy((args, evidence))
    repair = route(args, evidence)
    assert repair["voice_failure_classification"] == "NATIVE_UTTERANCE_INCOMPLETE"
    assert repair["failure_code"] == "NATIVE_DURATION_OUTSIDE_TARGET"
    assert repair["voice_duration_seconds"] == 30.32 and repair["voice_completeness_state"] == "INCOMPLETE"
    assert repair["rate_recalibration_allowed"] is False
    assert repair["state"] == "RECOVERY_EXHAUSTED" and repair["next_check_at"] is None
    assert not {"verified_rate", "estimated_wpm", "decision_key", "next_implementation_sha"}.intersection(repair)
    event = build_event({"contabo_repair": repair})
    assert "ausgelassene Textteile" in event["cause"] and "30,32 Sekunden" in event["cause"]
    assert "30,8 bis 39,2 Sekunden" in event["cause"] and "kein Reparaturjob eingeplant" in event["next"]
    assert "keine neue Sprechgeschwindigkeit" in event["next"] and (args, evidence) == before


@pytest.mark.parametrize("tamper", ["absent", "raw", "input", "source", "worker", "prompt", "model",
    "runner", "transcript", "coverage", "short_span", "unverified", "rate", "malformed"])
def test_unverified_optional_speech_proof_keeps_verified_duration_and_requires_completeness_first(tamper):
    args, evidence, report = native_duration_case()
    proof = report["native_voice_failure"]["utterance_completeness"]
    if tamper == "absent":
        report.pop("native_voice_failure")
    elif tamper in {"raw", "input", "prompt", "model", "runner", "transcript"}:
        key = {"raw": "raw_audio_sha256", "input": "input_sha256", "prompt": "expected_script_prompt_used",
               "model": "model_revision", "runner": "runner_sha256", "transcript": "transcript"}[tamper]
        proof["evidence"][key] = True if tamper == "prompt" else "changed"
    elif tamper == "source":
        proof["source_context_sha256"] = "e" * 64
    elif tamper == "worker":
        proof["worker_run_id"] += 1
    elif tamper == "coverage":
        proof["word_coverage"] = True
    elif tamper == "short_span":
        proof["missing_spans"] = ["stuttgart"]
    elif tamper == "unverified":
        proof["status"] = "UNVERIFIED"
    elif tamper == "rate":
        proof["rate_recalibration_allowed"] = True
    else:
        proof["evidence"] = None
    seal_report(evidence)
    repair = route(args, evidence)
    assert repair["diagnostic_state"] == "VERIFIED" and repair["voice_completeness_state"] == "UNVERIFIED"
    assert repair["failure_code"] == "NATIVE_DURATION_OUTSIDE_TARGET" and repair["voice_duration_seconds"] == 30.32
    assert repair["rate_recalibration_allowed"] is False
    event = build_event({"contabo_repair": repair})
    assert "zuerst die vollständige Wiedergabe" in event["next"] and "ausgelassene Textteile" not in event["cause"]
    assert "kein Reparaturjob eingeplant" in event["next"]


def test_complete_diagnostic_is_not_duration_or_quality_approval_and_never_reopens_a_claim():
    args, evidence, report = native_duration_case()
    proof = report["native_voice_failure"]["utterance_completeness"]
    proof.update(status="COMPLETE", word_coverage=1.0, missing_spans=[], tail_present=True, source_claims={"passed": True})
    seal_report(evidence)
    repair = route(args, evidence)
    assert repair["voice_completeness_state"] == "COMPLETE" and repair["rate_recalibration_allowed"] is False
    assert repair["failure_code"] == "NATIVE_DURATION_OUTSIDE_TARGET" and repair["state"] == "RECOVERY_EXHAUSTED"
    assert "quality_approved" not in repair and "decision_key" not in repair
    proof["missing_spans"] = ["nicht"]
    seal_report(evidence)
    assert route(args, evidence)["voice_completeness_state"] == "UNVERIFIED"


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
    assert repair["decision_required"] == "VERIFY_SOURCE_BOUND_UTTERANCE_BEFORE_DURATION_FIX"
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


def calibrated_terminal_case():
    """A synthetic future failure with the real admitted plan and runtime report contract."""
    from test_tayvoriq_calibrated_native_integration import fixture as calibrated_fixture
    from test_tayvoriq_calibrated_native_delivery_v1 import NEXT_CONTROLLER, NEXT_WORKER
    import tayvoriq_calibrated_native_delivery_v1 as calibrated
    args, proof = calibrated_fixture()
    pointer, request, run, green, receipt = args
    claim = {**calibrated.build_calibrated_native_delivery(request, proof, green,
        controller=run["id"], worker=pointer["execution_run_id"]),
        "controller_run_id": NEXT_CONTROLLER, "worker_run_id": NEXT_WORKER, "state": "DISPATCHED"}
    request.update(calibrated_native_delivery=claim, golden_path_run_id=NEXT_CONTROLLER)
    request["contabo_handoff"].update(controller_run_id=NEXT_CONTROLLER, worker_run_id=NEXT_WORKER)
    pointer.update(schema="tayvoriq-active-production-request-v1", golden_path_run_id=NEXT_CONTROLLER,
                   execution_run_id=NEXT_WORKER, recovery_generation=0)
    run["id"] = NEXT_CONTROLLER
    receipt.update(controller_run_id=NEXT_CONTROLLER, worker_run_id=NEXT_WORKER)
    _, evidence = fixture()
    evidence["worker"]["id"] = NEXT_WORKER
    manifest, report, result = (evidence["files"][name]["document"] for name in failure.FILES)
    manifest.update(run_id=str(NEXT_CONTROLLER), execution_run_id=str(NEXT_WORKER),
                    implementation_sha=green["implementation_sha"], implementation_ref=green["implementation_sha"])
    for key in ("technical_repair_kind", "technical_decision_key", "technical_continuation_content_sha256"):
        report.pop(key)
    report.update(run_id=str(NEXT_CONTROLLER), repair_kind=calibrated.KIND,
        calibrated_delivery_kind=calibrated.KIND, calibrated_delivery_decision_key=claim["decision_key"],
        calibrated_delivery_content_sha256=failure.digest(claim),
        execution_controller_run_id=NEXT_CONTROLLER, execution_worker_run_id=NEXT_WORKER,
        reason="NATIVE_DURATION_OUTSIDE_TARGET:raw_voice:29.750000:expected=30.800000..39.200000")
    result["run_id"] = NEXT_CONTROLLER
    for row in evidence["files"].values():
        row["content_sha256"] = failure.digest(row["document"])
    return args, evidence


def test_consumed_calibrated_delivery_reads_its_new_failure_without_a_second_rate_lookup():
    args, evidence = calibrated_terminal_case()
    before = copy.deepcopy(args)
    forbidden = Mock(side_effect=AssertionError("Consumed plans must never reopen"))
    lookup = Mock(return_value=evidence)
    repair = contabo_decision(*args, diagnostics=forbidden, editorial_cpu_lookup=forbidden,
        native_rate_lookup=forbidden, terminal_failure_lookup=lookup)
    lookup.assert_called_once_with(args[0]["execution_run_id"])
    forbidden.assert_not_called()
    assert repair["state"] == "RECOVERY_EXHAUSTED" and repair["attempt_used"] is True
    assert repair["repair_kind"] == "CALIBRATED_NATIVE_EDITORIAL_DELIVERY"
    assert repair["diagnostic_state"] == "VERIFIED" and repair["voice_duration_seconds"] == 29.75
    assert "decision_key" not in repair and "calibrated_native_plan" not in repair
    assert decide(args[0], args[1], args[2], contabo=repair)["action"] == "NONE"
    event = build_event({"contabo_repair": repair})
    assert "29,75 Sekunden" in event["cause"] and "26,4" not in event["cause"]
    assert "wird geprüft" not in event["text"] and "kein Reparaturjob eingeplant" in event["next"]
    assert args == before


@pytest.mark.parametrize("field", ["calibrated_delivery_decision_key", "calibrated_delivery_content_sha256",
                                   "calibrated_delivery_kind", "original_plan_content_sha256",
                                   "original_decision_key", "execution_worker_run_id"])
def test_consumed_calibrated_delivery_requires_its_own_exact_report_binding(field):
    args, evidence = calibrated_terminal_case()
    record = evidence["files"][failure.FILES[1]]
    record["document"][field] = "wrong"
    record["content_sha256"] = failure.digest(record["document"])
    repair = contabo_decision(*args, diagnostics=Mock(side_effect=AssertionError("Wrong diagnostic route")),
        terminal_failure_lookup=lambda worker: evidence)
    assert repair["state"] == "RECOVERY_EXHAUSTED" and repair["diagnostic_state"] == "UNAVAILABLE"
    assert "failure_reason" not in repair and "decision_key" not in repair
    assert repair["decision_required"] == "RESTORE_VERIFIED_DIAGNOSTIC_EVIDENCE"


@pytest.mark.parametrize("calibrated", [False, True])
@pytest.mark.parametrize("opposite_field_index", [0, 1, 2])
@pytest.mark.parametrize("present_binding", [True, False])
def test_terminal_report_rejects_opposite_continuation_provenance_even_when_rehashed(
        calibrated, opposite_field_index, present_binding):
    args, evidence = calibrated_terminal_case() if calibrated else fixture()
    opposite_fields = (("technical_repair_kind", "technical_decision_key", "technical_continuation_content_sha256")
                       if calibrated else ("calibrated_delivery_kind", "calibrated_delivery_decision_key",
                                           "calibrated_delivery_content_sha256"))
    opposite_kind = "EDITORIAL_CPU_TECHNICAL_CONTINUATION" if calibrated else "CALIBRATED_NATIVE_EDITORIAL_DELIVERY"
    value = (opposite_kind if opposite_field_index == 0 else "a" * 64) if present_binding else None
    record = evidence["files"][failure.FILES[1]]
    record["document"][opposite_fields[opposite_field_index]] = value
    record["content_sha256"] = failure.digest(record["document"])
    with pytest.raises(failure.TerminalFailureError, match="TERMINAL_DIAGNOSTIC_REPORT_BINDING_MISMATCH"):
        failure.verify_terminal_failure(args[1], evidence, controller=args[2]["id"],
            worker=args[0]["execution_run_id"], attempt=1,
            claim_field="calibrated_native_delivery" if calibrated else "editorial_cpu_recovery")


@pytest.mark.parametrize("calibrated", [False, True])
@pytest.mark.parametrize("reason", [
    "PROVIDER_HTTP_ERROR:Authorization=Bearer_REVIEW_PLACEHOLDER signed_url=https://example.invalid/?signature=REVIEW_PLACEHOLDER",
    "REVIEW_PLACEHOLDER_SECRET_PREFIX:provider stdout contains REVIEW_PLACEHOLDER",
    "NATIVE_DURATION_OUTSIDE_TARGET:raw_voice:26.400000:expected=30.800000..39.200000:REVIEW_PLACEHOLDER",
])
def test_unrecognized_runtime_reason_stays_private_in_the_public_lifecycle_and_operator_event(calibrated, reason):
    args, evidence = calibrated_terminal_case() if calibrated else fixture()
    record = evidence["files"][failure.FILES[1]]
    record["document"]["reason"] = reason
    record["content_sha256"] = failure.digest(record["document"])
    before = copy.deepcopy(evidence)
    forbidden = Mock(side_effect=AssertionError("The spent attempt cannot reopen"))
    repair = contabo_decision(*args, diagnostics=forbidden, editorial_cpu_lookup=forbidden,
        native_rate_lookup=forbidden if calibrated else None, terminal_failure_lookup=lambda _: evidence)
    assert repair["state"] == "RECOVERY_EXHAUSTED" and repair["diagnostic_state"] == "VERIFIED"
    assert repair["failure_code"] == "TERMINAL_CONTINUATION_FAILED"
    assert repair["failure_reason"] == "TERMINAL_CONTINUATION_FAILED:details_retained_in_private_evidence"
    assert repair["failure_reason_sha256"] == hashlib.sha256(reason.encode()).hexdigest()
    assert "voice_duration_seconds" not in repair
    decision = decide(args[0], args[1], args[2], contabo=repair)
    assert decision["action"] == "NONE" and decision["state"] == "REPAIR_REQUIRED"
    public = json.dumps({"repair": repair, "decision": decision, "event": build_event(decision)})
    assert all(secret not in public for secret in ("REVIEW_PLACEHOLDER", "Authorization", "signed_url", "example.invalid"))
    assert evidence == before
    forbidden.assert_not_called()


def contents_proof(args, evidence):
    manifest = evidence["files"][failure.FILES[0]]["document"]
    return {**evidence, "schema": failure.CONTENTS_SCHEMA, "proof_source": "verified-diagnostic-artifact",
        "quality_gates_weakened": False, "controller_run_id": args[2]["id"],
        "worker_run_id": args[0]["execution_run_id"], "run_attempt": evidence["worker"]["run_attempt"],
        "request_id": args[1]["request_id"], "source_context_sha256": args[1]["source_context_sha256"],
        "implementation_sha": manifest["implementation_sha"]}


@pytest.mark.parametrize("calibrated", [False, True])
def test_verified_contents_avoids_all_cross_repository_actions_reads(monkeypatch, calibrated):
    args, evidence = calibrated_terminal_case() if calibrated else fixture()
    proof = contents_proof(args, evidence)
    response = json.dumps({"content": base64.b64encode(json.dumps(proof).encode()).decode()}).encode()
    api = Mock(return_value=response)
    monkeypatch.setattr(failure.subprocess, "check_output", api)
    lookup = lambda worker: failure.read_terminal_failure(worker, "test-token", controller=args[2]["id"])
    repair = contabo_decision(*args, diagnostics=Mock(side_effect=AssertionError("Wrong diagnostic route")),
                             terminal_failure_lookup=lookup)
    assert repair["diagnostic_state"] == "VERIFIED" and repair["state"] == "RECOVERY_EXHAUSTED"
    api.assert_called_once()
    assert api.call_args.args[0][2].endswith(f"/contents/run-status/contabo/terminal-failure/{args[2]['id']}.json?ref=main")
    assert not {"decision_key", "editorial_cpu_plan", "calibrated_native_plan"}.intersection(repair)


@pytest.mark.parametrize("field", ["controller_run_id", "worker_run_id", "run_attempt", "request_id",
                                   "source_context_sha256", "implementation_sha", "quality_gates_weakened"])
def test_untrusted_contents_metadata_cannot_replace_current_binding(monkeypatch, field):
    args, evidence = fixture()
    proof = contents_proof(args, evidence)
    proof[field] = "wrong"
    api = Mock(return_value=json.dumps({"content": base64.b64encode(json.dumps(proof).encode()).decode()}).encode())
    monkeypatch.setattr(failure.subprocess, "check_output", api)
    repair = contabo_decision(*args, diagnostics=Mock(side_effect=AssertionError("Wrong diagnostic route")),
        terminal_failure_lookup=lambda worker: failure.read_terminal_failure(worker, "test-token", controller=args[2]["id"]))
    assert repair["diagnostic_state"] == "UNAVAILABLE" and repair["state"] == "RECOVERY_EXHAUSTED"
    assert repair["diagnostic_error_code"] == "TERMINAL_DIAGNOSTIC_CONTENTS_BINDING_MISMATCH"
    api.assert_called_once()  # Invalid proof must not silently fall back.


def test_contents_document_tamper_still_fails_full_claim_verification(monkeypatch):
    args, evidence = fixture()
    proof = contents_proof(args, evidence)
    report = proof["files"][failure.FILES[1]]
    report["document"]["technical_continuation_content_sha256"] = "0" * 64
    report["content_sha256"] = failure.digest(report["document"])
    monkeypatch.setattr(failure.subprocess, "check_output", Mock(return_value=json.dumps({
        "content": base64.b64encode(json.dumps(proof).encode()).decode()}).encode()))
    repair = contabo_decision(*args, diagnostics=Mock(side_effect=AssertionError("Wrong diagnostic route")),
        terminal_failure_lookup=lambda worker: failure.read_terminal_failure(worker, "test-token", controller=args[2]["id"]))
    assert repair["diagnostic_error_code"] == "TERMINAL_DIAGNOSTIC_REPORT_BINDING_MISMATCH"
    assert "failure_reason" not in repair and "decision_key" not in repair


@pytest.mark.parametrize("scenario,expected", [
    ("contents_forbidden", "TERMINAL_DIAGNOSTIC_CONTENTS_HTTP_403"),
    ("missing_then_worker_forbidden", "TERMINAL_DIAGNOSTIC_WORKER_HTTP_403"),
    ("worker_not_found", "TERMINAL_DIAGNOSTIC_WORKER_HTTP_404"),
    ("contents_timeout", "TERMINAL_DIAGNOSTIC_CONTENTS_TIMEOUT"),
    ("contents_invalid_json", "TERMINAL_DIAGNOSTIC_CONTENTS_INVALID_JSON"),
    ("contents_invalid_base64", "TERMINAL_DIAGNOSTIC_CONTENTS_INVALID_JSON"),
])
def test_safe_specific_fetch_errors_never_persist_stderr_or_signed_urls(monkeypatch, scenario, expected):
    private = b"token=TEST_SECRET signed_url=https://example.invalid/?signature=PRIVATE (HTTP 403)"
    forbidden = subprocess.CalledProcessError(1, ["gh", "api"], stderr=private)
    missing = subprocess.CalledProcessError(1, ["gh", "api"], stderr=b"Not Found (HTTP 404)")
    scenarios = {"contents_forbidden": [forbidden], "missing_then_worker_forbidden": [missing, forbidden],
                 "worker_not_found": [missing], "contents_timeout": [subprocess.TimeoutExpired("gh", 20)],
                 "contents_invalid_json": [b"not json"], "contents_invalid_base64": [b'{"content":"!invalid!"}']}
    api = Mock(side_effect=scenarios[scenario]); monkeypatch.setattr(failure.subprocess, "check_output", api)
    kwargs = {} if scenario == "worker_not_found" else {"controller": 46170925621}
    with pytest.raises(failure.TerminalFailureError, match=expected) as error:
        failure.read_terminal_failure(46170953648, "test-token", **kwargs)
    assert str(error.value) == expected
    assert "TEST_SECRET" not in str(error.value) and "signature" not in str(error.value)
    assert api.call_count == (2 if scenario == "missing_then_worker_forbidden" else 1)
