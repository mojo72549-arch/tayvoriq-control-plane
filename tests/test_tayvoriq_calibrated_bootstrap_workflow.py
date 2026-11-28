"""Run actual hydration with authenticated Contents transport and frozen parent data."""
import ast
import base64
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import textwrap

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import tayvoriq_calibrated_bootstrap_continuation_v1 as bootstrap
import tayvoriq_calibrated_native_delivery_v1 as native
from test_tayvoriq_editorial_cpu_integration import workflow_run, write_json

CONTROLLER = 46190000001
WORKER = 46190000002
IMPLEMENTATION = 'b' * 40
WORKER_HEAD = 'c' * 40
REUSABLE_PIN = 'd' * 40
PUBLIC_REPO = 'mojo72549-arch/tayvoriq-control-plane'
PRIVATE_REPO = 'mojo72549-arch/shorts-agent-studio'
PUBLIC_FILE = '.github/workflows/tayvoriq-deliver-video-now.yml'
PRIVATE_FILE = '.github/workflows/tayvoriq-contabo-produce.yml'


def contents(raw):
    return {'sha': hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest(),
            'content': base64.b64encode(raw).decode()}


def hydration_case(tmp_path, tamper=None):
    fixture = json.loads((ROOT / 'tests/fixtures/tayvoriq_calibrated_bootstrap_failure_46184954716.json').read_text())
    request, evidence = fixture['request'], fixture['evidence']
    public_raw = (ROOT / PUBLIC_FILE).read_bytes()
    contract = dict(schema=bootstrap.WORKER_SCHEMA, reusable_workflow_pin=REUSABLE_PIN,
        workflow_file_sha256=hashlib.sha256(public_raw).hexdigest(),
        implementation_export_verified=True, bootstrap_cli_verified=True)
    green = copy.deepcopy(request['calibrated_native_delivery']['verified_green'])
    green.update(implementation_sha=IMPLEMENTATION, verification_run_id='46190000000',
        verification_policy_version=bootstrap.POLICY_VERSION,
        calibrated_native_bootstrap_continuation_verified=True,
        calibrated_native_bootstrap_contract_hashes=bootstrap.bootstrap_contract_hashes())
    child = bootstrap.build_bootstrap_continuation(request, evidence, green,
        controller=bootstrap.FAILED_CONTROLLER, worker=bootstrap.FAILED_WORKER,
        worker_attempt=1, worker_contract=contract)
    assert child is not None
    child.update(state='DISPATCHED', controller_run_id=CONTROLLER, worker_run_id=WORKER)
    request.update(golden_path_run_id=CONTROLLER, calibrated_native_bootstrap_continuation=child)
    preserved = {name: copy.deepcopy(request[name]) for name in bootstrap.PRESERVED_FIELDS}
    implementation = tmp_path / 'implementation'
    (implementation / 'tools').mkdir(parents=True)
    shutil.copytree(ROOT / 'tools', tmp_path / 'tools', ignore=shutil.ignore_patterns('__pycache__'))
    for name in native.SHARED_FILES:
        shutil.copy2(ROOT / 'tools' / name, implementation / 'tools' / name)
    shutil.copy2(ROOT / 'tools' / Path(bootstrap.__file__).name, implementation / 'tools' / Path(bootstrap.__file__).name)
    (implementation / 'tools/tayvoriq_recovery_checkpoint_v1.py').write_text(
        "raise SystemExit('UNAUTHORIZED_CHECKPOINT_MIGRATION')\n")
    checkpoint = implementation / 'out/recovery-checkpoint'
    (checkpoint / 'job').mkdir(parents=True)
    (checkpoint / 'job/parent-sentinel').write_bytes(b'original immutable checkpoint\n')
    proof = request['calibrated_native_delivery']['rate_measurement_proof']
    meta = copy.deepcopy(proof['failed_execution']['files'][native.FAILED_FILES[1]]['document'])
    if tamper == 'checkpoint':
        meta['run_id'] = '999999'
    write_json(checkpoint / 'meta.json', meta)
    before = {str(p.relative_to(checkpoint)): p.read_bytes() for p in checkpoint.rglob('*') if p.is_file()}
    if tamper == 'parent_claim':
        request['calibrated_native_delivery']['state'] = 'RESET'
    if tamper == 'contract':
        request['contract_sha256'] = 'e' * 64
    request_path = tmp_path / 'request.json'
    write_json(request_path, request)
    private_pin = bootstrap.FAILED_REUSABLE_WORKFLOW_PIN if tamper == 'old_private_pin' else REUSABLE_PIN
    private_raw = (f'name: TAYVORIQ private worker\njobs:\n  produce:\n'
        f'    uses: {PUBLIC_REPO}/{PUBLIC_FILE}@{private_pin}\n'
        '    with:\n      compute_only: true\n').encode()
    if tamper == 'workflow_content':
        public_raw += b'\n# Changed after the child contract was bound.\n'
    if tamper == 'missing_export':
        public_raw = public_raw.replace(b'echo "TAYVORIQ_IMPLEMENTATION_SHA=$actual" >> "$GITHUB_ENV"', b': # missing verified identity export')
    responses = {
        f'repos/{PRIVATE_REPO}/contents/{PRIVATE_FILE}?ref={WORKER_HEAD}': contents(private_raw),
        f'repos/{PUBLIC_REPO}/contents/{PUBLIC_FILE}?ref={private_pin}': contents(public_raw),
    }
    response_path = tmp_path / 'api.json'
    write_json(response_path, responses)
    binary_dir = tmp_path / 'bin'
    binary_dir.mkdir()
    (binary_dir / 'git').write_text("#!/usr/bin/env python3\nimport os,sys\nfrom pathlib import Path\n"
        "if sys.argv[1:] == ['rev-parse','HEAD']: print(os.environ['FIXTURE_IMPLEMENTATION'])\n"
        "elif sys.argv[1:4] == ['-C','..','show']: print(Path(os.environ['FIXTURE_REQUEST']).read_text())\n"
        "else: raise SystemExit('UNEXPECTED_GIT_CALL')\n")
    (binary_dir / 'gh').write_text("#!/usr/bin/env python3\nraise SystemExit('GH_MUST_NOT_BE_REQUIRED')\n")
    # Explicit test-only HTTP seam. The real hydration shell and stdlib
    # transport run unchanged, with every unexpected request rejected.
    (tmp_path / 'sitecustomize.py').write_text(textwrap.dedent('''\
        import io, json, os
        from pathlib import Path
        from types import SimpleNamespace
        import urllib.request
        def fake_open(request, timeout):
            assert timeout == 15 and request.get_method() == 'GET'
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
    for path in binary_dir.iterdir():
        path.chmod(0o755)
    env = {**os.environ, 'PATH': str(binary_dir) + os.pathsep + os.environ['PATH'],
        'PYTHONPATH': str(tmp_path),
        'FIXTURE_REQUEST': str(request_path), 'FIXTURE_IMPLEMENTATION': IMPLEMENTATION,
        'FIXTURE_API': str(response_path), 'FIXTURE_API_LOG': str(tmp_path / 'api.log'),
        'TAYVORIQ_EXECUTION_BACKEND': 'contabo_private_runner', 'SOURCE_REQUEST_ID_PIN': request['request_id'],
        'SOURCE_CONTEXT_SHA256': request['source_context_sha256'], 'GITHUB_RUN_ID': str(WORKER),
        'GITHUB_RUN_ATTEMPT': '1', 'GITHUB_SHA': WORKER_HEAD, 'GH_TOKEN': 'test-private-token',
        'TAYVORIQ_PRODUCTION_RUN_ID': str(CONTROLLER), 'GITHUB_ENV': str(tmp_path / 'env'),
        'GITHUB_OUTPUT': str(tmp_path / 'outputs'), 'REVIEW_REPAIR_OF': '', 'REVIEW_CACHE_HIT': 'false'}
    if tamper == 'worker': env['GITHUB_RUN_ID'] = str(WORKER + 1)
    if tamper == 'attempt': env['GITHUB_RUN_ATTEMPT'] = '2'
    if tamper == 'source': env['SOURCE_CONTEXT_SHA256'] = 'f' * 64
    if tamper == 'implementation': env['FIXTURE_IMPLEMENTATION'] = 'f' * 40
    if tamper == 'worker_head': env['GITHUB_SHA'] = 'f' * 40
    result = subprocess.run(['bash', '-c', workflow_run('tayvoriq-deliver-video-now.yml', step_id='hydrate_recovery')],
        cwd=implementation, env=env, text=True, capture_output=True, timeout=20)
    assert before == {str(p.relative_to(checkpoint)): p.read_bytes() for p in checkpoint.rglob('*') if p.is_file()}
    return implementation, request, preserved, result


def test_actual_hydration_binds_private_worker_head_and_immutable_reusable_pin(tmp_path):
    implementation, request, preserved, result = hydration_case(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    out = implementation / 'out/control-plane'
    assert json.loads((out / 'editorial-repair-plan.json').read_text()) == preserved['editorial_recovery']
    assert json.loads((out / 'calibrated-native-delivery.json').read_text()) == preserved['calibrated_native_delivery']
    assert json.loads((out / 'calibrated-native-bootstrap-continuation.json').read_text()) == request[bootstrap.CLAIM_FIELD]
    assert all(request[name] == preserved[name] for name in bootstrap.PRESERVED_FIELDS)
    assert (tmp_path / 'api.log').read_text().splitlines() == [
        f'repos/{PRIVATE_REPO}/contents/{PRIVATE_FILE}?ref={WORKER_HEAD}',
        f'repos/{PUBLIC_REPO}/contents/{PUBLIC_FILE}?ref={REUSABLE_PIN}']
    exported = (tmp_path / 'env').read_text()
    assert 'TAYVORIQ_REUSABLE_WORKFLOW_PIN=' + REUSABLE_PIN in exported
    assert 'TAYVORIQ_AUTHORIZED_CALIBRATED_NATIVE_BOOTSTRAP_CONTINUATION=' in exported
    assert len(exported.encode()) < 800
    assert len((tmp_path / 'outputs').read_bytes()) < 128


@pytest.mark.parametrize('tamper', ['checkpoint', 'parent_claim', 'contract', 'worker', 'attempt', 'source',
    'implementation', 'worker_head', 'old_private_pin', 'workflow_content', 'missing_export'])
def test_actual_hydration_rejects_changed_authority_before_media_work(tmp_path, tamper):
    implementation, _, _, result = hydration_case(tmp_path, tamper)
    assert result.returncode != 0, result.stdout
    exported = (tmp_path / 'env').read_text() if (tmp_path / 'env').exists() else ''
    assert 'TAYVORIQ_AUTHORIZED_CALIBRATED_NATIVE_BOOTSTRAP_CONTINUATION=' not in exported
    assert not (implementation / 'out/tayvoriq-self-heal').exists()


def test_edited_workflow_python_blocks_parse():
    for name in ('tayvoriq-deliver-video-now.yml', 'tayvoriq-contabo-controller.yml',
                 'tayvoriq-production-green-promoter.yml'):
        data = yaml.safe_load((ROOT / '.github/workflows' / name).read_text())
        for job in data['jobs'].values():
            for step in job.get('steps', []):
                shell = step.get('run', '')
                for match in re.finditer(r"[^\n]*python[^\n]*<<['\"]?([A-Z_][A-Z_0-9]*)['\"]?\n(.*?)\n\1(?:\n|$)", shell, re.S):
                    ast.parse(match.group(2), filename=name + ':' + step.get('name', 'step'))
