"""Bounded editorial autonomy: guard real scheduled review production; never publish."""
from __future__ import annotations
from datetime import datetime, timedelta
from pathlib import Path
import json

POLICY=Path('config/tayvoriq-editorial-autonomy-v1.json')

def policy(root=None):
    root=Path(root) if root is not None else Path(__file__).resolve().parents[1]
    result=json.loads((root/POLICY).read_text(encoding='utf-8'))
    authority=result.get('authorization') or {}
    capacity=result.get('capacity') or {}
    if (result.get('schema')!='tayvoriq-editorial-autonomy-v1'
            or authority.get('scope')!='editorial_selection_and_review_production'
            or authority.get('topic_approval_required_for_scheduled_production') is not False
            or authority.get('final_video_approval_required') is not True
            or authority.get('additional_cost_eur')!=0
            or authority.get('automatic_paid_promotion') is not False
            or capacity.get('active_daily_slots')!=['morning','evening']
            or capacity.get('baseline_videos')!=2 or capacity.get('maximum_videos')!=4
            or capacity.get('maximum_parallel_productions')!=1
            or capacity.get('extra_slots_enabled') is not False):
        raise ValueError('EDITORIAL_AUTONOMY_POLICY_UNVERIFIED')
    return result

def require_scheduled_review(slot):
    settings=policy()
    if slot not in settings['capacity']['active_daily_slots']:
        raise ValueError('EDITORIAL_AUTONOMY_SLOT_NOT_AUTHORIZED')
    return settings

def editorial_brief():
    settings=policy()
    benchmark=settings['quality_reference']
    return """
TAYVORIQ EDITORIAL AUTONOMY — QUALITY REFERENCE FOR EVERY FORMAT:
- The operator-approved GARBO episode (review %s) defines the desired style, not reusable speech or a proof that a different renderer has passed.
- Write as an engaging German narrator: immediate concrete hook, natural sentences, verified development, unexpected but sourced insight, complete payoff. Do not speak labels, generic advice, or a checklist.
- The initial visual must show the exact spoken subject. Plan scene-specific, real moving footage; never substitute unrelated stock. Authentic historical footage and modern illustrative footage must not be confused.
- Voice: natural, grounded, slightly deep, clear and lively, without robotic cadence or background noise. Music supports the mood quietly without masking speech. The voice/audio and caption gates remain independent of script quality.
- Render only subtitles corresponding to spoken text; no persistent branding or episode-number banner. Use platform-specific title, description and specific tags in metadata, not on-screen clutter.
- For current news, keep all current geographic/freshness/source gates. Prefer history-to-present context or practical future technology when it is directly relevant to the VERIFIED current German event; never invent a future development or relabel evergreen material as news.
- For planned historical/evergreen videos, use the separate source-bound verified story route. Do not manufacture a news date to get through the trend route.
- The editor chooses the topic for ordinary scheduled review production. Only the operator's final video approval can authorize publication. No paid promotion or extra media spend is authorized.
- Quality, source, visual and production readiness outrank daily volume. Keep existing compact spoken-word contracts and use richer verified context for longer versions only through a separately verified duration route.
""" % benchmark['review_id']

def scale_recommendation(verified_days, *, outstanding_reviews=0, active_production=False, extra_route_verified=False):
    """Advisory only. Never creates a slot, approval, render or publish action."""
    capacity=policy()['capacity']
    if active_production or outstanding_reviews:
        return {'recommended':2,'reason':'REVIEW_OR_PRODUCTION_BACKLOG','extra_slots_authorized':False}
    valid=[]
    for day in verified_days:
        if not isinstance(day,dict) or not isinstance(day.get('date'),str):
            continue
        try: stamp=datetime.fromisoformat(day['date']).date()
        except ValueError: continue
        if day.get('review_delivered') is True and day.get('quality_gates_weakened') is False and day.get('verified_slots')==2:
            valid.append(stamp)
    dates=sorted(set(valid))
    streak=0
    for i,day in enumerate(reversed(dates)):
        if i and day!=dates[-1]-timedelta(days=i):
            break
        streak+=1
    enough=streak>=capacity['minimum_consecutive_verified_days'] and streak*2>=capacity['minimum_observed_slots']
    return {'recommended':3 if enough and extra_route_verified else 2,
            'reason':'EXTRA_SLOT_TRIAL_CANDIDATE' if enough and extra_route_verified else 'KEEP_VERIFIED_TWO_SLOT_BASELINE',
            'extra_slots_authorized':False}
