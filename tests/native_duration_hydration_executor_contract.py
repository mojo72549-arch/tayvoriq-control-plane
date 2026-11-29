"""Exercise the real caller arguments, private CLI and exclusive runtime claim.

The labelled private media fixture replaces provider calls. All public admission,
private proof hydration, parsing, authority checks and claim handling execute.
"""
from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError("DURATION_CONTRACT_MODULE_MISSING:" + str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def verify(private_root):
    private_root = private_root.resolve(strict=True)
    private = load("actual_duration_executor_fixture", private_root / "tests/test_native_duration_revision_runtime.py")
    public = load("actual_duration_hydration_fixture", ROOT / "tests/test_tayvoriq_native_duration_workflow.py")
    private.RevisionRuntimeTests.setUpClass()
    case = private.RevisionRuntimeTests()
    case.setUp()
    observed = {}
    try:
        with tempfile.TemporaryDirectory(prefix="duration-caller-executor-") as directory:
            workspace = Path(directory)
            def create_actual_claim(implementation, request, revision, proposal):
                adapter = private.adapter
                case.request, case.authority, case.proposal = copy.deepcopy((request, revision, proposal))
                case.plan, case.parent_delivery = request["editorial_recovery"], request["calibrated_native_delivery"]
                case.verified = private.policy.verify_runtime_revision(case.plan, case.parent_delivery,
                    request["calibrated_native_bootstrap_continuation"], request["native_speech_completeness_repair"], revision,
                    controller=revision["controller_run_id"], worker=revision["worker_run_id"],
                    implementation=revision["next_implementation_sha"], reusable_workflow_pin=revision["reusable_workflow_pin"], proposal=proposal)
                case.execution = case.verified["projected_delivery"]
                case.output = implementation / "out/tayvoriq-youtube-tiktok"
                case.claim_root = case.output.parent / ".editorial-checkpoints"
                case.claim = case.claim_root / (private.policy.NAMESPACE + "-" + revision["decision_key"] + ".json")
                values = {"plan": case.plan, "delivery": case.parent_delivery,
                    "bootstrap": request["calibrated_native_bootstrap_continuation"],
                    "completeness": request["native_speech_completeness_repair"], "revision": revision, "proposal": proposal}
                paths = {key: case.root / (key + ".json") for key in (*values, "checkpoint", "report", "state")}
                for key, value in values.items(): adapter.write(paths[key], value)
                checkpoint = copy.deepcopy(case.checkpoint)
                checkpoint["files_sha256"]["source_context.resume.json"] = adapter.file_digest(case.parent / "source_context.resume.json")
                adapter.write(paths["checkpoint"], checkpoint)
                # These flags come from the actual deployed caller's shell, not
                # from a parallel argument-list implementation in this test.
                shell = public.workflow_run("tayvoriq-deliver-video-now.yml", step_id="controller")
                prefix = shell.split('editorial_stop="', 1)[0]
                recorder = prefix + "python3 -c 'import json,sys; print(json.dumps(sys.argv[1:]))' \"${editorial_args[@]}\"\nfi\n"
                env = {**os.environ, "TAYVORIQ_AUTHORIZED_EDITORIAL_PLAN": str(paths["plan"]),
                    "TAYVORIQ_AUTHORIZED_CALIBRATED_NATIVE_DELIVERY": str(paths["delivery"]),
                    "TAYVORIQ_AUTHORIZED_CALIBRATED_NATIVE_BOOTSTRAP_CONTINUATION": str(paths["bootstrap"]),
                    "TAYVORIQ_AUTHORIZED_NATIVE_SPEECH_COMPLETENESS_REPAIR": str(paths["completeness"]),
                    "TAYVORIQ_AUTHORIZED_NATIVE_DURATION_REVISION": str(paths["revision"]),
                    "TAYVORIQ_AUTHORIZED_NATIVE_DURATION_REVISION_PROPOSAL": str(paths["proposal"])}
                recorded = subprocess.run(["bash", "-c", recorder], cwd=case.root, env=env,
                    text=True, capture_output=True, timeout=10, check=True)
                argv = ["editorial", "--job-dir", str(case.parent), "--checkpoint-meta", str(paths["checkpoint"]),
                    "--plan", str(paths["plan"]), *json.loads(recorded.stdout.strip()), "--output-root", str(case.output),
                    "--site-root", str(case.root / "site"), "--run-id", str(revision["controller_run_id"]),
                    "--state-out", str(paths["state"]), "--report-out", str(paths["report"])]
                fake = private.SyntheticRuntime("second-platform")
                execution_env = {"GITHUB_RUN_ID": str(revision["worker_run_id"]), "GITHUB_RUN_ATTEMPT": "1",
                    "TAYVORIQ_IMPLEMENTATION_SHA": revision["next_implementation_sha"],
                    "TAYVORIQ_REUSABLE_WORKFLOW_PIN": revision["reusable_workflow_pin"]}
                with patch.dict(os.environ, execution_env), patch.object(sys, "argv", argv), \
                        patch.object(adapter, "verify_parent", return_value=(case.parent_job, case.execution["revision_plan"])), \
                        patch.object(adapter, "verify_checkpoint_files"), patch.object(adapter, "ProductionRuntime", return_value=fake), \
                        redirect_stdout(io.StringIO()):
                    code = adapter.main()
                if code == 0 or not case.claim.is_file():
                    raise AssertionError("Actual failed duration executor did not consume its exclusive claim")
                report = adapter.load(paths["report"])
                if report.get("native_duration_revision_content_sha256") != private.policy.digest(revision):
                    raise AssertionError("Actual CLI did not execute the exact public duration authority")
                if fake.voice_calls != list(adapter.PLATFORMS):
                    raise AssertionError("Bound new take did not reach the expected two platform attempts")
                observed.update(claim=case.claim, raw=case.claim.read_bytes(), report=report)
            implementation, request, proposal, _, result, _ = public.hydration_case(workspace, runtime_claim=create_actual_claim)
            if result.returncode == 0 or "NATIVE_DURATION_LOCAL_ATTEMPT_ALREADY_CLAIMED" not in result.stderr:
                raise AssertionError("Public hydration did not reject the actual consumed runtime claim: " + result.stdout + result.stderr)
            if observed["claim"].read_bytes() != observed["raw"]:
                raise AssertionError("Hydration changed the consumed duration claim")
            exported = (workspace / "env").read_text() if (workspace / "env").exists() else ""
            if "TAYVORIQ_AUTHORIZED_NATIVE_DURATION_REVISION=" in exported:
                raise AssertionError("Repeated hydration exported a second generation authority")
            print(json.dumps({"schema": "native-duration-caller-executor-contract-v1",
                "actual_caller_arguments_executed": True, "actual_private_cli_executed": True,
                "actual_hydration_rejected_existing_claim": True, "claim_bytes_unchanged": True,
                "provider_calls": 0, "production_quality_approved": False,
                "request_json_bytes": (workspace / "request.json").stat().st_size}, sort_keys=True))
    finally:
        case.doCleanups()
        private.RevisionRuntimeTests.tearDownClass()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--implementation-root", type=Path, required=True)
    verify(parser.parse_args().implementation_root)
