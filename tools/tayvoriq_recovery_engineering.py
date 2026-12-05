"""Give an exhausted private repair one durable technical owner and evidence task."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from datetime import datetime, timezone
from tayvoriq_native_voice_diagnostic_job import next_tick

ACTION = "CONTABO_ENGINEERING"
ROOT = Path('.github/state/recovery-engineering')
FIELDS = ('request_id', 'source_context_sha256', 'controller_run_id', 'worker_run_id',
          'artifact_id', 'implementation_sha')


def task_for(result, pointer):
    repair = result.get('contabo_repair') or {}
    if (repair.get('state') != 'RECOVERY_EXHAUSTED' or result.get('action') != 'NONE'
            or repair.get('quality_gates_weakened') is not False):
        return None
    task = {key: repair.get(key) for key in FIELDS}
    if (any(task[key] != pointer.get(key) for key in ('request_id', 'source_context_sha256'))
            or task['controller_run_id'] != pointer.get('golden_path_run_id')
            or task['worker_run_id'] != pointer.get('execution_run_id')
            or any(type(task[key]) is not int or task[key] <= 0
                   for key in ('controller_run_id', 'worker_run_id', 'artifact_id'))
            or not re.fullmatch(r'[a-f0-9]{40}', str(task['implementation_sha']))):
        return None
    task.update(schema='tayvoriq-recovery-engineering-v1', owner='TAYVORIQ-Produktionstechnik',
                failure_code=repair.get('failure_code', 'PRIVATE_REPAIR_DIAGNOSIS_REQUIRED'),
                diagnostic_state=repair.get('diagnostic_state', 'UNVERIFIED'),
                quality_gates_weakened=False, publish_allowed=False)
    task['decision_key'] = hashlib.sha256(json.dumps(task, sort_keys=True).encode()).hexdigest()
    return task


def reconcile(result, pointer, read, previous=None):
    task = task_for(result, pointer)
    if not task:
        return
    if (previous and all(previous.get(key) == task.get(key) for key in FIELDS)
            and re.fullmatch(r'[a-f0-9]{64}', str(previous.get('decision_key') or ''))):
        task['decision_key'] = previous['decision_key']
    saved = read(ROOT / (task['decision_key'] + '.json'))
    result.update(recovery_engineering=task, decision_key=task['decision_key'])
    if saved and all(saved.get(key) == value for key, value in task.items()):
        result['recovery_engineering'] = saved
        result.update(action='NONE', state='TECHNICAL_ESCALATION', reason='RECOVERY_ENGINEERING_TASK_RECORDED')
        result['next_check_at'] = next_tick(datetime.now(timezone.utc))
    else:
        result.update(action=ACTION, state='DIAGNOSTIC_REQUIRED', reason='EXHAUSTED_REPAIR_REQUIRES_ENGINEERING')


def record(task, api):
    """A stable task marker recovers a lost issue response without duplicating it."""
    marker = 'tayvoriq-recovery-engineering:' + task['decision_key']
    found = []
    page = 1
    while True:
        issues = api(f'issues?state=all&per_page=100&page={page}')
        found.extend(issue for issue in issues if marker in (issue.get('body') or ''))
        if len(issues) < 100:
            break
        page += 1
    if len(found) > 1:
        raise ValueError('ENGINEERING_TASK_DUPLICATE')
    if found:
        issue = found[0]
    else:
        cause = {'AMBIGUOUS_SCENE_FRAME_BOUNDARY':
                 'The scene repair rejected ambiguous frame boundaries in its rounded duration report.'}.get(
                     task['failure_code'], 'Read the exact private failure evidence before proposing a repair.')
        body = ('<!-- ' + marker + ' -->\n\n' + cause + '\n\n' +
                json.dumps(task, indent=2) + '\n\n' +
                'Required: reproduce, targeted tested code fix, verified Production Green, '
                'resume the retained checkpoint, full quality gates, confirmed review delivery. '
                'No new topic, full restart, quality override, or publication is authorized by this task.')
        issue = api('issues', {'title': '[P1] Diagnose exhausted repair: ' + task['request_id'], 'body': body})
    return {**task, 'state': 'ESCALATED', 'issue_url': issue['html_url'], 'issue_number': issue['number']}


def checkpoint_progress(result, current):
    repair = result.get('contabo_repair') or {}
    phases = repair.get('checkpoint_completed_phases')
    if not phases or repair.get('quality_gates_weakened') is not False:
        return None
    identity = dict(request_id=repair['request_id'], source_context_sha256=repair['source_context_sha256'],
                    run_id=repair['controller_run_id'], run_attempt=1)
    if current and any(current.get(key) != value for key, value in identity.items()):
        return None
    known = {'preflight', 'script', 'scenes', 'voice', 'render'}
    completed = (set(current.get('completed_phases') or []) - {'quality'}) | (set(phases) & known)
    events = list(current.get('events') or [])
    confirmed_at = repair.get('checkpoint_confirmed_at')
    if confirmed_at:
        for phase in sorted(set(phases) & known):
            platforms = [None] if phase == 'preflight' else ['youtube_shorts', 'tiktok']
            for platform in platforms:
                call = f'checkpoint-confirmation:{phase}:{platform or "all"}'
                if not any(row.get('call_id') == call for row in events):
                    events.append(dict(phase=phase, platform=platform, status='completed', at=confirmed_at,
                                       call_id=call, proof_source='retained_checkpoint'))
    return {**current, **identity, 'schema': 'tayvoriq-production-progress-v1',
            'completed_phases': sorted(completed), 'events': events[-40:],
            'checkpoint_evidence': {'artifact_id': repair['artifact_id'],
                'checkpoint_sha256': repair['checkpoint_proof_sha256'],
                'confirmed_at': repair.get('checkpoint_confirmed_at'),
                'quality_state': 'FAILED' if repair.get('quality_failed') is True else 'UNCONFIRMED',
                'quality_passed': False},
            'current': {'phase': 'repair', 'status': 'failed', 'at': repair.get('stopped_at')}}


def main():
    result = json.loads(Path('/tmp/tayvoriq-lifecycle-decision.json').read_text())
    task = result['recovery_engineering']
    repo = os.environ['GITHUB_REPOSITORY']
    def api(path, payload=None):
        command = ['gh', 'api', 'repos/' + repo + '/' + path]
        if payload is not None:
            command += ['--method', 'POST', '--input', '-']
        return json.loads(subprocess.check_output(command,
            input=json.dumps(payload) if payload is not None else None, text=True, timeout=30))
    saved = record(task, api)
    ROOT.mkdir(parents=True, exist_ok=True)
    (ROOT / (task['decision_key'] + '.json')).write_text(json.dumps(saved, indent=2) + '\n')
    result.update(recovery_engineering=saved, action='NONE', state='TECHNICAL_ESCALATION',
                  reason='RECOVERY_ENGINEERING_TASK_RECORDED', next_check_at=next_tick(datetime.now(timezone.utc)))
    Path('/tmp/tayvoriq-lifecycle-decision.json').write_text(json.dumps(result, indent=2) + '\n')


if __name__ == '__main__':
    main()
