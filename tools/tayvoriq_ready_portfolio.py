"""Park verified films separately from publication approval; resume without rendering."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import re

POINTER = '.github/state/tayvoriq-active-production-request.json'
INVENTORY = 'state/tayvoriq-ready-portfolio.json'


def published_current(pointer, decision, publication):
    if not isinstance(decision, dict) or not isinstance(publication, dict):
        return False
    run = str(pointer.get('golden_path_run_id', ''))
    return (pointer.get('state') == 'COMPLETED'
            and decision.get('state') == 'APPROVED'
            and decision.get('request_id') == pointer.get('request_id')
            and decision.get('source_context_sha256') == pointer.get('source_context_sha256')
            and str(decision.get('review_id')) == run == str(publication.get('review_id'))
            and publication.get('state') == 'YOUTUBE_PUBLISHED'
            and bool(decision.get('decision_id'))
            and decision['decision_id'] == publication.get('decision_id')
            and decision.get('telegram_message_id') == publication.get('telegram_message_id')
            and publication.get('youtube', {}).get('status') == 'uploaded'
            and bool(publication.get('youtube', {}).get('video_id')))


def transition(request, decision, delivery, pointer, inventory, command, now,
               current_decision=None, current_publication=None):
    rid, run = command['request_id'], command['run_id']
    assert re.fullmatch(r'[A-Za-z0-9_-]{4,80}', rid) and type(run) is int and run > 0
    assert request['request_id'] == decision['request_id'] == delivery['request_id'] == rid
    assert request['golden_path_run_id'] == delivery['controller_run_id'] == run == int(decision['review_id'])
    assert request['source_context_sha256'] == decision['source_context_sha256'] == delivery['source_context_sha256']
    receipt = request['production_completion']
    assert receipt['state'] == 'REVIEW_READY' and receipt['quality_gates_weakened'] is False
    assert receipt['golden_path_run_id'] == run and not receipt.get('reference_only')
    assert receipt['telegram_message_id'] == decision['telegram_message_id'] == delivery['message_id']
    assert delivery['status'] == 'DELIVERED' and delivery.get('file_id')
    assert all(decision['files_sha256'][name] == delivery['files_sha256'][name]
               for name in ['index.html', 'short_youtube.mp4', 'short_tiktok.mp4'])
    inventory, decision = deepcopy(inventory), deepcopy(decision)
    videos = inventory.setdefault('videos', [])
    old = next((v for v in videos if v['run_id'] == run), None)
    if command['operation'] == 'park':
        assert decision['state'] in {'PENDING', 'HELD'}, 'VIDEO_ALREADY_DECIDED'
        assert pointer.get('state') != 'ACTIVE', 'PRODUCTION_BUSY'
        assert old or (pointer.get('request_id') == rid and pointer.get('golden_path_run_id') == run), 'CURRENT_REVIEW_CHANGED'
        item = old or dict(request_id=rid, run_id=run, topic=request['topic'],
            source_context_sha256=request['source_context_sha256'], pointer=deepcopy(pointer),
            produced_at=receipt['completed_at'], files_sha256=deepcopy(decision['files_sha256']))
        item.update(status='HELD', portfolio=command.get('portfolio') or 'TAYVORIQ · Bereit zur Veröffentlichung',
            parked_at=now, publish_allowed=False)
        if command.get('content_approved'):
            item['content_approval'] = dict(state='APPROVED', actor=command['actor'], at=now,
                note=command.get('note', ''), publication_authorized=False)
        decision['state'] = 'HELD'
        decision['portfolio_hold'] = dict(state='HELD', at=now, publication_authorized=False)
        if not old:
            videos.insert(0, item)
        if pointer.get('request_id') == rid and pointer.get('golden_path_run_id') == run:
            pointer = dict(schema='tayvoriq-active-production-request-v1', state='IDLE',
                reason='verified-video-parked-in-portfolio', updated_at=now,
                last_parked=dict(request_id=rid, run_id=run))
    else:
        if (command['operation'] == 'resume' and old and old['status'] == 'AWAITING_TELEGRAM'
                and old.get('recall_key') == command.get('id') and decision['state'] == 'PENDING'
                and pointer.get('request_id') == rid and pointer.get('golden_path_run_id') == run):
            return inventory, decision, pointer
        assert command['operation'] == 'resume' and old and old['status'] == 'HELD', 'HELD_VIDEO_REQUIRED'
        assert decision['state'] == 'HELD', 'HELD_DECISION_REQUIRED'
        assert (pointer.get('state') == 'IDLE'
                or published_current(pointer, current_decision, current_publication)), 'FINISH_OR_PARK_CURRENT_WORK_FIRST'
        pointer = deepcopy(old['pointer'])
        pointer.update(state='COMPLETED', reason='contabo-review-delivered', updated_at=now, allow_publish=False)
        decision['state'] = 'PENDING'
        decision['portfolio_hold'].update(state='RESUMED', resumed_at=now)
        old.update(status='AWAITING_TELEGRAM', recalled_at=now, recall_key=command.get('id'), publish_allowed=False)
    return inventory, decision, pointer


def apply(root, command):
    read = lambda p: json.loads((root / p).read_text())
    run, rid = command['run_id'], command['request_id']
    path = f'.automation/tayvoriq-artifact-decisions/{run}.json'
    assert not (root / f'.automation/tayvoriq-publications/{run}.json').exists(), 'VIDEO_ALREADY_IN_PUBLICATION'
    inventory = read(INVENTORY) if (root / INVENTORY).exists() else dict(schema='tayvoriq-ready-portfolio-v1', videos=[])
    pointer = read(POINTER)
    current_run = pointer.get('golden_path_run_id')
    optional = lambda p: read(p) if (root / p).is_file() else None
    values = transition(read(f'requests/{rid}.json'), read(path),
        read(f'run-status/contabo/review-deliveries/{run}.json'), pointer, inventory,
        command, datetime.now(timezone.utc).isoformat(),
        optional(f'.automation/tayvoriq-artifact-decisions/{current_run}.json'),
        optional(f'.automation/tayvoriq-publications/{current_run}.json'))
    for name, value in zip([INVENTORY, path, POINTER], values):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


if __name__ == '__main__':
    import sys
    apply(Path('.'), json.loads(Path(sys.argv[1]).read_text()))

