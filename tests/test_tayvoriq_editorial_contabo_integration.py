"""The new editorial capability must remain bound, once-only and executable."""
import copy
import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

import test_tayvoriq_editorial_recovery_plan as admission_fixture
from tayvoriq_contabo_recovery_decision import contabo_decision, EDITORIAL_RECOVERY, editorial_contract_hashes
from tayvoriq_contabo_operator_event import build_event

ROOT = Path(__file__).resolve().parents[1]
STUDIO = "mojo72549-arch/shorts-agent-studio"


def bound_editorial():
    fixture = admission_fixture.EditorialAdmissionTests()
    fixture.setUp()
    request = fixture.request
    request.update(contract_sha256="contract", approval_key="approved", approved_at="2026-11-28T11:22:38Z",
                   telegram_message_id=3888, golden_path_run_id=101,
                   quality_recovery={"repair_kind": "SINGLE_SCENE_CHECKPOINT_REPAIR", "controller_run_id": 101})
    request["contabo_handoff"] = {"schema": "tayvoriq-contabo-handoff-v1", "controller_run_id": 101,
        "worker_run_id": 202, "execution_repository": STUDIO, "source_context_sha256": request["source_context_sha256"],
        "contract_sha256": "contract", "quality_gates_weakened": False}
    pointer = {k: request[k] for k in ("request_id", "source_context_sha256", "contract_sha256", "approval_key")}
    pointer.update(state="ACTIVE", execution_backend="contabo_private_runner", execution_repository=STUDIO,
                   golden_path_run_id=101, execution_run_id=202)
    run = {"id": 101, "status": "completed", "conclusion": "failure", "head_branch": "main",
           "path": ".github/workflows/tayvoriq-contabo-controller.yml"}
    green = {"schema": "tayvoriq-production-green-v1", "implementation_repository": STUDIO,
             "implementation_sha": "b" * 40, "full_preflight_passed": True, "quality_gates_weakened": False,
             "editorial_checkpoint_repair_verified": True, "editorial_contract_hashes": editorial_contract_hashes()}
    receipt = {"schema": "tayvoriq-contabo-worker-v1", "status": "FAILED", "controller_run_id": 101,
               "worker_run_id": 202, "request_id": request["request_id"],
               "source_context_sha256": request["source_context_sha256"],
               "failed_step": "Assert publishable production output"}
    fixture.report.update(state="PUBLISHABLE_OUTPUT_RETRY_REQUIRED", quality_gates_weakened=False)
    audit = {"passed": True, "quality_gates_weakened": False, "blockers": []}
    documents = (fixture.manifest, fixture.checkpoint, fixture.report, audit, {"passed": False})
    args = [pointer, request, run, green, receipt]
    return fixture, args, documents


def classify(args, documents, ready=True):
    return contabo_decision(*args, diagnostics=lambda _: (303, "2026-11-28T16:10:00Z", documents),
                            editorial_worker_ready=lambda: ready)


def test_current_failed_scene_parent_can_enter_only_a_fully_verified_editorial_executor():
    _, args, documents = bound_editorial()
    assert classify(args, documents, ready=False)["state"] == "AWAITING_VERIFIED_EDITORIAL_FIX"
    args[3]["editorial_checkpoint_repair_verified"] = False
    assert classify(args, documents)["state"] == "AWAITING_VERIFIED_EDITORIAL_FIX"
    args[3]["editorial_checkpoint_repair_verified"] = True
    result = classify(args, documents)
    assert result["state"] == "RETRY_ELIGIBLE" and result["repair_kind"] == EDITORIAL_RECOVERY
    assert result["planned_attempts"] == 1 and result["voice_reuse_allowed"] is False
    assert result["parent_run_id"] == 101
    assert "caption" in " ".join(result["required_invalidations"])
    event = build_event({"contabo_repair": result})
    assert "Kernaussagen" in event["cause"]


def test_verified_native_executor_may_share_the_parent_sha_without_reusing_old_script_or_voice():
    _, args, documents = bound_editorial()
    args[3]["implementation_sha"] = documents[0]["implementation_sha"]
    result = classify(args, documents)
    assert result["state"] == "RETRY_ELIGIBLE"
    assert result["before_script_sha256_by_platform"] != result["after_script_sha256_by_platform"]
    args[1]["editorial_recovery"] = result
    args[1]["quality_recovery"] = {"repair_kind": "SINGLE_SCENE_CHECKPOINT_REPAIR", "controller_run_id": 101}
    args[3]["implementation_sha"] = "c" * 40
    assert classify(args, documents)["state"] == "RECOVERY_EXHAUSTED"


def test_changed_public_contract_cannot_reuse_a_previous_green_capability():
    _, args, documents = bound_editorial()
    args[3]["editorial_contract_hashes"]["tayvoriq_spoken_claim_contract_v1.py"] = "f" * 64
    assert classify(args, documents)["state"] == "AWAITING_VERIFIED_EDITORIAL_FIX"


@pytest.mark.parametrize("change", ["running", "success", "different_owner", "changed_evidence"])
def test_nonterminal_foreign_or_tampered_evidence_cannot_schedule_editorial_work(change):
    _, args, documents = bound_editorial()
    if change == "running":
        args[2]["status"] = "in_progress"
    elif change == "success":
        args[2]["conclusion"] = "success"
    elif change == "different_owner":
        args[0]["golden_path_run_id"] = 999
    else:
        documents[2]["editorial_checkpoint_evidence"]["files"]["job.json"]["document"]["topic"] = "Other topic"
    result = classify(args, documents)
    assert result is None or result["state"] != "RETRY_ELIGIBLE"


