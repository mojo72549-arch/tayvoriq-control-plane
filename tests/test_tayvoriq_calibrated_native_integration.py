"""Execute the real append-only controller and untouched-checkpoint hydration."""
import copy
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import tayvoriq_calibrated_native_delivery_v1 as calibrated
import tayvoriq_contabo_handoff as handoff
import tayvoriq_contabo_recovery_decision as routing
import tayvoriq_contabo_terminal_failure as terminal
import tayvoriq_lifecycle_controller_v1 as lifecycle
from test_tayvoriq_calibrated_native_delivery_v1 import fixture as evidence_fixture, NEXT_CONTROLLER, NEXT_WORKER
from test_tayvoriq_editorial_cpu_integration import preparation_code, workflow_run, write_json


def fixture():
    request, proof, green = evidence_fixture()
    pointer = {key: request[key] for key in ("request_id", "source_context_sha256", "contract_sha256", "approval_key")}
    pointer.update(state="ACTIVE", execution_backend="contabo_private_runner", execution_repository=handoff.STUDIO,
                   golden_path_run_id=calibrated.FAILED_CONTROLLER, execution_run_id=calibrated.FAILED_WORKER,
                   allow_recovery=False)
    run = {"id": calibrated.FAILED_CONTROLLER, "status": "completed", "conclusion": "failure", "head_branch": "main",
           "path": ".github/workflows/tayvoriq-contabo-controller.yml",
           "updated_at": proof["failed_execution"]["stopped_at"]}
    receipt = {"schema": "tayvoriq-contabo-worker-v1", "status": "FAILED",
               "controller_run_id": calibrated.FAILED_CONTROLLER, "worker_run_id": calibrated.FAILED_WORKER,
               "worker_run_attempt": 1, "request_id": request["request_id"],
               "source_context_sha256": request["source_context_sha256"],
               "failed_step": "Assert publishable production output"}
    return [pointer, request, run, green, receipt], proof


def classify(args, proof, *, ready=True):
    forbidden = Mock(side_effect=AssertionError("Historical recovery cannot be restarted"))
    result = routing.contabo_decision(*args, diagnostics=forbidden, editorial_cpu_lookup=forbidden,
        native_rate_lookup=lambda controller: proof, calibrated_native_worker_ready=lambda: ready)
    forbidden.assert_not_called()
    return result


def test_measured_rate_opens_only_the_new_plan_with_verified_code_and_worker():
    args, proof = fixture()
    before = copy.deepcopy(args[1])
    result = classify(args, proof)
    assert result["state"] == "RETRY_ELIGIBLE"
    assert result["repair_kind"] == calibrated.KIND
    assert result["original_duration_passed"] is False
    assert result["calibrated_native_plan"]["verified_rate"]["quality_approved"] is False
    assert args[1] == before
    args[3]["calibrated_native_delivery_verified"] = False
    waiting = classify(args, proof)
    assert waiting["state"] == "AWAITING_VERIFIED_CALIBRATED_NATIVE_DELIVERY"
    assert "decision_key" not in waiting
    args[3]["calibrated_native_delivery_verified"] = True
    assert classify(args, proof, ready=False)["state"] == "AWAITING_VERIFIED_CALIBRATED_NATIVE_DELIVERY"


def test_missing_or_corrupt_measurement_never_reopens_the_consumed_cpu_attempt():
    args, proof = fixture()
    assert classify(args, None)["state"] == "RECOVERY_EXHAUSTED"
    proof["quality_approved"] = True
    result = classify(args, proof)
    assert result["state"] == "CALIBRATED_NATIVE_RATE_DIAGNOSTICS_REQUIRED"
    assert result["diagnostic_error_code"]
    assert "decision_key" not in result


