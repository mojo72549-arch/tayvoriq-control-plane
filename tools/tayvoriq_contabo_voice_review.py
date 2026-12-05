"""Revoice a rejected, sealed trend review with unchanged editorial and image streams."""
from __future__ import annotations

import argparse
import base64
from copy import deepcopy
from functools import partial
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import zipfile

from tayvoriq_contabo_handoff import POINTER, STUDIO, identity, prepare, read, verify, write
from tayvoriq_rejected_review_followup import DECISIONS
from tayvoriq_review_bundle_seal import FILES, file_digest, verify_seal
from tayvoriq_review_delivery_guard import MEDIA, verify_media

CLAIM = 'contabo_voice_review_revision'
REFERENCE_REQUEST = 'story-garbo-approved-narrator-b-20261202'
REFERENCE_SCENE = 'pujol'
PLATFORMS = ('youtube_shorts', 'tiktok')
CONTROL = 'out/control-plane'


def admit(request, pointer, rejected, controller):
    from tayvoriq_rejected_review_repair import guard

    identity(request, pointer)
    if pointer['state'] == 'ACTIVE' and request.get(CLAIM, {}).get('controller_run_id') == controller:
        assert request[CLAIM]['rejected_run_id'] == rejected, 'VOICE_REVIEW_RETRY_OWNER_CHANGED'
        return
    plan = guard(rejected, controller, request['request_id'])
    assert plan['repair_backend'] == 'contabo_voice', 'VOICE_REVIEW_ROUTE_NOT_AUTHORIZED'
    assert pointer['state'] == 'COMPLETED', 'VOICE_REVIEW_ORIGINAL_NOT_DELIVERED'
    decision = read(Path(DECISIONS) / f'{rejected}.json')
    proof = dict(schema='tayvoriq-contabo-voice-review-v1', controller_run_id=controller,
                 rejected_run_id=rejected, worker_run_id=plan['repair_parent_worker'],
                 result_release=f'contabo-result-{rejected}', decision_id=decision['decision_id'],
                 request_id=request['request_id'], source_context_sha256=request['source_context_sha256'],
                 scope='voice_only', reference_request_id=REFERENCE_REQUEST,
                 original_delivery=request.pop('production_completion'), quality_gates_weakened=False)
    prepare(request, pointer, controller)
    request[CLAIM] = proof
    pointer.update(state='ACTIVE', reason='contabo-voice-review-correction')
    pointer.pop('completed_at', None)


def validate_scope(request, pointer, controller, worker):
    verify(request, pointer, controller, worker)
    claim = request[CLAIM]
    original = claim['original_delivery']
    rejected = claim['rejected_run_id']
    decision = read(Path(DECISIONS) / f'{rejected}.json')
    assert claim['schema'] == 'tayvoriq-contabo-voice-review-v1'
    assert claim['scope'] == 'voice_only' and claim['reference_request_id'] == REFERENCE_REQUEST
    assert claim['controller_run_id'] == controller and claim['quality_gates_weakened'] is False
    assert claim['request_id'] == decision['request_id'] == request['request_id']
    assert claim['source_context_sha256'] == decision['source_context_sha256'] == request['source_context_sha256']
    assert claim['decision_id'] == decision['decision_id'] and str(rejected) == str(decision['review_id'])
    assert original['golden_path_run_id'] == rejected and original['telegram_message_id'] == decision['telegram_message_id']
    assert decision['state'] == 'REJECTED' and decision['rejection_reason_code'] == 'voice'
    assert decision['followup_action'] in ('auto', 'repair'), 'VOICE_REVIEW_DECISION_CHANGED'
    return claim


def command(*args, capture=False):
    return subprocess.run([str(x) for x in args], check=True, text=True, capture_output=capture, timeout=180).stdout


