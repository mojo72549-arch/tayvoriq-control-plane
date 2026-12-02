"""Review-only editorial scheduler; no publication permission and no invented readiness.

Existing morning/evening trend orchestration remains authoritative. This is a
serialized admission extension for verified story plans and a durable preparation
decision for missing plans. No parallel rendering route.
"""
from datetime import datetime, timezone, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
import json
import re
from tayvoriq_story_profile import digest, validate_plan
from tayvoriq_story_series_progress import next_episode, require_next_story, published_episode
from tayvoriq_video_archive import build

ZONE=ZoneInfo('Europe/Berlin')
POLICY='config/tayvoriq-editorial-autopilot-v1.json'
STATE='state/tayvoriq-editorial-autopilot.json'
ACTOR='editorial_scheduler'
SOURCE='scheduled_story_review'

def read(path):
    try:
        data=json.loads(path.read_text())
        return data if isinstance(data,dict) else {}
    except (OSError,ValueError):
        return {}

def policy_ok(policy):
    a=policy.get('authority') or {}
    return (policy.get('schema')=='tayvoriq-editorial-autopilot-v1'
        and policy.get('policy_id')=='editorial-autonomy-20261202'
        and policy.get('enabled') is True and a.get('topic_selection')=='delegated'
        and a.get('review_only') is True and a.get('final_video_approval')=='human_required'
        and a.get('additional_cost_budget_eur')==0
        and (policy.get('capacity') or {}).get('hard_automatic_daily_ceiling')==4)

def scheduled_story_authority(request):
    proof=request.get('scheduled_story') or {}
    plan=(request.get('source_context') or {}).get('story_plan') or {}
    day=str(proof.get('berlin_date') or '')
    episode=str(plan.get('episode_id') or '')
    action=f'auto-{day.replace("-","")}-{episode}'
    try:
        date=datetime.strptime(day,'%Y-%m-%d').date()
        approved=datetime.fromisoformat(request['approved_at'].replace('Z','+00:00'))
        date_ok=approved.tzinfo is not None and approved.astimezone(ZONE).date()==date
    except (ValueError,TypeError,KeyError):
        return False
    return (request.get('source')==SOURCE and request.get('approved_via')==ACTOR
        and proof.get('policy_id')=='editorial-autonomy-20261202'
        and bool(re.fullmatch('[a-f0-9]{64}',str(proof.get('policy_sha256') or '')))
        and proof.get('review_only') is True and proof.get('plan_sha256')==digest(plan)
        and proof.get('episode_id')==episode and date_ok
        and request.get('request_id')=='story-'+action
        and request.get('approval_key')=='story:'+ACTOR+':'+action
        and request.get('telegram_message_id') is None
        and request.get('approval_required_before_youtube_publish') is True
        and request.get('tiktok_delivery')=='telegram_manual')

def bound_publication(archive,pointer):
    return any(r.get('request_id')==pointer.get('request_id')
        and str(r.get('run_id'))==str(pointer.get('golden_path_run_id'))
        and r.get('source_context_sha256')==pointer.get('source_context_sha256')
        and r.get('workflow_complete') is True
        and (r.get('platforms') or {}).get('youtube',{}).get('status')=='PUBLISHED'
        for r in archive.get('records',[]))

def local_day(value):
    try:
        t=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        return t.astimezone(ZONE).date().isoformat() if t.tzinfo else None
    except (ValueError,TypeError):
        return None

def count_requests(root,day):
    # Count distinct accepted production requests conservatively, including
    # failed ones. The scheduler cannot evade the ceiling by retrying topics.
    return len({r.get('request_id') for p in (root/'requests').glob('*.json')
        if (r:=read(p)).get('request_id') and local_day(r.get('approved_at'))==day})

def story_category(plan):
    return plan.get('editorial_category') if plan.get('editorial_category') in {
        'history_present','true_story','future_technology'} else 'true_story'

