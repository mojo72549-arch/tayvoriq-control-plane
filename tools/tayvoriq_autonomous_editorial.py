"""Review-only editorial scheduling: choose a certified story or retain the existing trend route.

This does not certify new voices/media, publish a video, or change capacity.
"""
from datetime import datetime
import json
from pathlib import Path
import re
from collections import Counter
from tayvoriq_scheduled_render import ZONE, window
from tayvoriq_story_profile import digest, validate_plan
from tayvoriq_story_series_progress import next_episode, published_episode

POLICY='config/tayvoriq-editorial-autonomy-v1.json'
ACTOR='editorial_scheduler'
SOURCE='story_scheduled_review'
FORMATS=('history_present','true_story','future_technology')

def read(path):
    try:
        value=json.loads(path.read_text())
        return value if isinstance(value,dict) else {}
    except (OSError,ValueError):
        return {}

def policy_ok(policy):
    return (policy.get('schema')=='tayvoriq-editorial-autonomy-v1'
        and policy.get('enabled') is True
        and policy.get('authorization')=='delegated_topic_selection_and_review_production_only'
        and policy.get('final_video_approval_required') is True
        and policy.get('additional_cost_budget_eur')==0
        and policy.get('active_slots')==['morning','evening']
        and policy.get('daily_target')==2 and policy.get('daily_ceiling')==4)

def quality_ready(plan, profile, policy):
    if (profile.get('enabled') is not True or profile.get('contract_tests_passed') is not True
        or plan.get('production_route') or plan.get('editorial_format') not in FORMATS):
        return False
    try:
        validate_plan(plan)
        quality=plan['automation_quality']
        return (quality['schema']=='tayvoriq-plan-quality-reference-v1'
            and quality['plan_sha256']==digest({k:v for k,v in plan.items() if k!='automation_quality'})
            and quality['implementation_sha']==profile['implementation_sha']
            and re.fullmatch(r'[a-f0-9]{40}',quality['implementation_sha']) is not None
            and type(quality['verification_run_id']) is int and quality['verification_run_id']>0
            and quality['reference_manifest_sha256']==policy['quality_reference']['narration_manifest_sha256']
            and quality['quality_gates_weakened'] is False
            and quality['additional_cost_eur']==0
            and all(quality.get(key) is True for key in ('narrator_delivery_verified','real_motion_visuals_verified',
                'spoken_captions_verified','soundtrack_mix_verified','source_quality_verified','render_smoke_verified')))
    except (KeyError,ValueError,TypeError):
        return False

def youtube_complete(record):
    yt=(record.get('platforms') or {}).get('youtube') or {}
    match=re.fullmatch(r'https://www\.youtube\.com/(?:shorts/|watch\?v=)([\w-]{11})',str(yt.get('url') or ''))
    return (record.get('kind')!='rejected_version' and yt.get('status')=='PUBLISHED'
        and match is not None and (not yt.get('video_id') or yt['video_id']==match.group(1)))

def previous_released(root, archive):
    pointer=read(root/'.github/state/tayvoriq-active-production-request.json')
    if not pointer:
        return False
    return (pointer.get('state')=='COMPLETED' and any(youtube_complete(r)
        and r.get('request_id')==pointer.get('request_id') and r.get('run_id')==pointer.get('golden_path_run_id')
        and r.get('source_context_sha256')==pointer.get('source_context_sha256')
        for r in archive.get('records',[])))

def published_format(record):
    plan=(record.get('source_context') or {}).get('story_plan') or {}
    if plan.get('editorial_format') in FORMATS:
        return plan['editorial_format']
    return 'true_story' if plan.get('series_id') else 'history_present' if plan else 'trend'

