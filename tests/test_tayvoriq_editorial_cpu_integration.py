"""Exercise actual CPU-continuation routing, durable binding and workflow code."""
import copy
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from unittest.mock import Mock

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import tayvoriq_editorial_cpu_continuation as cpu
import tayvoriq_contabo_handoff as handoff
import tayvoriq_contabo_recovery_decision as routing

FAILED_CONTROLLER = 46167029464
FAILED_WORKER = 46167059868
NEXT_CONTROLLER = 46170000001
NEXT_WORKER = 46170000002


def fixture():
    data = json.loads((ROOT / "tests/fixtures/tayvoriq_editorial_cpu_continuation_46167059868.json").read_text())
    request, proof = data["request"], data["proof"]
    request.update(approval_key="fixture-approved-source", approved_at="2026-11-28T11:22:38Z",
                   telegram_message_id=3888, quality_gates_weakened=False)
    request["contabo_handoff"] = {"schema": "tayvoriq-contabo-handoff-v1", "controller_run_id": FAILED_CONTROLLER,
        "worker_run_id": FAILED_WORKER, "execution_repository": handoff.STUDIO,
        "source_context_sha256": request["source_context_sha256"], "contract_sha256": request["contract_sha256"],
        "quality_gates_weakened": False}
    pointer = {key: request[key] for key in ("request_id", "source_context_sha256", "contract_sha256", "approval_key")}
    pointer.update(state="ACTIVE", execution_backend="contabo_private_runner", execution_repository=handoff.STUDIO,
                   golden_path_run_id=FAILED_CONTROLLER, execution_run_id=FAILED_WORKER, allow_recovery=False)
    run = {"id": FAILED_CONTROLLER, "status": "completed", "conclusion": "failure", "head_branch": "main",
           "path": ".github/workflows/tayvoriq-contabo-controller.yml", "updated_at": "2026-11-28T17:02:22Z"}
    green = {"schema": "tayvoriq-production-green-v1", "implementation_repository": handoff.STUDIO,
             "implementation_sha": "a" * 40, "verification_run_id": "123456", "full_preflight_passed": True,
             "editorial_checkpoint_repair_verified": True, "editorial_cpu_budget_verified": True,
             "quality_gates_weakened": False, "editorial_contract_hashes": cpu.shared_contract_hashes(),
             "editorial_cpu_budget_contract": dict(cpu.RUNTIME_BUDGET_CONTRACT)}
    receipt = {"schema": "tayvoriq-contabo-worker-v1", "status": "FAILED", "controller_run_id": FAILED_CONTROLLER,
               "worker_run_id": FAILED_WORKER, "worker_run_attempt": 1, "request_id": request["request_id"],
               "source_context_sha256": request["source_context_sha256"],
               "failed_step": "Assert publishable production output"}
    return [pointer, request, run, green, receipt], proof


def classify(args, proof, *, ready=True):
    legacy = Mock(side_effect=AssertionError("Legacy diagnostics must not consume the preserved older checkpoint"))
    lookup = Mock(return_value=proof)
    result = routing.contabo_decision(*args, diagnostics=legacy, editorial_cpu_lookup=lookup,
                                     editorial_cpu_worker_ready=lambda: ready)
    legacy.assert_not_called()
    return result


def workflow_run(filename, *, step_id=None, name=None):
    workflow = yaml.safe_load((ROOT / ".github/workflows" / filename).read_text())
    steps = workflow["jobs"]["orchestrate"]["steps"]
    return next(step["run"] for step in steps if
                (step_id is not None and step.get("id") == step_id) or (name and step.get("name") == name))


def preparation_code():
    shell = workflow_run("tayvoriq-contabo-controller.yml", name="Record actual Contabo handoff preparation")
    match = re.search(r"PYTHONPATH=tools python3 - <<'PY'\n(.*?)\nPY\n", shell, re.S)
    assert match, "Actual controller preparation heredoc was not found"
    return compile(match.group(1), "actual-controller-preparation", "exec")


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def install_state(directory, args):
    pointer, request, run, green, receipt = args
    write_json(directory / handoff.POINTER, pointer)
    write_json(directory / "requests" / (request["request_id"] + ".json"), request)
    write_json(directory / ".github/state/tayvoriq-production-green.json", green)
    write_json(directory / f"run-status/contabo/{run['id']}.json", receipt)


def test_actual_cpu_stop_enters_separate_verified_route_without_legacy_diagnostics():
    args, proof = fixture()
    original_request = copy.deepcopy(args[1])
    result = classify(args, proof)
    assert result["state"] == "RETRY_ELIGIBLE"
    assert result["repair_kind"] == cpu.KIND
    assert result["editorial_cpu_plan"]["original_plan_content_sha256"] == cpu.digest(args[1]["editorial_recovery"])
    assert result["decision_key"] == result["editorial_cpu_plan"]["decision_key"]
    assert result["next_implementation_sha"] == args[3]["implementation_sha"]
    assert args[1] == original_request


