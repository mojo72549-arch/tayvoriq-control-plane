"""Prepare immutable fiction shot requests. This module never starts compute."""
import argparse
import hashlib
import json
import math
from pathlib import Path

CAST = {
    'alltag-zweite-brotdose': [
        ['vater', 'sohn'], ['vater', 'sohn'], ['vater', 'sohn', 'freund'],
        ['sohn', 'freund'], ['vater', 'sohn'], ['vater', 'sohn'], ['vater', 'sohn']],
    'alltag-fehler-kassenzettel': [
        ['vater', 'tochter', 'kassiererin'], ['vater', 'tochter', 'kassiererin'],
        ['vater', 'tochter', 'kassiererin'], ['vater', 'tochter', 'kassiererin'],
        ['vater', 'tochter', 'kassiererin'], ['vater', 'tochter'], ['vater', 'tochter']]
}


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':')).encode()).hexdigest()


def compile_episode(plan):
    if plan.get('content_type') != 'fiction' or not plan.get('fiction_disclosure'):
        raise ValueError('EXPLICIT_FICTION_DISCLOSURE_REQUIRED')
    scenes = plan['scenes']
    script = ' '.join(s['spoken'] for s in scenes)
    if script != plan['script'] or plan['language'] != 'de':
        raise ValueError('LOCKED_GERMAN_SCRIPT_CHANGED')
    characters = {c['id']: c for c in plan['characters']}
    casts = CAST[plan['episode_id']]
    if len(casts) != len(scenes) or any(set(c) - characters.keys() for c in casts):
        raise ValueError('CAST_REFERENCE_MISSING')
    fps, cursor, shots = 24, 0, []
    # A shorter pilot cut has its own narration timings. Preserve the locked
    # full-length storyboard and validate both timelines independently.
    storyboard = scenes
    if plan.get('review_cut') and any('planned_from' in s for s in scenes):
        previous = None
        for scene in scenes:
            if (not all(k in scene for k in ('planned_from','planned_to','planned_visual'))
                    or not 0 <= scene['from'] < scene['to'] <= plan['review_cut']['duration']
                    or previous is not None and not 0 <= scene['from'] - previous <= .26):
                raise ValueError('SCENE_TIMING_INVALID')
            previous = scene['to']
        storyboard = [dict(s, **{'from':s['planned_from'],'to':s['planned_to'],'visual':s['planned_visual']})
                      for s in scenes]
    for scene, cast in zip(storyboard, casts):
        if scene['from'] != cursor or scene['to'] <= cursor:
            raise ValueError('SCENE_TIMING_INVALID')
        duration = scene['to'] - cursor
        frames = round(duration * fps)
        segments = math.ceil(duration / 5)
        for segment in range(segments):
            start = round(segment * frames / segments)
            end = round((segment + 1) * frames / segments)
            shots.append({
                'id': f"{scene['id']}-{segment + 1}", 'scene_id': scene['id'],
                'scene_part': segment + 1, 'scene_parts': segments,
                'from_frame': round(cursor * fps) + start,
                'to_frame': round(cursor * fps) + end,
                'duration_sec': (end - start) / fps,
                'visual_direction': scene['visual'], 'sound_direction': scene.get('sound', ''),
                'narration_scope': scene['spoken'],
                'reference_ids': [plan['episode_id'] + ':' + who for who in cast],
                'reference_state': 'MEDIA_CONTINUITY_NOT_VERIFIED',
                'motion_required': True,
                'negative_prompt': 'identity change, different clothing, face morphing, extra fingers, '
                                   'duplicate objects, burned-in text, static slideshow, false lip sync'
            })
        cursor = scene['to']
    if cursor != plan['target_duration']:
        raise ValueError('TARGET_DURATION_NOT_COVERED')
    refs = [{'id': plan['episode_id'] + ':' + who,
             'character': character, 'state': 'MEDIA_CONTINUITY_NOT_VERIFIED'}
            for who, character in characters.items()]
    return {
        'episode_id': plan['episode_id'], 'title': plan['title'],
        'target_duration': cursor, 'fps': fps, 'script': script,
        'fiction_disclosure': plan['fiction_disclosure'],
        'locks': {'script_sha256': digest(script), 'scenes_sha256': digest(scenes),
                  'characters_sha256': digest(plan['characters'])},
        'character_references': refs, 'props': plan['props'], 'shots': shots,
        'free_media_candidates': plan.get('free_media_candidates', []),
        'audio_direction': plan['audio_direction'], 'visual_contract': plan['visual_contract'],
        'pilot_checks': ['same character across two different shots',
                         'same clothing and props', 'natural action without morphing'],
        'gates_required': ['identity_continuity', 'scene_relevance', 'natural_motion',
                           'voice', 'subtitles', 'fiction_disclosure', 'technical_export'],
        'implementation_verified': False, 'production_started': False
    }


def batch(plans):
    if len(plans) != 2 or len({p['episode_id'] for p in plans}) != 2:
        raise ValueError('EXACTLY_TWO_DISTINCT_EPISODES_REQUIRED')
    episodes = [compile_episode(p) for p in plans]
    return {
        'schema': 'tayvoriq-everyday-motion-production-v1',
        'request_id': 'everyday-motion-20261209-two-episodes',
        'state': 'FREE_MEDIA_MATCH_REQUIRED',
        'content_authorized': True, 'compute_authorized': False,
        'budget': {'currency': 'EUR', 'proposed_total_cap': 0, 'approved_total': 0,
                   'additional_cost_cap': 0, 'paid_compute_allowed': False,
                   'paid_api_allowed': False, 'paid_credits_allowed': False,
                   'allowed_compute': ['existing_contabo'],
                   'allowed_media': ['pexels', 'existing_owned_media'],
                   'note': 'Use existing fixed-cost infrastructure only. No additional GPU or API spending.'},
        'execution_order': [e['episode_id'] for e in episodes],
        'media_match_before_full_render': True,
        'continuity_policy': 'Use footage with consistent identifiable characters across shots. '
                             'Mismatched actors and slideshows do not satisfy this contract.',
        'remaining_technical_work': ['verify suitable free clips and their visual continuity',
                                     'verify full 75-second master on existing infrastructure',
                                     'connect verified output to existing review delivery'],
        'data_sent_to_new_compute_provider': [],
        'episodes': episodes, 'quality_gates_weakened': False,
        'youtube_publish': 'FINAL_VIDEO_APPROVAL_REQUIRED', 'tiktok_publish': 'MANUAL'
    }


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('episodes', nargs=2, type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = batch([json.loads(p.read_text()) for p in args.episodes])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({'state': result['state'], 'episodes': [
        {'id': p['episode_id'], 'shots': len(p['shots']), 'seconds': p['target_duration']}
        for p in result['episodes']]}))