def plan_slot(root=Path('.'), now=None):
    now=now or datetime.now(ZONE)
    slot=window(now)
    day=now.astimezone(ZONE).strftime('%Y%m%d')
    policy=read(root/POLICY)
    profile=read(root/'config/tayvoriq-story-profile.json')
    archive=read(root/'state/tayvoriq-video-archive.json')
    result={'schema':'tayvoriq-editorial-slot-plan-v1','slot':slot,'berlin_date':day,
        'selection':'TREND_RESEARCH','reason':'NO_CERTIFIED_STORY','final_video_approval_required':True,
        'daily_target':2,'daily_ceiling':4,'scale_up_state':'CAPACITY_NOT_VERIFIED',
        'next_series':[],'certified_candidates':[]}
    if not slot or not policy_ok(policy):
        result['reason']='EDITORIAL_POLICY_OR_SLOT_UNAVAILABLE'
        return result
    if archive.get('schema')!='tayvoriq-video-archive-v1' or not isinstance(archive.get('records'),list):
        result['reason']='ARCHIVE_UNAVAILABLE'
        return result
    recent=[r for r in archive['records'] if youtube_complete(r)][:policy['learning_window']]
    counts=Counter(published_format(r) for r in recent)
    result['observed_format_counts']=dict(counts)
    result['format_sample_size']=len(recent)
    series={}
    for sid in profile.get('series',[]):
        if not isinstance(sid,str) or not re.fullmatch(r'[a-z0-9-]{3,60}',sid):
            continue
        season=read(root/'config/story-series'/f'{sid}.json')
        if season.get('series_id')!=sid or not isinstance(season.get('episodes'),list):
            continue
        try:
            nxt=next_episode(season,archive)
        except (ValueError,KeyError,TypeError):
            continue
        series[sid]=(season,nxt)
        if nxt:
            result['next_series'].append({'series_id':sid,'episode_id':nxt['episode_id'],
                'episode_number':nxt['episode_number'],'title':nxt.get('title'),'state':'PREPARATION_REQUIRED'})
    candidates=[]
    for eid in profile.get('episodes',[]):
        if not isinstance(eid,str) or not re.fullmatch(r'[a-z0-9-]{3,60}',eid):
            continue
        plan=read(root/'config/story-episodes'/f'{eid}.json')
        if plan.get('episode_id')!=eid or not quality_ready(plan,profile,policy):
            continue
        if plan.get('series_id'):
            season,nxt=series.get(plan['series_id'],({},None))
            if not nxt or nxt['episode_id']!=eid or nxt['episode_number']!=plan.get('episode_number') or season.get('season_id')!=plan.get('season_id'):
                continue
        if any(youtube_complete(r) and ((r.get('source_context') or {}).get('story_plan') or {}).get('episode_id')==eid for r in archive['records']):
            continue
        # A non-published request for this exact story remains owned by the
        # existing watchdog/review process, never re-created by the clock.
        if any(((read(p).get('source_context') or {}).get('story_plan') or {}).get('episode_id')==eid
            and read(p).get('status') not in {'CANCELLED','EXPIRED','REJECTED'}
            for p in (root/'requests').glob('story-*.json')):
            continue
        kind=plan['editorial_format']
        deficit=policy['mix_target'][kind]*(len(recent)+1)/100-counts[kind]
        candidates.append((deficit,eid,plan))
        for row in result['next_series']:
            if row['episode_id']==eid:
                row['state']='CERTIFIED'
    result['certified_candidates']=[{'episode_id':eid,'format':p['editorial_format']} for _,eid,p in sorted(candidates,key=lambda v:(-v[0],v[1]))]
    if not candidates:
        result['reason']='STORY_PREPARATION_REQUIRED' if result['next_series'] else 'NO_CERTIFIED_STORY'
        return result
    if not previous_released(root,archive):
        result['reason']='PREVIOUS_PUBLICATION_OR_REVIEW_NOT_RELEASED'
        return result
    from tayvoriq_scheduled_render import owners
    from tayvoriq_portfolio_slot import reserved
    sid=f'{day}-{slot}-agentv2'
    if reserved(root,now) or list(owners(root/'requests',sid)):
        result['reason']='SLOT_ALREADY_OWNED'
        return result
    # Compare deficit with the trend format; tie favors the existing trend route.
    deficit,eid,plan=sorted(candidates,key=lambda v:(-v[0],v[1]))[0]
    trend_deficit=policy['mix_target']['trend']*(len(recent)+1)/100-counts['trend']
    if deficit<=trend_deficit:
        result['reason']='TREND_MIX_PRIORITY'
        return result
    result.update(selection='CERTIFIED_STORY',reason='VERIFIED_PLAN_AND_MIX_PRIORITY',
        episode_id=eid,action_id=f'auto-story-{day}-{slot}',
        scheduled_story={'schema':'tayvoriq-scheduled-story-v1','policy_sha256':digest(policy),
            'selection_id':sid,'slot':slot,'episode_id':eid,'story_plan_sha256':digest(plan),
            'action_id':f'auto-story-{day}-{slot}'})
    return result

def authorize_payload(payload, root=Path('.'), now=None):
    decision=plan_slot(root,now)
    if (decision.get('selection')!='CERTIFIED_STORY' or payload.get('requested_via')!=ACTOR
        or payload.get('episode_id')!=decision.get('episode_id') or payload.get('action_id')!=decision.get('action_id')
        or payload.get('telegram_message_id') is not None):
        raise ValueError('SCHEDULED_STORY_NOT_AUTHORIZED')
    return decision['scheduled_story']

def authority(request):
    proof=request.get('scheduled_story') or {}
    plan=(request.get('source_context') or {}).get('story_plan') or {}
    sid=proof.get('selection_id','')
    action=proof.get('action_id','')
    match=re.fullmatch(r'(\d{8})-(morning|evening)-agentv2',sid)
    return bool(match and request.get('source')==SOURCE and request.get('approved_via')==ACTOR
        and proof.get('schema')=='tayvoriq-scheduled-story-v1'
        and action==f'auto-story-{match[1]}-{match[2]}'
        and proof.get('slot')==match[2] and request.get('slot')==match[2]
        and request.get('request_id')=='story-'+action
        and request.get('approval_key')=='story:'+ACTOR+':'+action
        and proof.get('episode_id')==plan.get('episode_id')==request.get('selection_id')
        and proof.get('story_plan_sha256')==request.get('story_plan_sha256')==digest(plan)
        and re.fullmatch(r'[a-f0-9]{64}',str(proof.get('policy_sha256') or ''))
        and request.get('telegram_message_id') is None
        and request.get('approval_required_before_youtube_publish') is True
        and request.get('tiktok_delivery')=='telegram_manual'
        and request.get('allow_publish') is not True)