@pytest.mark.parametrize("unready", ["capability", "shared_module", "worker_pin", "same_implementation"])
def test_verified_cpu_failure_waits_for_both_green_and_actual_worker_capability(unready):
    args, proof = fixture()
    if unready == "capability":
        args[3]["editorial_cpu_budget_verified"] = False
    elif unready == "shared_module":
        args[3]["editorial_contract_hashes"][cpu.SHARED_FILES[-1]] = "0" * 64
    elif unready == "same_implementation":
        args[3]["implementation_sha"] = proof["implementation_sha"]
    result = classify(args, proof, ready=unready != "worker_pin")
    assert result["state"] == "AWAITING_VERIFIED_EDITORIAL_CPU_FIX"
    assert "editorial_cpu_plan" not in result
    assert "decision_key" not in result


@pytest.mark.parametrize("invalid", ["missing", "stale_attempt", "tampered_document", "already_claimed"])
def test_missing_stale_tampered_or_consumed_cpu_proof_never_authorizes_a_second_dispatch(invalid):
    args, proof = fixture()
    if invalid == "missing":
        proof = None
    elif invalid == "stale_attempt":
        args[4]["worker_run_attempt"] = 2
    elif invalid == "tampered_document":
        proof["files"][cpu.FILES[0]]["document"]["execution_run_id"] = "999"
    else:
        args[1]["editorial_cpu_recovery"] = {"repair_kind": cpu.KIND, "controller_run_id": NEXT_CONTROLLER,
                                            "state": "DISPATCHED"}
    result = classify(args, proof)
    assert result["state"] != "RETRY_ELIGIBLE"
    assert "editorial_cpu_plan" not in result
    if invalid in {"stale_attempt", "tampered_document"}:
        assert result["diagnostic_error_code"].startswith("CPU_")
    if invalid == "already_claimed":
        assert result["state"] == "RECOVERY_EXHAUSTED"


