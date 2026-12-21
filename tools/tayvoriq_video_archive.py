"""Build the durable archive from publication receipts, without publishing anything."""
from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timezone
from pathlib import Path

ARCHIVE = 'state/tayvoriq-video-archive.json'
VIDEO_ID = re.compile(r'[A-Za-z0-9_-]{11}')


def read(path):
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def dated(value):
    try:
        date = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return str(value) if date.tzinfo else None
    except ValueError:
        return None


def platform_receipts(publication, approval, review_id):
    """An upload claim, approval or downloadable package is never publication proof."""
    if str(publication.get('review_id')) != review_id:
        return None
    youtube = {'status': 'UNVERIFIED', 'url': None, 'published_at': None}
    tiktok = {'status': 'UNVERIFIED', 'url': None, 'published_at': None}
    if (publication.get('platform') == 'youtube' and publication.get('privacy') == 'public'
            and publication.get('idempotency_lock') is True
            and VIDEO_ID.fullmatch(str(publication.get('video_id') or ''))
            and publication.get('url') == 'https://www.youtube.com/shorts/' + publication['video_id']
            and dated(publication.get('published_at'))):
        youtube = {'status': 'PUBLISHED', 'url': publication['url'],
                   'published_at': publication['published_at'], 'video_id': publication['video_id']}
    result = publication.get('youtube') or {}
    legacy_url=result.get('url')
    legacy_id=str(result.get('video_id') or '')
    if (publication.get('status')=='APPROVED' and publication.get('platform_upload_performed') is True
            and publication.get('publication_pending') is False
            and publication.get('upload_status')=='PUBLISHED_YOUTUBE'
            and (publication.get('youtube_privacy') or result.get('privacy'))=='public'
            and VIDEO_ID.fullmatch(legacy_id)
            and legacy_url in {'https://www.youtube.com/shorts/'+legacy_id,
                               'https://www.youtube.com/watch?v='+legacy_id}
            and dated(publication.get('published_at'))):
        youtube={'status':'PUBLISHED','url':legacy_url,'video_id':legacy_id,
                 'published_at':publication['published_at'],'receipt_kind':'legacy_review_publication_result'}
    if (publication.get('state') == 'YOUTUBE_PUBLISHED'
            and approval.get('state') == 'APPROVED'
            and str(approval.get('review_id')) == review_id
            and publication.get('decision_id') == approval.get('decision_id')
            and approval.get('decision_id')
            and result.get('status') == 'uploaded'
            and VIDEO_ID.fullmatch(str(result.get('video_id') or ''))
            and result.get('url') in {'https://www.youtube.com/shorts/' + result['video_id'],
                                      'https://www.youtube.com/watch?v=' + result['video_id']}):
        youtube = {'status': 'PUBLISHED', 'url': result['url'], 'video_id': result['video_id'],
                   'published_at': dated(publication.get('published_at'))}
    # TikTok needs an actual platform receipt. Delivery to Telegram is insufficient.
    tt = publication.get('tiktok') or {}
    if (tt.get('status') == 'PUBLISHED' and tt.get('verified') is True
            and re.fullmatch(r'https://www\.tiktok\.com/@[\w.]+/video/\d+', str(tt.get('url') or ''))
            and dated(tt.get('published_at'))):
        tiktok = {'status': 'PUBLISHED', 'url': tt['url'], 'published_at': tt['published_at']}
    elif (publication.get('tiktok_status') == 'TIKTOK_PUBLISHED'
          and publication.get('decision_id') and publication['decision_id'] == approval.get('decision_id')
          and isinstance(publication.get('tiktok_post_ids'), list)
          and publication['tiktok_post_ids'] and all(re.fullmatch(r'[1-9]\d{15,20}',str(i))
                                                       for i in publication['tiktok_post_ids'])):
        # Never borrow the YouTube timestamp or use the API poll as the upload time.
        tiktok.update(status='POST_IDS_RECEIVED', post_ids=publication['tiktok_post_ids'])
    elif (publication.get('tiktok_status') == 'MANUAL_UPLOAD_REQUIRED'
          or approval.get('tiktok_status') == 'MANUAL_UPLOAD_REQUIRED'):
        tiktok['status'] = 'MANUAL_UPLOAD_REQUIRED'
    if youtube['status'] != 'PUBLISHED' and tiktok['status'] != 'PUBLISHED':
        return None
    return {'youtube': youtube, 'tiktok': tiktok}