def test_rate_reader_uses_only_canonical_file_and_never_falls_back(monkeypatch):
    expected = ["gh", "api", "repos/" + handoff.STUDIO
                + "/contents/run-status/contabo/native-rate-proof/"
                + str(calibrated.FAILED_CONTROLLER) + "-canonical-v1.json?ref=main"]
    missing = Mock(side_effect=subprocess.CalledProcessError(1, expected))
    monkeypatch.setattr(subprocess, "check_output", missing)
    assert routing.private_native_rate_measurement(calibrated.FAILED_CONTROLLER, "test-read") == {}
    missing.assert_called_once()
    assert missing.call_args.args[0] == expected


def install_state(directory, args):
    pointer, request, run, green, receipt = args
    write_json(directory / handoff.POINTER, pointer)
    write_json(directory / "requests" / (request["request_id"] + ".json"), request)
    write_json(directory / ".github/state/tayvoriq-production-green.json", green)
    write_json(directory / f"run-status/contabo/{run['id']}.json", receipt)


def test_actual_controller_appends_once_and_preserves_all_three_consumed_claims(tmp_path, monkeypatch):
    args, proof = fixture()
    decision = classify(args, proof)
    preserved = {key: copy.deepcopy(args[1][key]) for key in calibrated.CLAIM_FIELDS}
    install_state(tmp_path, args)
    monkeypatch.chdir(tmp_path)
    for key, value in {"QUALITY_PARENT_RUN_ID": str(calibrated.FAILED_CONTROLLER), "GITHUB_RUN_ID": str(NEXT_CONTROLLER),
                       "REQUEST_ID": args[1]["request_id"], "ORCHESTRATOR_DECISION_KEY": decision["decision_key"],
                       "GITHUB_REPOSITORY": "mojo72549-arch/tayvoriq-control-plane", "CONTROL_TOKEN": "test-control",
                       "GH_TOKEN": "test-private"}.items():
        monkeypatch.setenv(key, value)
    proof_read = Mock(return_value=proof)
    monkeypatch.setattr(routing, "private_native_rate_measurement", proof_read)
    monkeypatch.setattr(routing, "private_scene_worker_ready", lambda *a, **kw: kw.get("calibrated_native") is True)
    forbidden = Mock(side_effect=AssertionError("Wrong historical route"))
    monkeypatch.setattr(routing, "private_editorial_cpu_stop", forbidden)
    monkeypatch.setattr(routing, "private_diagnostics", forbidden)
    monkeypatch.setattr(terminal, "read_terminal_failure", Mock(return_value=None))
    def api(command, **kwargs):
        assert command == ["gh", "api", "repos/mojo72549-arch/tayvoriq-control-plane/actions/runs/" + str(calibrated.FAILED_CONTROLLER)]
        return json.dumps(args[2])
    remote = Mock(side_effect=api)
    monkeypatch.setattr(subprocess, "check_output", remote)
    code = preparation_code()
    with pytest.raises(SystemExit) as complete:
        exec(code, {"__name__": "__main__"})
    assert complete.value.code == 0
    request_path = Path("requests") / (args[1]["request_id"] + ".json")
    request, pointer = handoff.read(request_path), handoff.read(handoff.POINTER)
    assert all(request[key] == preserved[key] for key in calibrated.CLAIM_FIELDS)
    operation = request["calibrated_native_delivery"]
    assert operation["state"] == "DISPATCHED" and operation["controller_run_id"] == NEXT_CONTROLLER
    assert operation["worker_run_id"] == 0 and operation["decision_key"] == decision["decision_key"]
    assert request["golden_path_run_id"] == pointer["golden_path_run_id"] == NEXT_CONTROLLER
    assert len(json.dumps({"content": base64.b64encode(request_path.read_bytes()).decode()}).encode()) < 1024 * 1024
    before = (request_path.read_bytes(), handoff.POINTER.read_bytes())
    remote.reset_mock(); proof_read.reset_mock()
    with pytest.raises(SystemExit):
        exec(code, {"__name__": "__main__"})
    assert (request_path.read_bytes(), handoff.POINTER.read_bytes()) == before
    remote.assert_not_called(); proof_read.assert_not_called(); forbidden.assert_not_called()
    monkeypatch.setenv("GITHUB_RUN_ID", str(NEXT_CONTROLLER + 1))
    with pytest.raises(AssertionError, match="QUALITY_REPAIR_ALREADY_CLAIMED"):
        exec(code, {"__name__": "__main__"})
    assert (request_path.read_bytes(), handoff.POINTER.read_bytes()) == before
    checkpoint = proof["failed_execution"]["files"][calibrated.FAILED_FILES[1]]["document"]
    write_json(Path("implementation/out/recovery-checkpoint/meta.json"), checkpoint)
    handoff.bind(request, pointer, NEXT_CONTROLLER, NEXT_WORKER, "artifact:fixture-current")
    handoff.verify(request, pointer, NEXT_CONTROLLER, NEXT_WORKER)
    assert all(request[key] == preserved[key] for key in calibrated.CLAIM_FIELDS)
    assert request["calibrated_native_delivery"]["worker_run_id"] == NEXT_WORKER
    with pytest.raises(AssertionError, match="CALIBRATED_NATIVE_WORKER_ALREADY_BOUND"):
        handoff.bind(request, pointer, NEXT_CONTROLLER, NEXT_WORKER + 1, "artifact:fixture-current")
    unused = Mock(side_effect=AssertionError("A consumed calibrated delivery cannot reopen historical plans"))
    terminal_lookup = Mock(return_value=None)
    result = routing.contabo_decision(pointer, request, {**args[2], "id": NEXT_CONTROLLER}, args[3],
        {**args[4], "controller_run_id": NEXT_CONTROLLER, "worker_run_id": NEXT_WORKER},
        diagnostics=unused, editorial_cpu_lookup=unused, native_rate_lookup=unused,
        terminal_failure_lookup=terminal_lookup)
    assert result["state"] == "RECOVERY_EXHAUSTED"
    assert result["decision_required"] == "RESTORE_VERIFIED_DIAGNOSTIC_EVIDENCE"
    assert result["diagnostic_state"] == "UNAVAILABLE"
    terminal_lookup.assert_called_once_with(NEXT_WORKER)
    unused.assert_not_called()