def configure_worker_runtime():
    venv = Path('/var/cache/tayvoriq/venv')
    config = dict(line.split(' = ', 1) for line in (venv / 'pyvenv.cfg').read_text().splitlines() if ' = ' in line)
    libraries = Path(config['home']).parent / 'lib'
    assert (libraries / 'libpython3.11.so.1.0').is_file(), 'CONTABO_PYTHON_RUNTIME_LIBRARY_MISSING'
    inherited = os.environ.get('LD_LIBRARY_PATH')
    search_path = f'{libraries}:{inherited}' if inherited else str(libraries)
    with open(os.environ['GITHUB_ENV'], 'a', encoding='utf-8') as env:
        print(f'LD_LIBRARY_PATH={search_path}', file=env)


def picture_identity(path):
    probe = command('ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                    'stream=codec_name,width,height,avg_frame_rate,start_time,duration,nb_frames', '-of', 'json',
                    path, capture=True)
    packets = command('ffmpeg', '-nostdin', '-v', 'error', '-i', path, '-map', '0:v:0', '-c', 'copy',
                      '-f', 'streamhash', '-hash', 'sha256', '-', capture=True).strip()
    return dict(stream=json.loads(probe)['streams'][0], sha256=packets.split('=')[-1])


def audio_digest(path):
    return command('ffmpeg', '-nostdin', '-v', 'error', '-i', path, '-map', '0:a:0', '-c', 'copy',
                   '-f', 'streamhash', '-hash', 'sha256', '-', capture=True).strip()


def replace_mix(score, video, voice, target):
    duration = float(picture_identity(video)['stream']['duration'])
    mixed = target.with_name('revised-' + target.name)
    fade_at = max(0, duration - 0.6)
    filters = ('[1:a]aformat=sample_rates=48000:channel_layouts=stereo[voice];'
               f'[2:a]loudnorm=I=-31:TP=-8:LRA=7,aresample=48000,atrim=duration={duration},'
               f'afade=t=out:st={fade_at}:d=0.6[bed];'
               '[voice][bed]amix=inputs=2:duration=longest:normalize=0,'
               'loudnorm=I=-16.6:TP=-1.5:LRA=7,aresample=48000,apad[out]')
    command('ffmpeg', '-nostdin', '-y', '-v', 'error', '-i', video, '-i', voice, '-i', score,
            '-filter_complex', filters, '-map', '0:v:0', '-map', '[out]', '-c:v', 'copy',
            '-c:a', 'aac', '-b:a', '192k', '-shortest', '-movflags', '+faststart', mixed)
    mixed.replace(target)


def load_reference(recordings, scratch):
    reference = read(Path('requests') / f'{REFERENCE_REQUEST}.json')
    record = reference['source_context']['story_plan']['recorded_narration']
    assert reference['production_completion']['state'] == 'REVIEW_READY'
    package = recordings / record['package_id']
    manifest_path = package / 'manifest.json'
    assert file_digest(manifest_path) == record['manifest_sha256']
    manifest = read(manifest_path)
    source = package / f'{REFERENCE_SCENE}.flac'
    score = package / 'score.m4a'
    voice_hash = file_digest(source)
    score_hash = file_digest(score)
    assert voice_hash == manifest['scenes'][REFERENCE_SCENE]['source_sha256']
    assert score_hash == manifest['score_sha256']
    wave = scratch / 'approved-narrator-reference.wav'
    command('ffmpeg', '-nostdin', '-y', '-v', 'error', '-i', source, '-t', '12',
            '-ac', '1', '-ar', '24000', '-c:a', 'pcm_s16le', wave)
    return wave, score, dict(request_id=REFERENCE_REQUEST, run_id=reference['golden_path_run_id'],
                             scene_id=REFERENCE_SCENE, voice_sha256=voice_hash, score_sha256=score_hash)


def restore_original(claim, scratch):
    rejected = claim['rejected_run_id']
    endpoint = f"repos/{STUDIO}/contents/.automation/contabo-workers/{rejected}.json"
    response = json.loads(command('gh', 'api', endpoint, capture=True))
    receipt = json.loads(base64.b64decode(response['content']))
    assert receipt['status'] == 'SUCCEEDED' and receipt['controller_run_id'] == rejected
    assert receipt['worker_run_id'] == claim['worker_run_id'] and receipt['result_release'] == claim['result_release']
    assert receipt['request_id'] == claim['request_id'] and receipt['source_context_sha256'] == claim['source_context_sha256']
    archive = scratch / 'result.zip'
    command('gh', 'release', 'download', claim['result_release'], '--repo', STUDIO, '--pattern', 'result.zip', '--output', archive)
    original = scratch / 'original'
    with zipfile.ZipFile(archive) as sealed:
        for item in sealed.infolist():
            path = Path(item.filename)
            assert not path.is_absolute() and '..' not in path.parts
        sealed.extractall(original)
    assert verify_seal(original, claim['request_id'], rejected, claim['worker_run_id'], receipt['media_seal_sha256'])
    return original