def build(root):
    old = read(root / ARCHIVE)
    records = {str(r['review_id']): r for r in old.get('records', [])
               if isinstance(r, dict) and re.fullmatch(r'\d{1,20}', str(r.get('review_id', '')))}
    requests = {}
    for path in (root / 'requests').glob('*.json'):
        request = read(path)
        run = request.get('golden_path_run_id')
        if type(run) is int:
            requests[str(run)] = request
    receipts={}
    for folder in ('.automation/tayvoriq-publications','.automation/tayvoriq-reviews',
                   '.automation/tayvoriq-direct-reviews'):
        for path in sorted((root/folder).glob('*.json')):
            receipts.setdefault(path.stem,path)
    for path in receipts.values():
        rid = path.stem
        if not re.fullmatch(r'\d{1,20}', rid):
            continue
        publication = read(path)
        decision_path = root / '.automation/tayvoriq-artifact-decisions' / path.name
        approval = read(decision_path) or read(root / '.automation/tayvoriq-reviews' / path.name)
        platforms = platform_receipts(publication, approval, rid)
        if not platforms:
            continue
        request = requests.get(rid, {})
        payload = approval.get('published_payload') or {}
        receipt = request.get('production_completion') or {}
        source = request.get('source_context') or {}
        evidence_files = sorted((root / 'run-status/production').glob(rid + '-*.json'),
                                key=lambda p: int(p.stem.split('-')[-1]))
        evidence = read(evidence_files[-1]) if evidence_files else {}
        bound = (str(evidence.get('run_id')) == rid
                 and evidence.get('source_request_id') == request.get('request_id')
                 and evidence.get('source_context_sha256') == request.get('source_context_sha256'))
        review_delivered = (receipt.get('state') == 'REVIEW_READY'
                            and receipt.get('golden_path_run_id') == int(rid)
                            and receipt.get('reference_only') is not True
                            and receipt.get('quality_gates_weakened') is False
                            and type(receipt.get('telegram_message_id')) is int
                            and receipt['telegram_message_id'] > 0)
        review_url = approval.get('review_url')
        if not review_url and review_delivered:
            review_url = f'https://mojo72549-arch.github.io/mind-reset-daily/tayvoriq/runs/{rid}/'
        complete = all(item['status'] == 'PUBLISHED' for item in platforms.values())
        record = {
            'review_id': rid, 'request_id': request.get('request_id'), 'run_id': int(rid),
            'topic': request.get('topic') or payload.get('title') or approval.get('title'),
            'slot': request.get('slot') or next((slot for slot in ('morning', 'evening')
                    if f'-{slot}-' in str(request.get('selection_id', ''))), None),
            'production_date': receipt.get('completed_at'),
            'published_at': publication.get('published_at') or approval.get('published_at'),
            'state': 'PUBLISHED' if complete else 'PARTIALLY_PUBLISHED',
            'fully_published': complete, 'publication_offered': False,
            'platforms': platforms, 'review_url': review_url,
            'videos': {'youtube': approval.get('youtube_video_url'),
                       'tiktok': approval.get('tiktok_video_url')},
            'sources': source.get('sources') or [],
            'source_context': source or None,
            'script': source.get('story_first_script_body'),
            'script_kind': 'source_context_draft',
            'final_scripts': evidence.get('scripts') if bound else None,
            'source_context_sha256': request.get('source_context_sha256'),
            'history': request.get('state_history') or [],
            'quality': evidence.get('scores') if bound else None,
            'tools': evidence.get('tools') if bound else None,
            'metrics': {'youtube': None, 'tiktok': None},
            'evidence': {'publication': str(path.relative_to(root)),
                         'request': f'requests/{request["request_id"]}.json' if request else None,
                         'production': str(evidence_files[-1].relative_to(root)) if bound else None},
        }
        if (approval.get('review_channel') in {'control_center', 'portfolio_telegram'}
                and publication.get('review_channel') == approval['review_channel']):
            release_id = str(approval.get('portfolio_release_id') or '')
            if re.fullmatch(r'[a-z0-9-]{3,60}', release_id):
                record['control_center_release'] = {'id': release_id, 'review_id': int(rid)}
                record['request_id'] = record['request_id'] or approval.get('request_id')
                record['source_context_sha256'] = record['source_context_sha256'] or approval.get('source_context_sha256')
                record['history'].append({'state': 'VIDEO_APPROVED', 'at': approval.get('decided_at'),
                                          'actor': approval.get('decided_via')})
        paired = approval.get('platform_plan') or {}
        if paired.get('policy') == 'PLATFORM_TRENDS_V1' and all(paired.get(p) for p in platforms):
            record['slot'] = paired['slot']
            record['trend_scope'] = paired['youtube']['scope']
            record['topic'] = paired['youtube']['title']
            record['source_context'] = paired['youtube']['source_context']
            record['sources'] = record['source_context']['sources']
            for platform, entry in platforms.items():
                brief = paired[platform]
                entry.update(topic=brief['title'], trend_scope=brief['scope'],
                             sources=brief['source_context']['sources'],
                             source_context_sha256=brief['source_context_sha256'])
        if review_delivered and review_url:
            for platform in ('youtube', 'tiktok'):
                record['videos'][platform] = record['videos'][platform] or review_url + f'short_{platform}.mp4'
        if approval.get('status')=='APPROVED' and dated(approval.get('approved_at')):
            record['history'].append({'state':'VIDEO_APPROVED','at':approval['approved_at'],
                                      'actor':approval.get('approved_via')})
        if dated(record['published_at']):
            record['history'].append({'state':'YOUTUBE_PUBLISHED','at':record['published_at'],
                                      'actor':'stored_platform_receipt'})
        previous=records.get(rid,{})
        # Retiring queue/request files must not erase an already verified archive.
        for key in ('request_id','topic','slot','production_date','published_at','review_url','sources','source_context',
                    'script','final_scripts','source_context_sha256','quality','tools'):
            if record.get(key) in (None, [], {}, '') and previous.get(key) not in (None, [], {}, ''):
                record[key]=previous[key]
        for key in ('videos','evidence','metrics'):
            record[key]={**(previous.get(key) or {}),**{k:v for k,v in record[key].items() if v is not None}}
        history=[]
        for event in [*(previous.get('history') or []),*record['history']]:
            if event not in history:
                history.append(event)
        record['history']=history
        for platform,prior in (previous.get('platforms') or {}).items():
            if prior.get('status')=='PUBLISHED' and record['platforms'].get(platform,{}).get('status')!='PUBLISHED':
                record['platforms'][platform]=prior
        record['fully_published']=all(item['status']=='PUBLISHED' for item in record['platforms'].values())
        record['state']='PUBLISHED' if record['fully_published'] else 'PARTIALLY_PUBLISHED'
        records[rid] = record
    for path in sorted((root/'.automation/tayvoriq-artifact-decisions').glob('*.json')):
        approval=read(path);rid=path.stem;request=requests.get(rid,{})
        receipt=request.get('production_completion') or {}
        previous=(approval.get('rework') or {}).get('previous_version') or {}
        if not (re.fullmatch(r'\d{1,20}',rid) and approval.get('schema')=='tayvoriq-artifact-approval'
                and approval.get('state')=='REJECTED' and str(approval.get('review_id'))==rid
                and approval.get('request_id')==request.get('request_id') and request.get('request_id')
                and approval.get('source_context_sha256')==request.get('source_context_sha256')
                and request.get('source_context_sha256')
                and previous.get('state')=='ARCHIVED_REJECTED' and dated(previous.get('archived_at'))
                and receipt.get('state')=='REVIEW_READY' and receipt.get('golden_path_run_id')==int(rid)
                and receipt.get('quality_gates_weakened') is False and receipt.get('reference_only') is not True
                and type(receipt.get('telegram_message_id')) is int and receipt['telegram_message_id']>0
                and approval.get('telegram_message_id')==receipt['telegram_message_id']):
            continue
        if any(p.get('status')=='PUBLISHED' for p in records.get(rid,{}).get('platforms',{}).values()):
            continue
        url=f'https://mojo72549-arch.github.io/mind-reset-daily/tayvoriq/runs/{rid}/'
        records[rid]=dict(review_id=rid,run_id=int(rid),request_id=request['request_id'],topic=request.get('topic'),
            kind='rejected_version',state='REJECTED',fully_published=False,publication_offered=False,
            production_date=receipt.get('completed_at'),published_at=None,archived_at=previous['archived_at'],
            rejection_reason=approval.get('rejection_reason'),slot=request.get('slot'),review_url=url,
            videos={p:url+f'short_{p}.mp4' for p in ('youtube','tiktok')},
            platforms={p:dict(status='REJECTED',url=None,published_at=None) for p in ('youtube','tiktok')},
            sources=(request.get('source_context') or {}).get('sources') or [],
            source_context_sha256=request['source_context_sha256'],history=[dict(state='REJECTED',at=approval.get('decided_at'))],
            audio_reuse=(approval.get('rework') or {}).get('audio_reuse'),
            evidence=dict(decision=str(path.relative_to(root)),request=f"requests/{request['request_id']}.json"))
    # YouTube is the required publication target. Keep the independent TikTok
    # receipt truthful, including for historical records whose queue was retired.
    for record in records.values():
        record['required_platforms'] = ['youtube']
        record['optional_platforms'] = ['tiktok']
        youtube = (record.get('platforms') or {}).get('youtube') or {}
        video_id = str(youtube.get('video_id') or '')
        url = youtube.get('url') or ''
        if not video_id:
            match = re.fullmatch(r'https://www\.youtube\.com/(?:shorts/|watch\?v=)([\w-]{11})', url)
            video_id = match.group(1) if match else ''
        record['workflow_complete'] = (record.get('kind') != 'rejected_version'
            and youtube.get('status') == 'PUBLISHED' and bool(VIDEO_ID.fullmatch(video_id))
            and url in {'https://www.youtube.com/shorts/' + video_id,
                        'https://www.youtube.com/watch?v=' + video_id})
        if record['workflow_complete']:
            record['state'] = 'PUBLISHED'
    return {'schema': 'tayvoriq-video-archive-v1',
            'records': sorted(records.values(), key=lambda r: r['run_id'], reverse=True)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('.'))
    args = parser.parse_args()
    archive = build(args.root)
    target = args.root / ARCHIVE
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(archive, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'records': len(archive['records']),
                      'fully_published': sum(r['fully_published'] for r in archive['records'])}))


if __name__ == '__main__':
    main()