def test_actual_lifecycle_reads_full_contents_proof_and_emits_only_small_scalar_outputs(tmp_path, monkeypatch, capsys):
    args, proof = fixture()
    args[0].update(schema="tayvoriq-active-production-request-v1",
                   recovery_generation=args[1].get("recovery_generation", 0))
    install_state(tmp_path, args)
    monkeypatch.chdir(tmp_path)
    output = tmp_path / "github-output"
    decision_file = tmp_path / "full-lifecycle-decision.json"
    for key, value in {"GITHUB_OUTPUT": str(output), "GITHUB_REPOSITORY": "mojo72549-arch/tayvoriq-control-plane",
                       "STUDIO_READ_TOKEN": "test-private-read", "SIGNAL_RUN_ID": "", "SIGNAL_RUN_ATTEMPT": "",
                       "EVENT_WORKFLOW": "TAYVORIQ Production Green Promoter", "EVENT_RUN_ID": "123456"}.items():
        monkeypatch.setenv(key, value)
    proof_raw = json.dumps(proof, ensure_ascii=False, separators=(",", ":")).encode()
    contents_response = json.dumps({"content": base64.b64encode(proof_raw).decode()})
    expected_path = ("repos/" + handoff.STUDIO + "/contents/run-status/contabo/native-rate-proof/"
                     + str(calibrated.FAILED_CONTROLLER) + "-canonical-v1.json?ref=main")
    terminal_path = ("repos/" + handoff.STUDIO + "/contents/run-status/contabo/terminal-failure/"
                     + str(calibrated.FAILED_CONTROLLER) + ".json?ref=main")
    worker_path = "repos/" + handoff.STUDIO + "/actions/runs/" + str(calibrated.FAILED_WORKER)
    calls = []
    def command(argv, **kwargs):
        calls.append(argv)
        if argv == ["gh", "api", expected_path]:
            assert kwargs["env"]["GH_TOKEN"] == "test-private-read"
            return contents_response
        if argv == ["gh", "api", terminal_path]:
            raise subprocess.CalledProcessError(1, argv, stderr=b"Not Found (HTTP 404)")
        if argv == ["gh", "api", worker_path]:
            raise subprocess.CalledProcessError(1, argv, stderr=b"Forbidden (HTTP 403)")
        assert argv == ["git", "log", "-1", "--format=%H", "--", "tools", "scripts", ".github/workflows"]
        return "f" * 40
    monkeypatch.setattr(subprocess, "check_output", command)
    monkeypatch.setattr(lifecycle, "api", lambda path: {"workflow_runs": []} if "/workflows/" in path else args[2])
    monkeypatch.setattr(lifecycle, "private_scene_worker_ready", lambda *a, **k: k.get("calibrated_native") is True)
    monkeypatch.setattr(lifecycle, "followup", lambda: None)
    monkeypatch.setattr(lifecycle, "research_lifecycle", lambda result: result)
    monkeypatch.setattr(lifecycle, "Path", lambda path: decision_file if
        str(path) == "/tmp/tayvoriq-lifecycle-decision.json" else Path(path))
    lifecycle.main()
    capsys.readouterr()
    result = json.loads(decision_file.read_text())
    assert result["action"] == "CONTABO_QUALITY_RECOVERY"
    assert result["contabo_repair"]["calibrated_native_plan"]["rate_measurement_proof"] == proof
    assert result["contabo_repair"]["diagnostic_state"] == "VERIFIED"
    assert "diagnostic_error_code" not in result["contabo_repair"]
    assert calls.count(["gh", "api", expected_path]) == 1
    assert calls.count(["gh", "api", terminal_path]) == 1
    assert calls.count(["gh", "api", worker_path]) == 1
    values = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert values["decision_key"] == result["decision_key"]
    assert "contabo_repair" not in values and "rate_measurement_proof" not in values
    assert len(output.read_text().encode("utf-16-le")) < 4096
    assert len(contents_response.encode()) < 1024 * 1024
    request = copy.deepcopy(args[1])
    request["calibrated_native_delivery"] = {**result["contabo_repair"]["calibrated_native_plan"],
        "controller_run_id": NEXT_CONTROLLER, "worker_run_id": NEXT_WORKER, "state": "DISPATCHED"}
    request_raw = json.dumps(request, ensure_ascii=False, indent=2).encode()
    request_contents_bytes = len(json.dumps({"content": base64.b64encode(request_raw).decode()}).encode())
    assert request_contents_bytes < 1024 * 1024


