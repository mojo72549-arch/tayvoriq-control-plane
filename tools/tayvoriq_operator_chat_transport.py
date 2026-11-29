"""Relay status intents through the existing private Contents wakeup; no user text."""
import base64
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

CONTROL = 'mojo72549-arch/tayvoriq-control-plane'
STUDIO = 'mojo72549-arch/shorts-agent-studio'
MODEL = 'qwen3.5:4b'
SCHEMA = 'tayvoriq-operator-chat-relay-v1'
QUEUE = '.automation/operator-chat-queue/'
RESULTS = 'run-status/operator-chat/'
POINTER = '.github/state/tayvoriq-active-production-request.json'
INTENTS = {'now', 'eta', 'owner', 'scene', 'reason', 'proven', 'action', 'next', 'telegram'}
KEYS = {'now', 'eta', 'scene', 'lastScene', 'reason', 'proven', 'action', 'next', 'telegram'}
QUESTIONS = dict(now='Was passiert gerade?', eta='Wie lange bis zur Videofreigabe?',
    owner='Wer übernimmt den nächsten Schritt?', scene='Welche Szene wird bearbeitet?',
    reason='Warum ist die Produktion angehalten?', proven='Was ist bereits bestätigt?',
    action='Was muss ich tun?', next='Was passiert als Nächstes?', telegram='Was wurde zugestellt?')


def require(condition, code):
    if not condition:
        raise ValueError(code)


def github(repo, path, token=None, body=None):
    headers = {'Accept': 'application/vnd.github+json', 'Content-Type': 'application/json',
               'User-Agent': 'tayvoriq-chat-relay'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    request = Request(f'https://api.github.com/repos/{repo}/{path}', headers=headers,
        data=json.dumps(body).encode() if body is not None else None, method='PUT' if body is not None else 'GET')
    try:
        with urlopen(request, timeout=15) as response:
            return json.load(response)
    except HTTPError as error:
        if error.code == 404 and body is None:
            return None
        raise OSError('CHAT_GITHUB_HTTP_' + str(error.code)) from None


def read(repo, path, token, api):
    version = api(repo, 'contents/' + path + '?ref=main', token)
    return (json.loads(base64.b64decode(version['content'])), version['sha']) if version else (None, None)


def write_once(repo, path, document, token, api):
    previous, _ = read(repo, path, token, api)
    if previous is not None:
        require(previous == document, 'CHAT_REPLY_COLLISION')
        return
    body = {'branch': 'main', 'message': 'Record bound operator chat ' + document['reply'],
            'content': base64.b64encode(json.dumps(document, ensure_ascii=False).encode()).decode()}
    try:
        api(repo, 'contents/' + path, token, body)
    except OSError:
        # A lost acknowledgement or competing identical writer must not create a second queue.
        previous, _ = read(repo, path, token, api)
        require(previous == document, 'CHAT_WRITE_UNCONFIRMED')


def validate(envelope):
    require(isinstance(envelope, dict) and set(envelope) == {'reply', 'intent', 'request_id', 'run_id'},
            'CHAT_ENVELOPE_FIELDS_INVALID')
    require(re.fullmatch(r'[a-f0-9]{32}', str(envelope['reply'])) is not None, 'CHAT_REPLY_INVALID')
    require(isinstance(envelope['intent'], str) and envelope['intent'] in INTENTS, 'CHAT_INTENT_INVALID')
    require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}', str(envelope['request_id'])) is not None, 'CHAT_REQUEST_INVALID')
    require(type(envelope['run_id']) is int and envelope['run_id'] > 0, 'CHAT_RUN_INVALID')
    return envelope


def bind(envelope, pointer):
    validate(envelope)
    require(isinstance(pointer, dict) and pointer.get('schema') == 'tayvoriq-active-production-request-v1'
        and pointer.get('request_id') == envelope['request_id']
        and pointer.get('golden_path_run_id') == envelope['run_id']
        and re.fullmatch(r'[a-f0-9]{64}', str(pointer.get('source_context_sha256'))) is not None,
        'CHAT_ACTIVE_REQUEST_CHANGED')
    return {**envelope, 'source_context_sha256': pointer['source_context_sha256']}


def canonical_facts(root, binding, run):
    request = json.loads((root / 'requests' / (binding['request_id'] + '.json')).read_text())
    require(request.get('request_id') == binding['request_id'] and request.get('golden_path_run_id') == binding['run_id']
        and request.get('source_context_sha256') == binding['source_context_sha256']
        and run.get('id') == binding['run_id'], 'CHAT_FACT_BINDING_INVALID')
    facts = {'now': 'Der Produktionsstatus wird abgeglichen.', 'proven': 'Freigegebener Auftrag: ' + request['topic'],
        'eta': 'Eine bestätigte Zeit bis zur Videofreigabe liegt noch nicht vor.',
        'next': 'Der nächste Schritt muss durch den Orchestrator bestätigt werden.',
        'action': 'Für den technischen Produktionsablauf ist der Orchestrator zuständig.'}
    if run.get('status') in {'queued', 'waiting', 'pending', 'requested'}:
        facts['now'] = 'Der Produktionsauftrag wartet auf seine Ausführung.'
    elif run.get('status') == 'in_progress':
        facts['now'] = 'Der gebundene Produktionslauf ist aktiv.'
    elif run.get('status') == 'completed':
        facts['now'] = 'Der Produktionslauf ist beendet. Die Videofreigabe wird separat geprüft.'
    path = root / '.github/state/tayvoriq-lifecycle-decision.json'
    decision = json.loads(path.read_text()) if path.is_file() else {}
    repair = decision.get('contabo_repair') or {}
    if (run.get('status') == 'completed' and run.get('conclusion') == 'failure'
        and decision.get('request_id') == binding['request_id'] and str(decision.get('run_id')) == str(binding['run_id'])
        and repair.get('controller_run_id') == binding['run_id'] and repair.get('source_context_sha256') == binding['source_context_sha256']):
        from tayvoriq_contabo_operator_event import build_event
        event = build_event(decision)
        facts.update(now='Produktion gestoppt.', reason=event['cause'], proven=event['done'], next=event['next'])
        if event.get('diagnostic_operation') == 'retained_voice_engineering_review':
            facts['action'] = event['decision_required']
    return {key: value[:1300] for key, value in facts.items() if isinstance(value, str) and value}