def repair_platforms(speech, review, claim, reference, scratch):
    root = Path('/var/cache/tayvoriq/voice-review') / str(claim['controller_run_id'])
    root.mkdir(parents=True, exist_ok=True)
    for platform, filename in zip(PLATFORMS, MEDIA):
        os.environ['TAYVORIQ_CHATTERBOX_CIRCUIT_FILE'] = str(scratch / f'{platform}-chatterbox-circuit.json')
        job_path = review / 'job.json'
        job = read(job_path)
        identity = dict(decision_id=claim['decision_id'], source_context_sha256=claim['source_context_sha256'],
                        original_master_sha256=file_digest(review / filename), reference=reference)
        cache = root / platform
        if cache.exists():
            saved = read(cache / 'take.json')
            assert saved['identity'] == identity and saved['master_sha256'] == file_digest(cache / filename)
            job['variants'][platform] = saved['variant']
            write(job_path, job)
            shutil.copyfile(cache / filename, review / filename)
            print(f'Reusing the checked {platform} take for this exact review.', flush=True)
            continue
        os.environ['TAYVORIQ_VOICE_REPAIR_PLATFORMS'] = platform
        speech.repair(review.parent)
        variant = read(job_path)['variants'][platform]
        assert variant['audio']['postmux_transcript_validation']['passed'] is True
        with TemporaryDirectory(dir=root, prefix='take-') as name:
            staging = Path(name) / platform
            staging.mkdir()
            shutil.copyfile(review / filename, staging / filename)
            write(staging / 'take.json', dict(identity=identity, variant=variant,
                                               master_sha256=file_digest(staging / filename)))
            staging.rename(cache)
        print(f'Checked {platform} take retained for this review.', flush=True)