def hydration_case(tmp_path, tamper=None):
    args, proof = fixture()
    operation = {**classify(args, proof)["calibrated_native_plan"], "controller_run_id": NEXT_CONTROLLER,
                 "worker_run_id": NEXT_WORKER, "state": "DISPATCHED"}
    request = args[1]
    request.update(golden_path_run_id=NEXT_CONTROLLER, calibrated_native_delivery=operation)
    implementation = tmp_path / "implementation"
    tools = implementation / "tools"
    tools.mkdir(parents=True)
    for name in calibrated.SHARED_FILES:
        shutil.copy2(ROOT / "tools" / name, tools / name)
    (tools / "tayvoriq_recovery_checkpoint_v1.py").write_text(
        "from pathlib import Path\nPath('migration-ran').touch()\nraise SystemExit('UNAUTHORIZED_MIGRATION')\n")
    checkpoint = implementation / "out/recovery-checkpoint"
    (checkpoint / "job").mkdir(parents=True)
    (checkpoint / "job/parent-sentinel").write_bytes(b"immutable original checkpoint\n")
    meta = copy.deepcopy(proof["failed_execution"]["files"][calibrated.FAILED_FILES[1]]["document"])
    if tamper == "checkpoint":
        meta["run_id"] = str(calibrated.FAILED_CONTROLLER)
    write_json(checkpoint / "meta.json", meta)
    before = {str(p.relative_to(checkpoint)): p.read_bytes() for p in checkpoint.rglob("*") if p.is_file()}
    if tamper == "contract":
        request["contract_sha256"] = "f" * 64
    if tamper == "consumed_claim":
        request["editorial_cpu_recovery"]["state"] = "RESET"
    request_path = tmp_path / "request.json"
    write_json(request_path, request)
    binary_dir = tmp_path / "bin"
    binary_dir.mkdir()
    git = binary_dir / "git"
    git.write_text("#!/usr/bin/env python3\nimport os,sys\nfrom pathlib import Path\n"
        "if sys.argv[1:] == ['rev-parse','HEAD']: print(os.environ['FIXTURE_IMPLEMENTATION'])\n"
        "elif sys.argv[1:4] == ['-C','..','show']: print(Path(os.environ['FIXTURE_REQUEST']).read_text())\n"
        "else: raise SystemExit('UNEXPECTED_GIT_CALL')\n")
    git.chmod(0o755)
    env = {**os.environ, "PATH": str(binary_dir) + os.pathsep + os.environ["PATH"],
           "FIXTURE_REQUEST": str(request_path), "FIXTURE_IMPLEMENTATION": args[3]["implementation_sha"],
           "TAYVORIQ_EXECUTION_BACKEND": "contabo_private_runner", "SOURCE_REQUEST_ID_PIN": request["request_id"],
           "SOURCE_CONTEXT_SHA256": request["source_context_sha256"], "GITHUB_RUN_ID": str(NEXT_WORKER),
           "GITHUB_RUN_ATTEMPT": "1", "TAYVORIQ_PRODUCTION_RUN_ID": str(NEXT_CONTROLLER),
           "GITHUB_ENV": str(tmp_path / "env"), "GITHUB_OUTPUT": str(tmp_path / "outputs"),
           "REVIEW_REPAIR_OF": "", "REVIEW_CACHE_HIT": "false"}
    if tamper == "worker": env["GITHUB_RUN_ID"] = str(NEXT_WORKER + 1)
    if tamper == "source": env["SOURCE_CONTEXT_SHA256"] = "f" * 64
    if tamper == "attempt": env["GITHUB_RUN_ATTEMPT"] = "2"
    result = subprocess.run(["bash", "-c", workflow_run("tayvoriq-deliver-video-now.yml", step_id="hydrate_recovery")],
                            cwd=implementation, env=env, text=True, capture_output=True, timeout=15)
    assert before == {str(p.relative_to(checkpoint)): p.read_bytes() for p in checkpoint.rglob("*") if p.is_file()}
    assert not (implementation / "migration-ran").exists()
    return implementation, request, result


