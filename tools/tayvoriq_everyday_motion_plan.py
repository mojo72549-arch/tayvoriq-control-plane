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
    for scene, cast in zip(scenes, casts):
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
                'reference_state': 'REQUIRED_NOT_GENERATED',
                'motion_required': True,
                'negative_prompt': 'identity change, different clothing, face morphing, extra fingers, '
                                   'duplicate objects, burned-in text, static slideshow, false lip sync'
            })
        cursor = scene['to']
    if cursor != plan['target_duration']:
        raise ValueError('TARGET_DURATION_NOT_COVERED')
    refs = [{'id': plan['episode_id'] + ':' + who,
             'character': character, 'state': 'REQUIRED_NOT_GENERATED'}
            for who, character in characters.items()]
    return {
        'episode_id': plan['episode_id'], 'title': plan['title'],
        'target_duration': cursor, 'fps': fps, 'script': script,
        'fiction_disclosure': plan['fiction_disclosure'],
        'locks': {'script_sha256': digest(script), 'scenes_sha256': digest(scenes),
                  'characters_sha256': digest(plan['characters'])},
        'character_references': refs, 'props': plan['props'], 'shots': shots,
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
        'state': 'AWAITING_COMPUTE_BUDGET_APPROVAL',
        'content_authorized': True, 'compute_authorized': False,
        'budget': {'currency': 'USD', 'proposed_total_cap': 6, 'approved_total': 0,
                   'provider': 'Thunder Compute', 'gpu': 'RTX A6000',
                   'max_concurrent_instances': 1,
                   'listed_gpu_hourly_rate_usd': 0.35,
                   'rate_note': 'GPU list price; CPU and storage extras must be included before start.',
                   'pricing_source': 'https://www.thundercompute.com/pricing',
                   'pricing_checked_on': '2026-12-09'},
        'execution_order': [e['episode_id'] for e in episodes],
        'reference_test_before_full_render': True,
        'continuity_policy': 'Generate one reference per character and reuse its identity across shots. '
                             'Independently regenerated faces do not satisfy this contract.',
        'remaining_technical_work': ['verify reference-conditioned renderer',
                                     'use full 75-second duration instead of legacy 35-second master limit',
                                     'connect verified output to existing review delivery'],
        'data_sent_to_compute': ['fictional scripts', 'scene descriptions', 'fictional character descriptions'],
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