def hydration_script():
    workflow = yaml.safe_load((ROOT / ".github/workflows/tayvoriq-deliver-video-now.yml").read_text())
    return next(s["run"] for s in workflow["jobs"]["orchestrate"]["steps"] if s.get("id") == "hydrate_recovery")


@pytest.mark.parametrize("tamper", [False, True])
def test_real_hydration_shell_preserves_parent_and_never_migrates_editorial_input(tmp_path, tamper):
    fixture, args, documents = bound_editorial()
    plan = classify(args, documents)
    plan["controller_run_id"] = 404
    request = copy.deepcopy(args[1])
    request.update(golden_path_run_id=404, quality_recovery=plan, editorial_recovery=plan)
    implementation = tmp_path / "implementation"
    checkpoint = implementation / "out/recovery-checkpoint"
    (checkpoint / "job").mkdir(parents=True)
    meta = copy.deepcopy(fixture.checkpoint)
    if tamper:
        meta["run_id"] = 999
    original = json.dumps(meta)
    (checkpoint / "meta.json").write_text(original)
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps(request))
    binaries = tmp_path / "bin"
    binaries.mkdir()
    git = binaries / "git"
    git.write_text("#!/usr/bin/env python3\nimport os,sys\nfrom pathlib import Path\n"
                   "if sys.argv[1:] == ['rev-parse','HEAD']: print('b'*40)\n"
                   "elif 'show' in sys.argv: print(Path(os.environ['FIXTURE_REQUEST']).read_text())\n"
                   "else: raise SystemExit(33)\n")
    git.chmod(0o755)
    env = {**os.environ, "PATH": str(binaries) + os.pathsep + os.environ["PATH"],
        "FIXTURE_REQUEST": str(request_path), "TAYVORIQ_EXECUTION_BACKEND": "contabo_private_runner",
        "SOURCE_REQUEST_ID_PIN": request["request_id"], "SOURCE_CONTEXT_SHA256": request["source_context_sha256"],
        "TAYVORIQ_PRODUCTION_RUN_ID": "404", "GITHUB_ENV": str(tmp_path / "env"),
        "GITHUB_OUTPUT": str(tmp_path / "outputs"), "REVIEW_REPAIR_OF": "", "REVIEW_CACHE_HIT": "false"}
    run = subprocess.run(["bash", "-c", hydration_script()], cwd=implementation, env=env,
                         text=True, capture_output=True)
    assert (checkpoint / "meta.json").read_text() == original
    assert not list((checkpoint / "job").iterdir())
    if tamper:
        assert run.returncode != 0 and "EDITORIAL_CHECKPOINT_METADATA_CHANGED" in run.stderr
    else:
        assert run.returncode == 0, run.stderr
        assert "TAYVORIQ_AUTHORIZED_EDITORIAL_PLAN=" in (tmp_path / "env").read_text()
        assert "restored=false" in (tmp_path / "outputs").read_text()


@pytest.mark.parametrize("failure", [False, True])
def test_native_execution_observes_progress_and_cleans_up_on_success_or_failure(tmp_path, failure):
    implementation = tmp_path / "implementation"
    (implementation / "tools").mkdir(parents=True)
    (tmp_path / "tools").mkdir()
    collector = tmp_path / "tools/tayvoriq_live_progress_collector.py"
    collector.write_text("import os,time\nfrom pathlib import Path\n"
        "Path('out/observer-started').write_text(str(os.getpid()))\n"
        "while True: time.sleep(.02)\n")
    adapter = implementation / "tools/tayvoriq_editorial_checkpoint_repair_v1.py"
    adapter.write_text("import json,time\nfrom pathlib import Path\n"
        "for _ in range(80):\n"
        " if Path('out/observer-started').exists(): break\n"
        " time.sleep(.025)\n"
        "else: raise SystemExit('MISSING_LIVE_OBSERVER')\n"
        "Path('out/tayvoriq-self-heal/report.json').write_text(json.dumps({'state': "
        + repr("PUBLISHABLE_OUTPUT_RETRY_REQUIRED" if failure else "SUCCESS") + "}))\n"
        "raise SystemExit(" + ("24" if failure else "0") + ")\n")
    workflow = yaml.safe_load((ROOT / ".github/workflows/tayvoriq-deliver-video-now.yml").read_text())
    command = next(s["run"] for s in workflow["jobs"]["orchestrate"]["steps"] if s.get("id") == "controller")
    env = {**os.environ, "TAYVORIQ_AUTHORIZED_EDITORIAL_PLAN": "plan.json", "RUNNER_TEMP": str(tmp_path),
        "TAYVORIQ_PRODUCTION_RUN_ID": "404", "GITHUB_RUN_ATTEMPT": "1",
        "TAYVORIQ_CONTABO_CONTROLLER_TIMEOUT_SECONDS": "5", "RESTORED_CHECKPOINT": "false",
        "GITHUB_OUTPUT": str(tmp_path / "outputs")}
    result = subprocess.run(["bash", "-c", command], cwd=implementation, env=env,
                            text=True, capture_output=True, timeout=8)
    assert result.returncode == 0, result.stderr
    output = (tmp_path / "outputs").read_text()
    assert ("process_exit=24" if failure else "process_exit=0") in output
    assert ("reusable_master=false" if failure else "reusable_master=true") in output
    assert (tmp_path / "tayvoriq-editorial-observer-404-1.stop").is_file()
    pid = int((implementation / "out/observer-started").read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