def route_ready(plan):
    """Existing verified archival route, with proof bound to this exact plan.
    The paused generic drawing route is deliberately not admitted."""
    try:
        validate_plan(plan)
        route=plan.get('production_route') or {}
        proof=route.get('verification_receipt') or {}
        return (plan.get('series_id')=='unglaublich-aber-passiert'
            and (plan.get('episode_id'),plan.get('episode_number'))==('mincemeat',3)
            and route.get('schema')=='tayvoriq-archival-pilot-route-v1'
            and route.get('state')=='ARCHIVAL_PIPELINE_VERIFIED'
            and route.get('contract_tests_passed') is True and route.get('ffmpeg_smoke_passed') is True
            and route.get('additional_cost_budget_eur')==0
            and bool(re.fullmatch('[a-f0-9]{40}',str(route.get('implementation_sha') or '')))
            and type(route.get('verification_run_id')) is int and route['verification_run_id']>0
            and proof.get('state')==route.get('state') and proof.get('tested_sha')==route['implementation_sha']
            and proof.get('run_id')==route['verification_run_id'] and proof.get('episode_id')==plan.get('episode_id')
            and proof.get('plan_sha256')==digest({k:v for k,v in plan.items() if k!='production_route'})
            and proof.get('quality_gates_weakened') is False
            and proof.get('all_scene_speech_verified') is True
            and proof.get('narrator_provider')=='approved_recording'
            and plan.get('narration_profile')=='de-recorded-narrator-v1'
            and all(s.get('visual')=='archive' for s in plan['scenes']))
    except (ValueError,KeyError,TypeError):
        return False

def already_used(plan,archive,root):
    for record in archive.get('records',[]):
        old=(record.get('source_context') or {}).get('story_plan') or {}
        if old.get('episode_id')==plan.get('episode_id') and (record.get('platforms') or {}).get('youtube',{}).get('status')=='PUBLISHED':
            return True
    for p in (root/'requests').glob('story-*.json'):
        old=read(p)
        if ((old.get('source_context') or {}).get('story_plan') or {}).get('episode_id')==plan.get('episode_id'):
            # Existing request owns retries, repair and review. Never create
            # a fresh scheduled request over an already bound episode.
            return True
    return False

