"""Run the actual private CLI, then the public hydration against its claim.

Only the existing private fixture's media provider is a labelled stub. The
actual CLI, policy, exclusive file creation and public hydration shell execute.
This is mandatory in the promoter, with an explicit private checkout argument.
"""
from __future__ import annotations

import argparse
import copy
import importlib.util
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError("COMPLETENESS_CONTRACT_MODULE_MISSING:" + str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def verify(private_root):
    private_root = private_root.resolve(strict=True)
    private = load("actual_completeness_executor_fixture",
        private_root / "tests/test_tayvoriq_native_completeness_runtime_v1.py")
    public = load("actual_completeness_hydration_fixture",
        ROOT / "tests/test_tayvoriq_native_completeness_workflow.py")
    private.NativeCompletenessRuntimeTests.setUpClass()
    case = private.NativeCompletenessRuntimeTests()
    case.setUp()
    observed = {}
    try:
        with tempfile.TemporaryDirectory(prefix="completeness-caller-executor-") as directory:
            workspace = Path(directory)
            def create_actual_claim(implementation, request, child):
                case.repair = copy.deepcopy(child)
                case.verified = private.project(case.fixture, case.repair)
                case.execution = case.verified["projected_delivery"]
                case.output = implementation / "out/tayvoriq-youtube-tiktok"
                case.claim_root = case.output.parent / ".editorial-checkpoints"
                case.claim = case.claim_root / (private.policy.NAMESPACE + "-" + child["decision_key"] + ".json")
                code, report = case.cli(private.CompletenessStubRuntime("second-platform"))
                if code == 0 or not case.claim.is_file():
                    raise AssertionError("Actual failed executor did not consume its exclusive claim")
                if report.get("native_completeness_repair_content_sha256") != private.policy.digest(child):
                    raise AssertionError("Actual CLI did not execute the same hydrated child")
                observed.update(claim=case.claim, raw=case.claim.read_bytes(), report=report)
            implementation, request, _, result, _ = public.hydration_case(workspace, runtime_claim=create_actual_claim)
            if result.returncode == 0 or "NATIVE_COMPLETENESS_LOCAL_ATTEMPT_ALREADY_CLAIMED" not in result.stderr:
                raise AssertionError("Public hydration did not reject the actual runtime claim: " + result.stdout + result.stderr)
            if observed["claim"].read_bytes() != observed["raw"]:
                raise AssertionError("Hydration changed the consumed runtime claim")
            exported = (workspace / "env").read_text() if (workspace / "env").exists() else ""
            if "TAYVORIQ_AUTHORIZED_NATIVE_SPEECH_COMPLETENESS_REPAIR=" in exported:
                raise AssertionError("Repeated hydration exported production authority")
            print(json.dumps({"schema": "native-completeness-caller-executor-contract-v1",
                "actual_private_cli_executed": True, "actual_hydration_rejected_existing_claim": True,
                "claim_basename": observed["claim"].name, "claim_bytes_unchanged": True,
                "provider_calls": 0, "production_quality_approved": False,
                "request_json_bytes": (workspace / "request.json").stat().st_size}, sort_keys=True))
    finally:
        case.doCleanups()
        private.NativeCompletenessRuntimeTests.tearDownClass()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--implementation-root", type=Path, required=True)
    verify(parser.parse_args().implementation_root)
