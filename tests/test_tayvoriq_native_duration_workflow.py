"""Execute the unchanged physical checkpoint handoff through the actual caller."""
import base64
import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import textwrap

import pytest

from test_tayvoriq_native_duration_admission import ROOT, admission, classify, fixture, policy
from test_tayvoriq_native_duration_integration import NEXT_CONTROLLER, NEXT_WORKER
from test_tayvoriq_editorial_cpu_integration import workflow_run, write_json
import tayvoriq_calibrated_native_delivery_v1 as native

WORKER_HEAD, WORKFLOW_PIN = "c" * 40, "d" * 40
PUBLIC_REPO = "mojo72549-arch/tayvoriq-control-plane"
PRIVATE_REPO = "mojo72549-arch/shorts-agent-studio"
PUBLIC_FILE = ".github/workflows/tayvoriq-deliver-video-now.yml"
PRIVATE_FILE = ".github/workflows/tayvoriq-contabo-produce.yml"


def contents(raw):
    return {"encoding": "base64", "type": "file", "size": len(raw), "content": base64.b64encode(raw).decode(),
        "sha": hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()}


def hydration_case(tmp_path, tamper=None, *, runtime_claim=None):
    args, evidence, repair, _, _, read, _, contract = fixture()
    request = args[1]
    public_raw = (ROOT / PUBLIC_FILE).read_bytes()
    caller = hashlib.sha256(public_raw).hexdigest()
    args[3]["native_duration_revision_caller_file_sha256"] = caller
    contract.update(workflow_file_sha256=caller, reusable_workflow_pin=WORKFLOW_PIN)
    proposal = admission.collect_proposal(request, repair, evidence, read)
    revision = classify(args, evidence, read, contract)["native_duration_revision_plan"]
    revision.update(state="DISPATCHED", controller_run_id=NEXT_CONTROLLER, worker_run_id=NEXT_WORKER)
    request[policy.CLAIM_FIELD] = revision
    request["golden_path_run_id"] = NEXT_CONTROLLER
    preserved = {name: copy.deepcopy(request[name]) for name in policy.PRESERVED_FIELDS}
    implementation = tmp_path / "implementation"
    (implementation / "tools").mkdir(parents=True)
    shutil.copytree(ROOT / "tools", tmp_path / "tools", ignore=shutil.ignore_patterns("__pycache__"))
    (implementation / "tools/tayvoriq_recovery_checkpoint_v1.py").write_text(
        "raise SystemExit('UNAUTHORIZED_CHECKPOINT_MIGRATION')\n")
    checkpoint = implementation / "out/recovery-checkpoint"
    (checkpoint / "job").mkdir(parents=True)
    (checkpoint / "job/parent-sentinel").write_bytes(b"original physical checkpoint stays unchanged\n")
    meta = copy.deepcopy(request["calibrated_native_delivery"]["rate_measurement_proof"]["failed_execution"]["files"][native.FAILED_FILES[1]]["document"])
    if tamper == "checkpoint": meta["run_id"] = "999999"
    write_json(checkpoint / "meta.json", meta)
    before = {str(p.relative_to(checkpoint)): p.read_bytes() for p in checkpoint.rglob("*") if p.is_file()}
    old_marker = implementation / "out/.editorial-checkpoints/native-completeness-parent-preserved.json"
    old_marker.parent.mkdir(parents=True)
    old_marker.write_bytes(b'{"consumed":true}\n')
    new_marker = old_marker.parent / (policy.NAMESPACE + "-" + revision["decision_key"] + ".json")
    if tamper == "existing_marker": new_marker.write_bytes(b'{"already_claimed":true}\n')
    if tamper == "parent": request["native_speech_completeness_repair"]["state"] = "RESET"
    if tamper == "claim": revision["maximum_generate_calls_per_native_take"] = 6
    if tamper == "proposal": proposal["complete_proof"]["result"]["quality_approved"] = True
    if tamper == "reference": revision["proposal_reference"]["path"] = "run-status/contabo/native-duration-revision/777.json"
    request_path = tmp_path / "request.json"
    write_json(request_path, request)
    if tamper == "oversized_request": request_path.write_bytes(request_path.read_bytes() + b" " * 1024 * 1024)
    pin = "e" * 40 if tamper == "old_pin" else WORKFLOW_PIN
    private_raw = (f"name: Private production\njobs:\n  produce:\n    uses: {PUBLIC_REPO}/{PUBLIC_FILE}@{pin}\n"
                   "    with:\n      compute_only: true\n").encode()
    if tamper == "caller_bytes": public_raw += b"\n# Unverified caller change\n"
    if tamper == "missing_export": public_raw = public_raw.replace(b'echo "TAYVORIQ_IMPLEMENTATION_SHA=$actual" >> "$GITHUB_ENV"', b":")
    if tamper == "missing_proposal_cli": public_raw = public_raw.replace(b"editorial_args+=(--native-duration-revision-proposal", b"unused_args+=(--native-duration-revision-proposal")
    run = {"id": NEXT_WORKER, "run_attempt": 1, "status": "in_progress", "head_sha": WORKER_HEAD,
        "head_branch": "main", "path": PRIVATE_FILE,
        "referenced_workflows": [{"path": f"{PUBLIC_REPO}/{PUBLIC_FILE}@{pin}", "sha": pin}]}
    if tamper == "actual_caller": run["referenced_workflows"][0]["sha"] = "f" * 40
    if tamper == "actual_attempt": run["run_attempt"] = 2
    if tamper == "actual_worker_head": run["head_sha"] = "f" * 40
    proposal_raw = (json.dumps(proposal, ensure_ascii=False, indent=2) + "\n").encode()
    proposal_api = contents(proposal_raw)
    if tamper == "proposal_blob_hash": proposal_api["sha"] = "0" * 40
    responses = {
        f"repos/{PRIVATE_REPO}/contents/{PRIVATE_FILE}?ref={WORKER_HEAD}": contents(private_raw),
        f"repos/{PUBLIC_REPO}/contents/{PUBLIC_FILE}?ref={pin}": contents(public_raw),
        f"repos/{PRIVATE_REPO}/actions/runs/{NEXT_WORKER}": run,
        f"repos/{PRIVATE_REPO}/contents/{policy.proposal_path(revision['failed_controller_run_id'])}?ref=main": proposal_api,
    }
    response_path = tmp_path / "api.json"
    write_json(response_path, responses)
    binary_dir = tmp_path / "bin"
    binary_dir.mkdir()
    (binary_dir / "git").write_text("#!/usr/bin/env python3\nimport os,sys\nfrom pathlib import Path\n"
        "if sys.argv[1:] == ['rev-parse','HEAD']: print(os.environ['FIXTURE_IMPLEMENTATION'])\n"
        "elif sys.argv[1:4] == ['-C','..','show']: sys.stdout.buffer.write(Path(os.environ['FIXTURE_REQUEST']).read_bytes())\n"
        "else: raise SystemExit('UNEXPECTED_GIT_CALL')\n")
    (binary_dir / "gh").write_text("#!/usr/bin/env python3\nraise SystemExit('GH_MUST_NOT_BE_REQUIRED')\n")
    (tmp_path / "sitecustomize.py").write_text(textwrap.dedent('''\
        import io, json, os
        from pathlib import Path
        from types import SimpleNamespace
        import urllib.request
        def fake_open(request, timeout):
            assert timeout in (15, 20) and request.get_method() == 'GET'
            assert request.full_url.startswith('https://api.github.com/repos/')
            path = request.full_url.removeprefix('https://api.github.com/')
            if path.startswith('repos/mojo72549-arch/shorts-agent-studio/'):
                assert request.get_header('Authorization') == 'Bearer test-private-token'
            else:
                assert path.startswith('repos/mojo72549-arch/tayvoriq-control-plane/')
                assert not request.has_header('Authorization')
            with open(os.environ['FIXTURE_API_LOG'], 'a') as log:
                log.write(path + '\\n')
            responses = json.loads(Path(os.environ['FIXTURE_API']).read_text())
            return io.BytesIO(json.dumps(responses[path]).encode())
        urllib.request.build_opener = lambda *handlers: SimpleNamespace(open=fake_open)
        '''))
    for path in binary_dir.iterdir(): path.chmod(0o755)
    env = {**os.environ, "PATH": str(binary_dir) + os.pathsep + os.environ["PATH"], "PYTHONPATH": str(tmp_path),
        "FIXTURE_REQUEST": str(request_path), "FIXTURE_IMPLEMENTATION": revision["next_implementation_sha"],
        "FIXTURE_API": str(response_path), "FIXTURE_API_LOG": str(tmp_path / "api.log"),
        "TAYVORIQ_EXECUTION_BACKEND": "contabo_private_runner", "SOURCE_REQUEST_ID_PIN": request["request_id"],
        "SOURCE_CONTEXT_SHA256": request["source_context_sha256"], "GITHUB_RUN_ID": str(NEXT_WORKER),
        "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SHA": WORKER_HEAD, "GH_TOKEN": "test-private-token",
        "TAYVORIQ_PRODUCTION_RUN_ID": str(NEXT_CONTROLLER), "TAYVORIQ_IMPLEMENTATION_SHA": revision["next_implementation_sha"],
        "GITHUB_ENV": str(tmp_path / "env"), "GITHUB_OUTPUT": str(tmp_path / "outputs"),
        "REVIEW_REPAIR_OF": "", "REVIEW_CACHE_HIT": "false"}
    if tamper == "worker": env["GITHUB_RUN_ID"] = str(NEXT_WORKER + 1)
    if tamper == "attempt": env["GITHUB_RUN_ATTEMPT"] = "2"
    if tamper == "source": env["SOURCE_CONTEXT_SHA256"] = "f" * 64
    if tamper == "implementation": env["FIXTURE_IMPLEMENTATION"] = "f" * 40
    if tamper == "missing_inherited_export": env.pop("TAYVORIQ_IMPLEMENTATION_SHA")
    if runtime_claim is not None:
        runtime_claim(implementation, request, revision, proposal)
    shell = workflow_run("tayvoriq-deliver-video-now.yml", step_id="hydrate_recovery")
    result = subprocess.run(["bash", "-c", shell], cwd=implementation, env=env, text=True, capture_output=True, timeout=30)
    assert before == {str(p.relative_to(checkpoint)): p.read_bytes() for p in checkpoint.rglob("*") if p.is_file()}
    assert old_marker.read_bytes() == b'{"consumed":true}\n'
    if tamper == "existing_marker": assert new_marker.read_bytes() == b'{"already_claimed":true}\n'
    return implementation, request, proposal, preserved, result, env


