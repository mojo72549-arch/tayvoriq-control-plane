"""Require topic-fit music evidence and a concrete audience hook for new story orders."""
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re


def require_new_story_fit(plan, approved_at, policy=None):
    if policy is None:
        policy = json.loads((Path(__file__).resolve().parents[1] / 'config/tayvoriq-story-editorial-policy.json').read_text())
    moment = lambda text: datetime.fromisoformat(text.replace('Z', '+00:00'))
    if moment(approved_at) < moment(policy['effective_at']):
        return
    def check(value, code):
        if not value:
            raise ValueError(code)
    music = plan.get('music_selection') or {}
    mood = plan.get('content_type')
    profile = music.get('profile_id')
    checksum = music.get('track_sha256')
    check(profile in policy['music_profiles'].get(mood, []), 'STORY_MUSIC_TOPIC_FIT_REQUIRED')
    check(re.fullmatch(r'[a-f0-9]{64}', str(checksum or '')), 'STORY_MUSIC_TRACK_HASH_REQUIRED')
    assets = plan.get('production_assets', {}).get('files_sha256', {})
    check(checksum == assets.get('score.m4a'), 'STORY_MUSIC_ASSET_BINDING_CHANGED')
    check(profile not in policy['contextual_track_blocks'].get(checksum, []), 'STORY_MUSIC_USER_FEEDBACK_BLOCK')
    check(music.get('auditioned') is True and music.get('reviewer') and len(music.get('fit_reason', '')) >= 20,
          'STORY_MUSIC_AUDITION_REQUIRED')
    script = ' '.join(s['spoken'] for s in plan['scenes'])
    check(music.get('script_sha256') == hashlib.sha256(script.encode()).hexdigest(), 'STORY_MUSIC_SCRIPT_BINDING_CHANGED')
    growth = plan.get('growth_brief') or {}
    hooks = growth.get('hook_candidates', [])
    chosen = growth.get('chosen_hook')
    check(isinstance(hooks,list) and all(isinstance(h,str) and h for h in hooks)
          and len(set(hooks)) >= 3 and chosen in hooks and script.startswith(chosen), 'STORY_HOOK_COMPARISON_REQUIRED')
    check(growth.get('audience_question') and len(growth.get('first_frame', '')) >= 20,
          'STORY_FIRST_FRAME_PLAN_REQUIRED')
    payoff = growth.get('first_payoff_seconds')
    check(type(payoff) in (int, float) and 0 < payoff <= policy['first_payoff_target_seconds']
          and isinstance(growth.get('first_payoff'),str) and growth['first_payoff']
          and growth['first_payoff'] in plan['scenes'][0]['spoken'], 'STORY_EARLY_PAYOFF_PLAN_REQUIRED')