def produce(request, claim, controller, worker, output, recordings):
    import tayvoriq_voice_only_repair_v5 as speech
    import tayvoriq_preapproval_ai_audit_v5 as audit
    from tayvoriq_tts_router_v27 import contabo_pre_render_timeout_extension

    with TemporaryDirectory(prefix='tayvoriq-voice-review-') as name:
        scratch = Path(name)
        wave, score, reference = load_reference(recordings, scratch)
        original = restore_original(claim, scratch)
        old = original / 'site/tayvoriq/runs' / str(claim['rejected_run_id'])
        new = output / 'site/tayvoriq/runs' / str(controller)
        new.mkdir(parents=True)
        for filename in FILES:
            shutil.copyfile(old / filename, new / filename)

        print('Revoicing both verified masters with the approved GARBO reference.', flush=True)
        original_job = read(old / 'job.json')
        job = deepcopy(original_job)
        for platform, filename in zip(PLATFORMS, MEDIA):
            job['variants'][platform].update(audio={}, video_path=filename)
        job['github_run_id'] = str(worker)
        write(new / 'job.json', job)
        os.environ['TAYVORIQ_CHATTERBOX_REFERENCE_AUDIO'] = str(wave)
        os.environ['TAYVORIQ_FORCE_VOICE_REGENERATION'] = 'true'
        os.environ['TAYVORIQ_PRE_RENDER_VOICE_GATE'] = 'true'
        speech.v2.base._replace_audio = partial(replace_mix, score)
        with contabo_pre_render_timeout_extension():
            repair_platforms(speech, new, claim, reference, scratch)

        job = read(new / 'job.json')
        pictures = {}
        for platform, filename in zip(PLATFORMS, MEDIA):
            pictures[platform] = picture_identity(old / filename)
            assert picture_identity(new / filename) == pictures[platform], 'VOICE_REVIEW_IMAGE_OR_TIMING_CHANGED'
            assert audio_digest(old / filename) != audio_digest(new / filename), 'VOICE_REVIEW_OLD_AUDIO_REUSED'
            variant = job['variants'][platform]
            assert variant['text_package'] == original_job['variants'][platform]['text_package'], 'VOICE_REVIEW_SCRIPT_CHANGED'
            audio = variant['audio']
            selected = audio['selected_full_take_attempt']
            generated = next(row['router_result'] for row in audio['full_take_attempts'] if row['attempt'] == selected)
            assert generated['voice_settings']['reference_audio_used'] is True and audio['existing_human_narrator_take_reused'] is False
            for key in ('human_narrator_quality_profile', 'natural_pacing_contract_passed',
                        'premium_voice_contract_passed', 'artificial_compound_splitting'):
                audio[key] = generated[key]
            audio.update(review_reference=reference, golden_human_reference_commit=None)

        report = read(old / 'preapproval_ai_audit.json')
        visuals = report['visual_review']
        assert report['passed'] and visuals['passed'] and all(
            visuals['scene_export_sha256'][platform] == file_digest(old / filename)
            for platform, filename in zip(PLATFORMS, MEDIA)), 'VOICE_REVIEW_VISUAL_PROOF_INVALID'
        visuals['scene_export_sha256'] = {platform: file_digest(new / filename)
                                         for platform, filename in zip(PLATFORMS, MEDIA)}
        visuals['preserved_video_streams'] = pictures
        audit.v3.verified_tail_trim_visual_review = lambda *_: visuals
        write(new / 'job.json', job)
        fresh_audit = audit.v3.build_audit_v3(job, new)
        fresh_audit['quality_gates_weakened'] = False
        job['preapproval_ai_audit'] = fresh_audit
        job['voice_review_revision'] = dict(rejected_run_id=claim['rejected_run_id'], reference=reference,
                                            preserved_video_streams=pictures, decision_id=claim['decision_id'])
        write(new / 'job.json', job)
        write(new / 'preapproval_ai_audit.json', fresh_audit)
        implementation = Path(os.environ['GITHUB_WORKSPACE']) / 'implementation'
        gate = implementation / 'tools/tayvoriq_publication_quality_gate_v2.py'
        subprocess.run([sys.executable, str(gate), '--job-dir', str(new), '--targets', 'youtube_tiktok'],
                       cwd=implementation, check=True, timeout=360)
        verify_media(new, request, str(controller), seal_verified=True)
        for platform in PLATFORMS:
            stem = new / platform
            if stem.is_dir():
                shutil.rmtree(stem)
        page = new / 'index.html'
        page.write_text(page.read_text().replace(str(claim['rejected_run_id']), str(controller)), encoding='utf-8')
        shutil.copytree(original / CONTROL, output / CONTROL)
        manifest_path = output / CONTROL / 'production-manifest.json'
        manifest = read(manifest_path)
        manifest.update(run_id=controller, execution_run_id=worker, voice_review_revision=job['voice_review_revision'])
        write(manifest_path, manifest)
        (output / CONTROL / 'review-media-seal.json').unlink()
        result_path = output / CONTROL / 'contabo-result.json'
        write(result_path, {**read(result_path), 'run_id': controller})
        print('Both revised masters passed the review gates with preserved picture streams.', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('admit', 'verify', 'produce'))
    parser.add_argument('--request', type=Path, required=True)
    parser.add_argument('--controller', type=int, required=True)
    parser.add_argument('--worker', type=int)
    parser.add_argument('--rejected', type=int)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--recordings', type=Path)
    args = parser.parse_args()
    request, pointer = read(args.request), read(POINTER)
    if args.action == 'admit':
        admit(request, pointer, args.rejected, args.controller)
        write(args.request, request)
        write(POINTER, pointer)
    else:
        scope = validate_scope(request, pointer, args.controller, args.worker)
        if args.action == 'produce':
            produce(request, scope, args.controller, args.worker, args.output, args.recordings)
        else:
            configure_worker_runtime()