def test_actual_hydration_proves_private_proposal_and_exact_worker_before_authorizing(tmp_path):
    implementation, request, proposal, preserved, result, _ = hydration_case(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    mapping = {"editorial-repair-plan.json": "editorial_recovery", "calibrated-native-delivery.json": "calibrated_native_delivery",
        "calibrated-native-bootstrap-continuation.json": "calibrated_native_bootstrap_continuation",
        "native-speech-completeness-repair.json": "native_speech_completeness_repair", "native-duration-revision.json": policy.CLAIM_FIELD}
    for name, field in mapping.items():
        raw = (implementation / "out/control-plane" / name).read_bytes()
        assert json.loads(raw) == request[field] and len(raw) < 1024 * 1024
    assert json.loads((implementation / "out/control-plane/native-duration-revision-proposal.json").read_bytes()) == proposal
    assert all(request[name] == preserved[name] for name in policy.PRESERVED_FIELDS)
    assert (tmp_path / "api.log").read_text().splitlines() == [
        f"repos/{PRIVATE_REPO}/contents/{PRIVATE_FILE}?ref={WORKER_HEAD}",
        f"repos/{PUBLIC_REPO}/contents/{PUBLIC_FILE}?ref={WORKFLOW_PIN}",
        f"repos/{PRIVATE_REPO}/actions/runs/{NEXT_WORKER}",
        f"repos/{PRIVATE_REPO}/contents/{request[policy.CLAIM_FIELD]['proposal_reference']['path']}?ref=main"]
    exported = (tmp_path / "env").read_bytes()
    assert b"TAYVORIQ_AUTHORIZED_NATIVE_DURATION_REVISION=" in exported
    assert b"TAYVORIQ_AUTHORIZED_NATIVE_DURATION_REVISION_PROPOSAL=" in exported
    assert len(exported) < 1300 and (tmp_path / "outputs").read_bytes() == b"restored=false\n"
    assert b"raw_provider_response" not in exported and b"transcript" not in exported


@pytest.mark.parametrize("tamper", ["checkpoint", "parent", "claim", "existing_marker", "oversized_request",
    "old_pin", "caller_bytes", "missing_export", "actual_caller", "actual_attempt", "actual_worker_head",
    "worker", "attempt", "source", "implementation", "missing_inherited_export", "proposal", "reference",
    "proposal_blob_hash", "missing_proposal_cli"])
def test_actual_hydration_rejects_false_authority_before_any_media_work(tmp_path, tamper):
    implementation, _, _, _, result, _ = hydration_case(tmp_path, tamper)
    assert result.returncode != 0, result.stdout
    exported = (tmp_path / "env").read_text() if (tmp_path / "env").exists() else ""
    assert "TAYVORIQ_AUTHORIZED_NATIVE_DURATION_REVISION=" not in exported
    assert not (implementation / "out/tayvoriq-self-heal").exists()


def test_actual_controller_forwards_every_parent_plus_private_proposal(tmp_path):
    shell = workflow_run("tayvoriq-deliver-video-now.yml", step_id="controller")
    prefix = shell.split('editorial_stop="', 1)[0]
    program = prefix + "python3 -c 'import json,sys; print(json.dumps(sys.argv[1:]))' \"${editorial_args[@]}\"\nfi\n"
    env = {**os.environ, "TAYVORIQ_AUTHORIZED_EDITORIAL_PLAN": "original.json",
        "TAYVORIQ_AUTHORIZED_CALIBRATED_NATIVE_DELIVERY": "calibrated-parent.json",
        "TAYVORIQ_AUTHORIZED_CALIBRATED_NATIVE_BOOTSTRAP_CONTINUATION": "bootstrap-parent.json",
        "TAYVORIQ_AUTHORIZED_NATIVE_SPEECH_COMPLETENESS_REPAIR": "completeness-parent.json",
        "TAYVORIQ_AUTHORIZED_NATIVE_DURATION_REVISION": "duration-authority.json",
        "TAYVORIQ_AUTHORIZED_NATIVE_DURATION_REVISION_PROPOSAL": "private-proposal.json"}
    result = subprocess.run(["bash", "-c", program], cwd=tmp_path, env=env, text=True, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout.strip()) == ["--calibrated-native-delivery", "calibrated-parent.json",
        "--calibrated-native-bootstrap-continuation", "bootstrap-parent.json",
        "--native-speech-completeness-repair", "completeness-parent.json", "--native-duration-revision", "duration-authority.json",
        "--native-duration-revision-proposal", "private-proposal.json"]
