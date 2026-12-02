"""Read-only automation readiness; explicit standing authority is review-only.

The desired 2–4/day is not a claim that four slots or a reusable narrator
exist. Never fabricate a request, approval, render or publication receipt.
"""
import json
from pathlib import Path
from datetime import datetime, timezone
from tayvoriq_story_series_progress import next_episode
from tayvoriq_story_profile import validate_plan, digest

POLICY='config/tayvoriq-autonomous-editorial-v1.json'
STATE='state/tayvoriq-autonomous-editorial.json'

def read(path):
    try:
        data=json.loads(path.read_text())
        return data if isinstance(data,dict) else {}
    except (OSError,ValueError):
        return {}

def load_policy(root=Path('.')):
    policy=read(root/POLICY)
    if (policy.get('schema')!='tayvoriq-autonomous-editorial-v1'
            or policy.get('authority',{}).get('final_video_publication_approval')!='human_per_artifact'
            or policy['authority'].get('automatic_paid_spend') is not False
            or policy.get('capacity',{}).get('currently_supported_scheduled_slots')!=['morning','evening']
            or policy['capacity'].get('maximum_active_productions')!=1
            or policy['capacity'].get('initial_daily_target')!=2
            or policy.get('quality',{}).get('additional_media_cost_eur')!=0):
        raise ValueError('AUTONOMOUS_EDITORIAL_POLICY_INVALID')
    return policy

def reference_verified(policy,archive):
    ref=policy['quality_reference']
    for r in archive.get('records',[]):
        yt=(r.get('platforms') or {}).get('youtube') or {}
        recording=((r.get('source_context') or {}).get('story_plan') or {}).get('recorded_narration') or {}
        if (str(r.get('review_id'))==ref['review_id'] and r.get('request_id')==ref['request_id']
                and r.get('source_context_sha256')==ref['source_context_sha256']
                and r.get('workflow_complete') is True and r.get('kind')!='rejected_version'
                and yt.get('status')=='PUBLISHED' and yt.get('video_id')==ref['youtube_video_id']
                and recording.get('package_id')==ref['recorded_package_id']
                and recording.get('manifest_sha256')==ref['recorded_manifest_sha256']):
            return True
    return False

def research_guidance(policy):
    return """
TAYVORIQ APPROVED STORYTELLING REFERENCE — applies to all content:
- Use the approved GARBO video as a quality target, not a source of facts or a reusable soundtrack containing old speech.
- Within the existing spoken-word and evidence contract, write a real story: one striking factual opening, precise context, an understandable turning point and a complete answer. No form-like reporting, generic fear, empty follow bait or artificial cliffhanger.
- Plan a concrete matching moving image for each major spoken beat; prefer licensed relevant footage and distinguish historical archive, illustration and current event. No false archive or random stock.
- For current German trends, search also for a recognizable historical-to-present link or practical future technology when there is a new source-backed German development. Do not waive current-event, source, scope, deduplication or quality gates. Pure evergreen and long-form require their own verified production route.
- The scheduler may select a source-qualified topic for production review; this never authorizes publication. Every completed video requires separate human approval. No new spend.
""".strip()

def assess(root=Path('.'),now=None):
    now=now or datetime.now(timezone.utc)
    policy=load_policy(root)
    archive=read(root/'state/tayvoriq-video-archive.json')
    profile=read(root/'config/tayvoriq-story-profile.json')
    pointer=read(root/'.github/state/tayvoriq-active-production-request.json')
    performance=read(root/'state/tayvoriq-public-performance.json')
    next_rows=[]
    if archive.get('schema')=='tayvoriq-video-archive-v1' and isinstance(archive.get('records'),list):
        for sid in profile.get('series',[]):
            season=read(root/'config/story-series'/f'{sid}.json')
            if season.get('series_id')!=sid or not isinstance(season.get('episodes'),list):
                continue
            episode=next_episode(season,archive)
            if not episode:
                continue
            plan=read(root/'config/story-episodes'/f"{episode['episode_id']}.json")
            try:
                validate_plan(plan)
                plan_valid=True
            except (ValueError,TypeError,KeyError):
                plan_valid=False
            next_rows.append({'series_id':sid,'episode_id':episode['episode_id'],
                'episode_number':episode['episode_number'],'title':episode.get('title'),
                'plan_contract_valid':plan_valid,'automatic_dispatch_verified':False,
                'next_action':'VERIFY_REUSABLE_NARRATOR_AND_AUTONOMOUS_STORY_ROUTE' if plan_valid else 'RESEARCH_AND_PREPARE_SOURCE_BOUND_PLAN'})
    ref_ok=reference_verified(policy,archive) if archive.get('schema')=='tayvoriq-video-archive-v1' else False
    return {'schema':'tayvoriq-autonomous-editorial-status-v1','policy_id':policy['policy_id'],
        'checked_at':now.isoformat(),'daily_target':2,'desired_daily_range':[2,4],
        'scheduled_slots':['morning','evening'],'final_human_approval_required':True,
        'quality_reference_verified':ref_ok,'reusable_narrator_verified':False,
        'story_profile_enabled':profile.get('enabled') is True,
        'automatic_news_route':'EXISTING_SCHEDULER_CONFIGURED',
        'automatic_evergreen_route':'NOT_VERIFIED',
        'active_production':pointer.get('state')=='ACTIVE',
        'next_story':next_rows,'public_performance_status':performance.get('status','NOT_AVAILABLE'),
        'expansion_status':'HELD_PENDING_VERIFIED_QUALITY_AND_CAPACITY',
        'learning_mix':policy['mix']['targets'],'automatic_publication':False,
        'additional_paid_spend_authorized':False}

if __name__=='__main__':
    root=Path('.')
    result=assess(root)
    target=root/STATE
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({k:result[k] for k in ('daily_target','quality_reference_verified','automatic_evergreen_route','expansion_status')}))
