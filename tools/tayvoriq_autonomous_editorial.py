"""Plan autonomous editorial review slots using durable receipts, never publish.

The scheduler may only start a separately verified story through the existing
story dispatcher. Planning and execution receipts are distinct. No human
approval is synthesized, and the final video decision remains mandatory.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import hashlib
import json
import re

ZONE=ZoneInfo('Europe/Berlin')
POLICY='config/tayvoriq-autonomous-editorial-v1.json'
STATE='state/tayvoriq-autonomous-editorial.json'
ACTOR='editorial_scheduler'
SOURCE='scheduled_story_review'
REFERENCE='46871715159'
SLOTS={'midday':(720,840),'afternoon':(930,1050)}
CATEGORIES={'current_trend':40,'history_present':30,'true_story':20,'future_technology':10}

def read(path):
    try:
        data=json.loads(Path(path).read_text(encoding='utf-8'))
        return data if isinstance(data,dict) else {}
    except (OSError,ValueError):
        return {}

def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

def time(value):
    try:
        stamp=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        return stamp.astimezone(ZONE) if stamp.tzinfo else None
    except (ValueError,TypeError):
        return None

def slot_at(now):
    now=now.astimezone(ZONE)
    minute=now.hour*60+now.minute
    return next((name for name,(start,end) in SLOTS.items() if start<=minute<end),None)

def published(record):
    yt=(record.get('platforms') or {}).get('youtube') or {}
    match=re.fullmatch(r'https://www\.youtube\.com/(?:shorts/|watch\?v=)([\w-]{11})',str(yt.get('url') or ''))
    return (record.get('kind')!='rejected_version' and yt.get('status')=='PUBLISHED'
            and match is not None and (not yt.get('video_id') or yt['video_id']==match.group(1)))

def content_key(row):
    plan=(row.get('source_context') or {}).get('story_plan') or {}
    if plan.get('episode_id'):
        return ('story',plan.get('series_id'),plan.get('season_id'),plan['episode_id'])
    return ('topic',' '.join(str(row.get('topic') or row.get('request_id') or row.get('review_id')).casefold().split()))

def daily_count(requests,day):
    return len({content_key(r) for r in requests if r.get('status') not in {'CANCELLED','EXPIRED'}
                and time(r.get('approved_at')) and time(r['approved_at']).date()==day})

def capacity(records,day):
    counts={}
    for record in records:
        if not published(record):
            continue
        yt=record['platforms']['youtube']
        stamp=time(yt.get('published_at') or record.get('published_at'))
        if stamp:
            counts.setdefault(stamp.date(),set()).add(content_key(record))
    return 4 if all(len(counts.get(day-timedelta(days=i),set()))>=3 for i in (1,2,3)) else 3

def prior_complete(pointer,records):
    if not pointer:
        return False
    if pointer.get('state')=='IDLE' and not pointer.get('request_id'):
        return True
    if pointer.get('state')!='COMPLETED':
        return False
    return any(published(r) and r.get('request_id')==pointer.get('request_id')
               and str(r.get('run_id'))==str(pointer.get('golden_path_run_id'))
               and r.get('source_context_sha256')==pointer.get('source_context_sha256')
               and bool(pointer.get('source_context_sha256')) for r in records)

def category(plan):
    return plan.get('editorial_category') if plan.get('editorial_category') in CATEGORIES else 'true_story'

def route_ready(plan, profile):
    """Fail closed: a general profile flag or a good old video is not new-plan proof."""
    from tayvoriq_story_profile import validate_plan
    try:
        validate_plan(plan)
        route=plan.get('production_route') or {}
        proof=route.get('verification_receipt') or {}
        unbound={k:v for k,v in plan.items() if k!='production_route'}
        # The existing pilot validator is still the execution authority. Until
        # it is expanded with verified new routes, no new pilot is admitted.
        return (profile.get('enabled') is True and not route
                and plan.get('autonomous_style_verification',{}).get('reference_review_id')==REFERENCE
                and plan.get('autonomous_style_verification',{}).get('all_scene_voice_and_visual_gates_passed') is True
                and plan.get('autonomous_style_verification',{}).get('implementation_sha')==profile.get('implementation_sha')
                and profile.get('contract_tests_passed') is True
                and re.fullmatch(r'[0-9a-f]{40}',str(profile.get('implementation_sha') or '')) is not None
                and type(plan.get('autonomous_style_verification',{}).get('verification_run_id')) is int
                and plan['autonomous_style_verification']['verification_run_id']>0
                and plan['autonomous_style_verification'].get('plan_sha256')==digest({k:v for k,v in unbound.items() if k!='autonomous_style_verification'})
                and plan['autonomous_style_verification'].get('quality_gates_weakened') is False)
    except (ValueError,KeyError,TypeError):
        return False

def scheduled_authority(request):
    proof=request.get('scheduled_editorial') or {}
    stamp=time(request.get('approved_at'))
    if not stamp or not isinstance(proof,dict):
        return False
    slot=slot_at(stamp)
    day=stamp.date().isoformat()
    action=f'auto-story-{day.replace("-","")}-{slot}'
    return bool(slot and request.get('source')==SOURCE and request.get('approved_via')==ACTOR
        and request.get('request_id')=='story-'+action and request.get('approval_key')=='story:'+ACTOR+':'+action
        and request.get('telegram_message_id') is None
        and request.get('approval_required_before_youtube_publish') is True
        and request.get('tiktok_delivery')=='telegram_manual'
        and proof.get('schema')=='tayvoriq-autonomous-review-authority-v1'
        and proof.get('day')==day and proof.get('slot')==slot
        and proof.get('episode_id')==request.get('selection_id')
        and proof.get('plan_sha256')==request.get('story_plan_sha256')
        and proof.get('reference_review_id')==REFERENCE
        and re.fullmatch('[a-f0-9]{64}',str(proof.get('policy_sha256') or ''))
        and proof.get('publication_authorized') is False)

def plan_day(root,now):
    from tayvoriq_video_archive import build
    from tayvoriq_story_series_progress import next_episode
    root=Path(root);now=now.astimezone(ZONE)
    policy=read(root/POLICY)
    if policy.get('schema')!='tayvoriq-autonomous-editorial-v1':
        raise ValueError('EDITORIAL_POLICY_INVALID')
    archive=build(root)
    records=archive['records']
    requests=[read(path) for path in (root/'requests').glob('*.json')]
    profile=read(root/'config/tayvoriq-story-profile.json')
    pointer=read(root/'.github/state/tayvoriq-active-production-request.json')
    slot=slot_at(now)
    count=daily_count(requests,now.date())
    limit=capacity(records,now.date())
    published_keys={content_key(r) for r in records if published(r)}
    requested_keys={content_key(r) for r in requests if r.get('status') not in {'CANCELLED','EXPIRED','REJECTED'}}
    tasks=[];candidates=[]
    for series_id in profile.get('series',[]):
        if not re.fullmatch(r'[a-z0-9-]{3,60}',series_id):
            continue
        season=read(root/'config/story-series'/f'{series_id}.json')
        if not season or not season.get('episodes'):
            continue
        next_item=next_episode(season,archive)
        if not next_item:
            continue
        ep=next_item['episode_id']
        plan=read(root/'config/story-episodes'/f'{ep}.json')
        task={'episode_id':ep,'title':next_item.get('title'),'category':category(plan),
              'state':'PREPARATION_REQUIRED','reason':'Exact plan, independent evidence, scene-specific voice/visual proof and current verified production route required.'}
        if (plan.get('episode_id')==ep and plan.get('series_id')==series_id
            and plan.get('season_id')==season.get('season_id')
            and plan.get('episode_number')==next_item.get('episode_number') and route_ready(plan,profile)):
            task.update(state='VERIFIED_PLAN_READY',reason=None)
            key=content_key({'source_context':{'story_plan':plan}})
            if key not in published_keys|requested_keys:
                candidates.append(plan)
        tasks.append(task)
    # Standalone verified stories and technology/history-present plans also
    # compete, but the currently paused generic route cannot admit them.
    for ep in profile.get('episodes',[]):
        if not re.fullmatch(r'[a-z0-9-]{3,60}',ep):
            continue
        plan=read(root/'config/story-episodes'/f'{ep}.json')
        if plan.get('series_id') or plan.get('episode_id')!=ep:
            continue
        key=content_key({'source_context':{'story_plan':plan}})
        if key in published_keys|requested_keys:
            continue
        ready=route_ready(plan,profile)
        tasks.append({'episode_id':ep,'title':plan.get('title'),'category':category(plan),
                      'state':'VERIFIED_PLAN_READY' if ready else 'PREPARATION_REQUIRED',
                      'reason':None if ready else 'Verified production and approved narrator-style proof missing.'})
        if ready:
            candidates.append(plan)
    # A missing archive/pointer must never be treated as permission to start.
    archive_ok=read(root/'state/tayvoriq-video-archive.json').get('schema')=='tayvoriq-video-archive-v1'
    # Keep one place for the existing evening slot, and only open the fourth
    # after actual comparable daily output has been observed.
    available=bool(slot and count<limit-1 and (slot!='afternoon' or limit==4))
    if not archive_ok or not prior_complete(pointer,records):
        status='HOLD_ACTIVE_OR_UNCONFIRMED_REVIEW'
    elif not available:
        status='OUTSIDE_EXTRA_WINDOW_OR_CAPACITY'
    elif not candidates:
        status='PREPARATION_REQUIRED'
    elif policy.get('rollout',{}).get('scheduled_story_dispatch_enabled') is not True:
        status='HOLD_UNTIL_RUNTIME_VERIFIED'
    else:
        status='READY_FOR_REVIEW_ONLY_DISPATCH'
    # Compare known categories only; no fabricated classifications.
    recent=[r for r in records if published(r)][:20]
    actual={name:0 for name in CATEGORIES}
    known=0
    for r in recent:
        p=(r.get('source_context') or {}).get('story_plan') or {}
        c=p.get('editorial_category') or ('true_story' if p else None)
        if c in actual:
            actual[c]+=1;known+=1
    chosen=sorted(candidates,key=lambda p:(-(CATEGORIES[category(p)]*max(1,known)/100-actual[category(p)]),p['episode_id']))[0] if candidates else None
    state={'schema':'tayvoriq-autonomous-editorial-state-v1','checked_at':now.isoformat(),'status':status,
           'day':now.date().isoformat(),'slot':slot,'started_content_count':count,'daily_target':limit,
           'existing_trend_slots':['morning','evening'],'publication_requires_human':True,
           'quality_reference_review_id':REFERENCE,'tasks':tasks,'known_mix_counts':actual,
           'known_mix_sample':known,'selected_episode':chosen.get('episode_id') if chosen else None,
           'dispatch_performed':False}
    payload=None
    if status=='READY_FOR_REVIEW_ONLY_DISPATCH':
        day=now.date().isoformat()
        action=f'auto-story-{day.replace("-","")}-{slot}'
        if not (root/'requests'/f'story-{action}.json').exists():
            payload={'episode_id':chosen['episode_id'],'action_id':action,'requested_via':ACTOR,
                'scheduled_editorial':{'schema':'tayvoriq-autonomous-review-authority-v1','day':day,'slot':slot,
                    'episode_id':chosen['episode_id'],'plan_sha256':digest(chosen),'policy_sha256':digest(policy),
                    'reference_review_id':REFERENCE,'publication_authorized':False}}
        else:
            state['status']='SLOT_ALREADY_RESERVED'
    return state,payload