def plan_day(root=Path('.'),now=None,archive=None):
    now=(now or datetime.now(ZONE)).astimezone(ZONE)
    day=now.date().isoformat()
    policy=read(root/POLICY)
    count=count_requests(root,day)
    result={'schema':'tayvoriq-editorial-autopilot-state-v1','berlin_date':day,
        'checked_at':now.isoformat(),'policy_id':policy.get('policy_id'),
        'daily_target':2,'daily_ceiling':4,'requests_today':count,
        'trend_route':'EXISTING_MORNING_EVENING_REVIEW_SCHEDULER',
        'human_action':'FINAL_VIDEO_APPROVAL_ONLY','publication_authorized':False,
        'quality_reference_run_id':46871715159,'preparation_queue':[]}
    def finish(state,reason,**extra):
        return {**result,'state':state,'reason':reason,**extra}
    if not policy_ok(policy):
        return finish('DISABLED','POLICY_NOT_VERIFIED')
    # A missing archive is not an empty archive.
    stored=read(root/'state/tayvoriq-video-archive.json')
    if stored.get('schema')!='tayvoriq-video-archive-v1' and archive is None:
        return finish('HELD','ARCHIVE_UNAVAILABLE')
    archive=archive if archive is not None else build(root)
    if archive.get('schema')!='tayvoriq-video-archive-v1':
        return finish('HELD','ARCHIVE_UNAVAILABLE')
    profile=read(root/'config/tayvoriq-story-profile.json')
    candidates=[]
    for sid in profile.get('series',[]):
        if not re.fullmatch('[a-z0-9-]{3,60}',str(sid)):
            continue
        season=read(root/'config/story-series'/f'{sid}.json')
        if not season.get('episodes'):
            continue
        nxt=next_episode(season,archive)
        if nxt:
            plan=read(root/'config/story-episodes'/f"{nxt['episode_id']}.json")
            ready=bool(plan and route_ready(plan) and not already_used(plan,archive,root))
            packet=read(root/'state/editorial-preparation'/f"{nxt['episode_id']}.json")
            draft=(packet.get('schema')=='tayvoriq-editorial-preparation-v1' and packet.get('episode_id')==nxt['episode_id']
                and packet.get('production_authorized') is False and packet.get('state')=='SOURCE_RESEARCH_DRAFT')
            result['preparation_queue'].append({'episode_id':nxt['episode_id'],'title':nxt.get('title'),
                'category':story_category(plan),'state':'VERIFIED_READY' if ready else 'PREPARATION_REQUIRED',
                'source_research_state':'DRAFT_AVAILABLE' if draft else 'OPEN',
                'reason':None if ready else 'NEED_EXACT_PLAN_SOURCES_VISUALS_NARRATION_AND_ROUTE_PROOF'})
            if ready:
                candidates.append(plan)
    series_ids={x['episode_id'] for x in result['preparation_queue']}
    for eid in profile.get('episodes',[]):
        if not re.fullmatch('[a-z0-9-]{3,60}',str(eid)) or eid in series_ids:
            continue
        plan=read(root/'config/story-episodes'/f'{eid}.json')
        if not plan or plan.get('series_id') or already_used(plan,archive,root):
            continue
        ready=route_ready(plan)
        result['preparation_queue'].append({'episode_id':eid,'title':plan.get('title'),
            'category':story_category(plan),'state':'VERIFIED_READY' if ready else 'PREPARATION_REQUIRED',
            'reason':None if ready else 'NEED_EXACT_PLAN_SOURCES_VISUALS_NARRATION_AND_ROUTE_PROOF'})
        if ready:
            candidates.append(plan)
    # Keep one review/production owner. No preemption of an unreviewed video.
    pointer=read(root/'.github/state/tayvoriq-active-production-request.json')
    if pointer.get('state')=='ACTIVE':
        return finish('HELD','PRODUCTION_OR_RECOVERY_ACTIVE')
    if pointer.get('request_id') and not bound_publication(archive,pointer):
        return finish('HELD','PREVIOUS_VIDEO_NOT_VERIFIED_PUBLISHED')
    if count>=3:
        # Four/day remains a ceiling, not automatically enabled from an
        # unmeasured one-worker pipeline. The ramp requires separate evidence.
        return finish('HELD','THREE_REQUEST_LIMIT_DURING_RAMP')
    if not 12<=now.hour<18:
        return finish('WAITING','OUTSIDE_EXTRA_STORY_WINDOW')
    if not candidates:
        return finish('PREPARATION_REQUIRED','NO_VERIFIED_UNPUBLISHED_STORY_ROUTE')
    # Reserve room for the evening trend slot (two morning/evening base
    # opportunities + one optional verified story). No weak quota filling.
    if count>=2:
        return finish('HELD','RESERVE_EXISTING_EVENING_SLOT')
    plan=sorted(candidates,key=lambda p:(0 if p.get('series_id') else 1,p.get('episode_id','')))[0]
    require_next_story(plan,root) if plan.get('series_id') else None
    proof={'policy_id':policy['policy_id'],'policy_sha256':digest(policy),'berlin_date':day,
        'episode_id':plan['episode_id'],'plan_sha256':digest(plan),'review_only':True}
    return finish('READY_FOR_REVIEW_PRODUCTION','VERIFIED_STORY_PLAN',candidate=plan['episode_id'],
        scheduled_story=proof,action_id=f"auto-{day.replace('-','')}-{plan['episode_id']}")

def run():
    from tayvoriq_story_dispatch import commit,start,api
    root=Path('.')
    result=plan_day(root)
    if result['state']=='READY_FOR_REVIEW_PRODUCTION':
        # Recheck the real GitHub Actions verification run, not just a
        # self-asserted green field in a plan.
        plan=read(root/'config/story-episodes'/f"{result['candidate']}.json")
        route=plan['production_route']
        try:
            proof=api(f"repos/mojo72549-arch/shorts-agent-studio/actions/runs/{route['verification_run_id']}",private=True)
            verified=(proof.get('status')=='completed' and proof.get('conclusion')=='success'
                and proof.get('head_sha')==route['implementation_sha'])
        except Exception:
            verified=False
        if not verified:
            result.update(state='PREPARATION_REQUIRED',reason='PRIVATE_VERIFICATION_RUN_NOT_CONFIRMED')
    path=root/STATE
    old=read(path)
    # Save real status changes without adding a commit on every poll.
    if {k:v for k,v in old.items() if k!='checked_at'}!={k:v for k,v in result.items() if k!='checked_at'}:
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
        commit([path],'Record editorial autopilot decision')
    if result['state']=='READY_FOR_REVIEW_PRODUCTION':
        start({'episode_id':result['candidate'],'action_id':result['action_id'],
            'requested_via':ACTOR,'scheduled_story':result['scheduled_story']},scheduled=True)
    print(json.dumps({k:result[k] for k in ('state','reason','requests_today')},ensure_ascii=False))