def test_real_controller_preparation_claims_once_and_preserves_original_editorial_records(tmp_path, monkeypatch):
    args, proof = fixture()
    decision = classify(args, proof)
    original = copy.deepcopy(args[1]["editorial_recovery"])
    install_state(tmp_path, args)
    monkeypatch.chdir(tmp_path)
    for key, value in {"QUALITY_PARENT_RUN_ID": str(FAILED_CONTROLLER), "GITHUB_RUN_ID": str(NEXT_CONTROLLER),
                       "REQUEST_ID": args[1]["request_id"], "ORCHESTRATOR_DECISION_KEY": decision["decision_key"],
                       "GITHUB_REPOSITORY": "mojo72549-arch/tayvoriq-control-plane", "CONTROL_TOKEN": "test-control",
                       "GH_TOKEN": "test-private"}.items():
        monkeypatch.setenv(key, value)
    private = Mock(return_value=proof)
    monkeypatch.setattr(routing, "private_editorial_cpu_stop", private)
    monkeypatch.setattr(routing, "private_scene_worker_ready", lambda *a, **kw: kw.get("editorial_cpu") is True)
    monkeypatch.setattr(routing, "private_diagnostics", Mock(side_effect=AssertionError("Wrong diagnostic route")))

    def api(command, **kwargs):
        assert command == ["gh", "api", "repos/mojo72549-arch/tayvoriq-control-plane/actions/runs/" + str(FAILED_CONTROLLER)]
        return json.dumps(args[2])

    remote = Mock(side_effect=api)
    monkeypatch.setattr(subprocess, "check_output", remote)
    code = preparation_code()
    with pytest.raises(SystemExit) as finished:
        exec(code, {"__name__": "__main__"})
    assert finished.value.code == 0
    request_path = Path("requests") / (args[1]["request_id"] + ".json")
    request, pointer = handoff.read(request_path), handoff.read(handoff.POINTER)
    assert request["quality_recovery"] == request["editorial_recovery"] == original
    technical = request["editorial_cpu_recovery"]
    assert technical["state"] == "DISPATCHED" and technical["controller_run_id"] == NEXT_CONTROLLER
    assert technical["worker_run_id"] == 0 and technical["decision_key"] == decision["decision_key"]
    assert request["golden_path_run_id"] == pointer["golden_path_run_id"] == NEXT_CONTROLLER
    assert pointer["execution_run_id"] is None and pointer["allow_recovery"] is False
    assert FAILED_CONTROLLER in request["previous_golden_path_run_ids"]
    assert technical["checkpoint_content_sha256"] == original["checkpoint_content_sha256"]
    snapshot = (request_path.read_bytes(), handoff.POINTER.read_bytes())
    remote.reset_mock()
    private.reset_mock()
    with pytest.raises(SystemExit) as repeated:
        exec(code, {"__name__": "__main__"})
    assert repeated.value.code == 0
    assert (request_path.read_bytes(), handoff.POINTER.read_bytes()) == snapshot
    remote.assert_not_called()
    private.assert_not_called()
    monkeypatch.setenv("GITHUB_RUN_ID", str(NEXT_CONTROLLER + 10))
    with pytest.raises(AssertionError, match="QUALITY_REPAIR_ALREADY_CLAIMED"):
        exec(code, {"__name__": "__main__"})
    assert (request_path.read_bytes(), handoff.POINTER.read_bytes()) == snapshot

    # Actual handoff binds only the new technical worker. The old checkpoint's
    # ownership is independently retained in the handoff provenance.
    checkpoint_path = Path("implementation/out/recovery-checkpoint/meta.json")
    write_json(checkpoint_path, proof["files"][cpu.FILES[1]]["document"])
    checkpoint_bytes = checkpoint_path.read_bytes()
    handoff.bind(request, pointer, NEXT_CONTROLLER, NEXT_WORKER, "artifact:current-controller")
    handoff.verify(request, pointer, NEXT_CONTROLLER, NEXT_WORKER)
    assert request["editorial_cpu_recovery"]["worker_run_id"] == NEXT_WORKER
    assert request["quality_recovery"] == request["editorial_recovery"] == original
    assert request["contabo_handoff"]["checkpoint_parent"]["run_id"] == original["parent_run_id"]
    assert checkpoint_path.read_bytes() == checkpoint_bytes
    with pytest.raises(AssertionError, match="TECHNICAL_WORKER_ALREADY_BOUND"):
        handoff.bind(request, pointer, NEXT_CONTROLLER, NEXT_WORKER + 1, "artifact:current-controller")

    current_run = {**args[2], "id": NEXT_CONTROLLER}
    current_receipt = {**args[4], "controller_run_id": NEXT_CONTROLLER, "worker_run_id": NEXT_WORKER}
    unused = Mock(side_effect=AssertionError("Old checkpoint evidence cannot describe the new failure"))
    terminal_lookup = Mock(return_value=None)
    result = routing.contabo_decision(pointer, request, current_run, args[3], current_receipt,
                                     diagnostics=unused, editorial_cpu_lookup=unused,
                                     terminal_failure_lookup=terminal_lookup)
    assert result["state"] == "RECOVERY_EXHAUSTED"
    assert result["decision_required"] == "RESTORE_VERIFIED_DIAGNOSTIC_EVIDENCE"
    assert result["diagnostic_state"] == "UNAVAILABLE"
    terminal_lookup.assert_called_once_with(NEXT_WORKER)
    unused.assert_not_called()


def hydration_case(tmp_path, *, tamper=None):
    args, proof = fixture()
    decision = classify(args, proof)
    request = args[1]
    technical = {**decision["editorial_cpu_plan"], "controller_run_id": NEXT_CONTROLLER,
                 "worker_run_id": NEXT_WORKER, "state": "DISPATCHED"}
    request.update(golden_path_run_id=NEXT_CONTROLLER, editorial_cpu_recovery=technical)
    implementation = tmp_path / "implementation"
    tools = implementation / "tools"
    tools.mkdir(parents=True)
    for name in cpu.SHARED_FILES:
        shutil.copy2(ROOT / "tools" / name, tools / name)
    migration_marker = implementation / "migration-ran"
    (tools / "tayvoriq_recovery_checkpoint_v1.py").write_text(
        "from pathlib import Path\nPath('migration-ran').touch()\nraise SystemExit('UNAUTHORIZED_GENERIC_MIGRATION')\n")
    checkpoint = implementation / "out/recovery-checkpoint"
    (checkpoint / "job").mkdir(parents=True)
    (checkpoint / "job/parent-sentinel").write_bytes(b"original parent files stay untouched\n")
    meta = copy.deepcopy(proof["files"][cpu.FILES[1]]["document"])
    if tamper == "checkpoint":
        meta["run_id"] = str(FAILED_CONTROLLER)
    write_json(checkpoint / "meta.json", meta)
    before = {str(p.relative_to(checkpoint)): p.read_bytes() for p in checkpoint.rglob("*") if p.is_file()}
    request_path = tmp_path / "request.json"
    if tamper == "contract":
        request["contract_sha256"] = "f" * 64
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
           "GITHUB_RUN_ATTEMPT": "1",
           "TAYVORIQ_PRODUCTION_RUN_ID": str(NEXT_CONTROLLER), "GITHUB_ENV": str(tmp_path / "env"),
           "GITHUB_OUTPUT": str(tmp_path / "outputs"), "REVIEW_REPAIR_OF": "", "REVIEW_CACHE_HIT": "false"}
    if tamper == "worker":
        env["GITHUB_RUN_ID"] = str(NEXT_WORKER + 1)
    if tamper == "source":
        env["SOURCE_CONTEXT_SHA256"] = "f" * 64
    if tamper == "attempt":
        env["GITHUB_RUN_ATTEMPT"] = "2"
    result = subprocess.run(["bash", "-c", workflow_run("tayvoriq-deliver-video-now.yml", step_id="hydrate_recovery")],
                            cwd=implementation, env=env, text=True, capture_output=True, timeout=8)
    after = {str(p.relative_to(checkpoint)): p.read_bytes() for p in checkpoint.rglob("*") if p.is_file()}
    assert after == before
    assert not migration_marker.exists()
    return implementation, request, result