def test_actual_hydration_transports_new_authority_and_preserves_original_plan(tmp_path):
    implementation, request, result = hydration_case(tmp_path)
    assert result.returncode == 0, result.stderr
    target = implementation / "out/control-plane"
    assert json.loads((target / "editorial-repair-plan.json").read_text()) == request["editorial_recovery"]
    assert json.loads((target / "calibrated-native-delivery.json").read_text()) == request["calibrated_native_delivery"]
    assert not (target / "editorial-cpu-continuation.json").exists()
    assert "TAYVORIQ_AUTHORIZED_CALIBRATED_NATIVE_DELIVERY=" in (tmp_path / "env").read_text()
    # Full evidence travels in these files, not through GitHub's UTF-16-sized
    # output quota or an environment/command argument.
    assert len((tmp_path / "env").read_bytes()) < 512
    assert len((tmp_path / "outputs").read_bytes()) < 128


@pytest.mark.parametrize("tamper", ["checkpoint", "contract", "consumed_claim", "worker", "source", "attempt"])
def test_actual_hydration_rejects_changed_lineage_or_repeat_worker_before_provider(tmp_path, tamper):
    _, _, result = hydration_case(tmp_path, tamper)
    assert result.returncode != 0


@pytest.mark.parametrize("failed", [False, True])
@pytest.mark.parametrize("bootstrap", [False, True])
def test_actual_runtime_shell_forwards_separate_delivery_and_cleans_observer(tmp_path, failed, bootstrap):
    implementation = tmp_path / "implementation"
    (implementation / "tools").mkdir(parents=True)
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools/tayvoriq_live_progress_collector.py").write_text(
        "import os,time\nfrom pathlib import Path\nPath('out/observer-started').write_text(str(os.getpid()))\n"
        "while True: time.sleep(.02)\n")
    adapter = implementation / "tools/tayvoriq_editorial_checkpoint_repair_v1.py"
    adapter.write_text("import json,sys,time\nfrom pathlib import Path\n"
        "for _ in range(80):\n"
        " if Path('out/observer-started').exists(): break\n"
        " time.sleep(.025)\n"
        "else: raise SystemExit('MISSING_REAL_OBSERVER')\n"
        "Path('out/adapter-args.json').write_text(json.dumps(sys.argv[1:]))\n"
        "Path('out/tayvoriq-self-heal/report.json').write_text(json.dumps({'state': "
        + repr("PUBLISHABLE_OUTPUT_RETRY_REQUIRED" if failed else "SUCCESS") + "}))\n"
        "raise SystemExit(" + ("24" if failed else "0") + ")\n")
    original_path = "out/control-plane/original plan.json"
    delivery_path = "out/control-plane/calibrated native delivery.json"
    env = {**os.environ, "TAYVORIQ_AUTHORIZED_EDITORIAL_PLAN": original_path,
           "TAYVORIQ_AUTHORIZED_CALIBRATED_NATIVE_DELIVERY": delivery_path,
           "RUNNER_TEMP": str(tmp_path), "TAYVORIQ_PRODUCTION_RUN_ID": str(NEXT_CONTROLLER),
           "GITHUB_RUN_ATTEMPT": "1", "TAYVORIQ_CONTABO_CONTROLLER_TIMEOUT_SECONDS": "5",
           "RESTORED_CHECKPOINT": "false", "GITHUB_OUTPUT": str(tmp_path / "outputs")}
    env.pop("TAYVORIQ_AUTHORIZED_EDITORIAL_CPU_CONTINUATION", None)
    env.pop("TAYVORIQ_AUTHORIZED_CALIBRATED_NATIVE_BOOTSTRAP_CONTINUATION", None)
    bootstrap_path = "out/control-plane/bootstrap continuation.json"
    if bootstrap:
        env["TAYVORIQ_AUTHORIZED_CALIBRATED_NATIVE_BOOTSTRAP_CONTINUATION"] = bootstrap_path
    result = subprocess.run(["bash", "-c", workflow_run("tayvoriq-deliver-video-now.yml", step_id="controller")],
                            cwd=implementation, env=env, text=True, capture_output=True, timeout=8)
    assert result.returncode == 0, result.stderr
    argv = json.loads((implementation / "out/adapter-args.json").read_text())
    assert argv[argv.index("--plan") + 1] == original_path
    assert argv[argv.index("--calibrated-native-delivery") + 1] == delivery_path
    assert argv.count("--calibrated-native-delivery") == 1
    assert "--technical-continuation" not in argv
    if bootstrap:
        assert argv.count("--calibrated-native-bootstrap-continuation") == 1
        assert argv[argv.index("--calibrated-native-bootstrap-continuation") + 1] == bootstrap_path
    else:
        assert "--calibrated-native-bootstrap-continuation" not in argv
    assert argv[argv.index("--run-id") + 1] == str(NEXT_CONTROLLER)
    output = (tmp_path / "outputs").read_text()
    assert ("process_exit=24" if failed else "process_exit=0") in output
    assert ("reusable_master=false" if failed else "reusable_master=true") in output
    assert len(output.encode("utf-16-le")) < 512
    assert (tmp_path / f"tayvoriq-editorial-observer-{NEXT_CONTROLLER}-1.stop").is_file()
    pid = int((implementation / "out/observer-started").read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)