def public_result(job, result):
    require(result.get('schema') == SCHEMA and result.get('binding') == job['binding']
        and result.get('reply') == job['reply'] and type(result.get('worker_run_id')) is int
        and result['worker_run_id'] > 0, 'CHAT_ANSWER_BINDING_INVALID')
    require(result.get('state') in {'answered', 'unavailable'}, 'CHAT_ANSWER_STATE_INVALID')
    keys = result.get('keys')
    if result['state'] == 'answered':
        require(result.get('model') == MODEL and isinstance(keys, list) and 1 <= len(keys) <= 4
            and all(isinstance(key, str) and key in KEYS and key in job['facts'] for key in keys), 'CHAT_ANSWER_KEYS_INVALID')
    return {'schema': SCHEMA, 'reply': job['reply'], 'binding': job['binding'],
        'state': result['state'], 'worker_run_id': result['worker_run_id'],
        'model': MODEL if result['state'] == 'answered' else None,
        'keys': list(dict.fromkeys(keys)) if result['state'] == 'answered' else [],
        'code': None if result['state'] == 'answered' else 'ANSWER_NOT_VERIFIED'}


def relay(envelope, root, *, api=github, pause=time.sleep, polls=30):
    root = Path(root)
    public = os.environ['CHAT_PUBLIC_TOKEN']
    private = os.environ['CHAT_PRIVATE_READ_TOKEN']
    wake = os.environ.get('CHAT_PRIVATE_WRITE_TOKEN') or private
    binding = bind(envelope, json.loads((root / POINTER).read_text()))
    path = RESULTS + binding['reply'] + '.json'
    prior, _ = read(CONTROL, path, public, api)
    if prior:
        require(prior.get('binding') == binding, 'CHAT_REPLY_COLLISION')
        return prior
    queue_path = QUEUE + binding['reply'] + '.json'
    job, _ = read(STUDIO, queue_path, private, api)
    if job is None:
        run = api(CONTROL, 'actions/runs/' + str(binding['run_id']), public)
        job = {'schema': SCHEMA, 'reply': binding['reply'], 'binding': binding,
               'expires_at': int(time.time()) + 240, 'facts': canonical_facts(root, binding, run)}
        write_once(STUDIO, queue_path, job, wake, api)
    require(job.get('binding') == binding and job.get('schema') == SCHEMA, 'CHAT_QUEUE_BINDING_INVALID')
    for index in range(polls):
        result, _ = read(STUDIO, path, private, api)
        if result:
            output = public_result(job, result)
            write_once(CONTROL, path, output, public, api)
            return output
        if index + 1 < polls:
            pause(5)
    output = {'schema': SCHEMA, 'reply': binding['reply'], 'binding': binding,
              'state': 'unavailable', 'code': 'WORKER_RESULT_UNCONFIRMED', 'model': None, 'keys': []}
    write_once(CONTROL, path, output, public, api)
    return output


def consume(root, *, api=github, choose=None):
    if choose is None:
        from tayvoriq_operator_chat import choose
    token = os.environ['CHAT_PRIVATE_READ_TOKEN']
    worker = int(os.environ['GITHUB_RUN_ID'])
    pointer, _ = read(CONTROL, POINTER, None, api)
    jobs = []
    for path in (Path(root) / QUEUE).glob('*.json'):
        job = json.loads(path.read_text())
        # Old records stay as receipts but never consume runner/API time again.
        if type(job.get('expires_at')) is int and time.time() < job['expires_at']:
            jobs.append((job['expires_at'], path))
    processed = 0
    for _, path in sorted(jobs):
        job = json.loads(path.read_text()); binding = job['binding']; reply = job['reply']
        require(path.stem == reply and job.get('schema') == SCHEMA, 'CHAT_QUEUE_INVALID')
        existing, _ = read(STUDIO, RESULTS + reply + '.json', token, api)
        if existing:
            public_result(job, existing)
            continue
        keys = []
        try:
            require(bind({key: binding[key] for key in ('reply', 'intent', 'request_id', 'run_id')}, pointer) == binding,
                    'CHAT_ACTIVE_REQUEST_CHANGED')
            require(time.time() < job['expires_at'], 'CHAT_QUEUE_EXPIRED')
            keys = choose(QUESTIONS[binding['intent']], job['facts'])
        except (ValueError, OSError, TypeError, KeyError, AttributeError):
            keys = []
        result = {'schema': SCHEMA, 'reply': reply, 'binding': binding, 'worker_run_id': worker,
                  'state': 'answered' if keys else 'unavailable', 'model': MODEL if keys else None, 'keys': keys}
        public_result(job, result)
        write_once(STUDIO, RESULTS + reply + '.json', result, token, api)
        processed += 1
        if processed >= 4:
            break


if __name__ == '__main__':
    if sys.argv[1] == 'relay':
        event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text())
        relay(event['client_payload'], Path.cwd())
    elif sys.argv[1] == 'consume':
        consume(Path(sys.argv[2]))
    else:
        raise SystemExit('CHAT_MODE_INVALID')