def test_actual_hydration_keeps_original_plan_and_separate_technical_authority(tmp_path):
    implementation, request, result = hydration_case(tmp_path)
    assert result.returncode == 0, result.stderr
    saved = json.loads((implementation / "out/control-plane/editorial-repair-plan.json").read_text())
    technical = json.loads((implementation / "out/control-plane/editorial-cpu-continuation.json").read_text())
    assert saved == request["quality_recovery"] == request["editorial_recovery"]
    assert saved["next_implementation_sha"] == "79c32d94ace0be2a74d9d696f77365f46ed35878"
    assert saved["parent_run_id"] == 46162895881
    assert technical == request["editorial_cpu_recovery"]
    assert technical["next_implementation_sha"] == "a" * 40
    assert not (implementation / "out/tayvoriq-youtube-tiktok").exists()
    env = (tmp_path / "env").read_text()
    assert "TAYVORIQ_AUTHORIZED_EDITORIAL_PLAN=out/control-plane/editorial-repair-plan.json" in env
    assert "TAYVORIQ_AUTHORIZED_EDITORIAL_CPU_CONTINUATION=out/control-plane/editorial-cpu-continuation.json" in env
    assert "restored=false" in (tmp_path / "outputs").read_text()


@pytest.mark.parametrize("tamper", ["worker", "source", "contract", "checkpoint", "attempt"])
def test_actual_hydration_rejects_unbound_worker_source_contract_or_rewritten_checkpoint(tmp_path, tamper):
    _, _, result = hydration_case(tmp_path, tamper=tamper)
    assert result.returncode != 0
    assert not (tmp_path / "env").exists()
    assert not (tmp_path / "outputs").exists()


@pytest.mark.parametrize("failed", [False, True])
def test_actual_runtime_shell_forwards_both_plans_and_cleans_real_observer(tmp_path, failed):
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
    original_path, technical_path = "out/control-plane/original plan.json", "out/control-plane/technical continuation.json"
    env = {**os.environ, "TAYVORIQ_AUTHORIZED_EDITORIAL_PLAN": original_path,
           "TAYVORIQ_AUTHORIZED_EDITORIAL_CPU_CONTINUATION": technical_path,
           "RUNNER_TEMP": str(tmp_path), "TAYVORIQ_PRODUCTION_RUN_ID": str(NEXT_CONTROLLER),
           "GITHUB_RUN_ATTEMPT": "1", "TAYVORIQ_CONTABO_CONTROLLER_TIMEOUT_SECONDS": "5",
           "RESTORED_CHECKPOINT": "false", "GITHUB_OUTPUT": str(tmp_path / "outputs")}
    result = subprocess.run(["bash", "-c", workflow_run("tayvoriq-deliver-video-now.yml", step_id="controller")],
                            cwd=implementation, env=env, text=True, capture_output=True, timeout=8)
    assert result.returncode == 0, result.stderr
    argv = json.loads((implementation / "out/adapter-args.json").read_text())
    assert argv[argv.index("--plan") + 1] == original_path
    assert argv[argv.index("--technical-continuation") + 1] == technical_path
    assert argv.count("--technical-continuation") == 1
    assert argv[argv.index("--run-id") + 1] == str(NEXT_CONTROLLER)
    output = (tmp_path / "outputs").read_text()
    assert ("process_exit=24" if failed else "process_exit=0") in output
    assert ("reusable_master=false" if failed else "reusable_master=true") in output
    assert (tmp_path / f"tayvoriq-editorial-observer-{NEXT_CONTROLLER}-1.stop").is_file()
    pid = int((implementation / "out/observer-started").read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
