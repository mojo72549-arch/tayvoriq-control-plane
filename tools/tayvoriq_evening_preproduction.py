"""Prepare a checked narration and licensed media for the requested evening short."""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import sys
from urllib.parse import urlparse

import requests

STATE_PATH = 'state/tayvoriq-evening-preproduction.json'


def write_status(plan, state, detail, **extra):
    row = {'schema': 'tayvoriq-evening-preproduction-v1', 'request_id': plan['request_id'],
           'title': plan['title'], 'target_date': plan['target_date'], 'slot': plan['slot'],
           'state': state, 'detail': detail, 'run_id': int(os.environ['GITHUB_RUN_ID']),
           'run_url': os.environ['GITHUB_SERVER_URL'] + '/' + os.environ['GITHUB_REPOSITORY']
                      + '/actions/runs/' + os.environ['GITHUB_RUN_ID'],
           'plan_sha256': hashlib.sha256(Path(sys.argv[1]).read_bytes()).hexdigest(),
           'updated_at': datetime.now(timezone.utc).isoformat(), **extra}
    url = 'https://api.github.com/repos/' + os.environ['GITHUB_REPOSITORY'] + '/contents/' + STATE_PATH
    headers = {'Authorization': 'Bearer ' + os.environ['GH_TOKEN'], 'Accept': 'application/vnd.github+json'}
    for attempt in range(3):
        old = requests.get(url, headers=headers, timeout=30)
        if old.status_code != 404:
            old.raise_for_status()
        body = {'branch': 'main', 'message': 'Record evening preparation ' + state,
                'content': base64.b64encode((json.dumps(row, ensure_ascii=False, indent=2) + '\n').encode()).decode()}
        if old.status_code == 200:
            body['sha'] = old.json()['sha']
        response = requests.put(url, headers=headers, json=body, timeout=30)
        if response.status_code not in (409, 422) or attempt == 2:
            response.raise_for_status()
            return row


def notify(text):
    response = requests.post('https://api.telegram.org/bot' + os.environ['TELEGRAM_BOT_TOKEN'] + '/sendMessage',
                             json={'chat_id': os.environ['TELEGRAM_CHAT_ID'], 'text': text}, timeout=30)
    payload = response.json()
    if not response.ok or payload.get('ok') is not True or not payload.get('result', {}).get('message_id'):
        raise RuntimeError('PREPRODUCTION_TELEGRAM_DELIVERY_UNCONFIRMED')


def prepare(plan, studio, output):
    spoken = ' '.join(scene['spoken'] for scene in plan['scenes'])
    target = plan['target_duration_seconds']
    if (plan.get('publication_authorized') is not False or plan.get('review_required') is not True
            or plan.get('production_budget_additional_eur') != 0 or plan.get('language') != 'de'
            or not 45 <= target <= 60 or not 1.65 * target <= len(re.findall(r'\b\w+\b', spoken)) <= 2.7 * target
            or len(plan['sources']) < 3 or len({s['publisher'] for s in plan['sources']}) < 2):
        raise ValueError('PREPRODUCTION_BRIEF_INVALID')
    source_ids = {source['id'] for source in plan['sources']}
    if any(not scene.get('sourceIds') or not set(scene['sourceIds']) <= source_ids for scene in plan['scenes']):
        raise ValueError('PREPRODUCTION_SCENE_EVIDENCE_MISSING')
    output.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(sys.argv[1], output / 'brief.json')
    (output / 'script.txt').write_text(spoken + '\n', encoding='utf-8')
    sys.path.insert(0, str(studio / 'tools'))
    spec = importlib.util.spec_from_file_location('checked_narrator', studio / '.automation/stuttgart-pilot/narration.py')
    narrator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(narrator)
    manifest_path = narrator.REFERENCE / 'manifest.json'
    narrator.verify(manifest_path, narrator.MANIFEST_HASH)
    manifest = json.loads(manifest_path.read_text())
    voice, score = narrator.REFERENCE / 'pujol.flac', narrator.REFERENCE / 'score.m4a'
    narrator.verify(voice, manifest['scenes']['pujol']['source_sha256'])
    narrator.verify(score, manifest['score_sha256'])
    narrator.verify(narrator.MODEL / 'model.bin', narrator.MODEL_HASH)
    reference, audio = output / 'reference.wav', output / 'narration.wav'
    narrator.run('ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', voice, '-t', '12', '-ac', '1', '-ar', '24000', reference)
    if audio.exists():
        if hashlib.sha256(audio.read_bytes()).hexdigest() != '26359281d98648bc207c34cb6a0fb2e96515f7c34f2e31375bc85f33ceaf576a':
            raise ValueError('PREPRODUCTION_RETAINED_VOICE_CHANGED')
        write_status(plan, 'VOICE_REPAIR_RUNNING', 'Gesicherte Aufnahme wird mit den vorhandenen lokalen Sprachprüfern abgeglichen.')
    else:
        write_status(plan, 'VOICE_RUNNING', 'Quellen und Sprechertext geprüft. Aufnahme mit Erzählerstimme B läuft.')
        notify('TAYVORIQ · Vorproduktion für heute Abend gestartet\n' + plan['title']
               + '\nQuellen und Sprechertext sind geprüft. Die Sprecheraufnahme mit Stimme B läuft.')
        narrator.run(sys.executable, '-u', studio / 'tools/tayvoriq_chatterbox_worker.py',
                     '--text-file', output / 'script.txt', '--output', audio, '--report', output / 'voice.json',
                     '--language', 'de', '--model-version', 'v3', '--reference-audio', reference,
                     '--cfg-weight', '0.34', '--exaggeration', '0.40', '--pause-ms', '160', timeout=1120)
    seconds = narrator.duration(audio)
    if not 39.9 <= seconds <= 65.5:
        raise ValueError('PREPRODUCTION_VOICE_DURATION_OUTSIDE_EDIT_RANGE')
    if not 45 <= seconds <= 59:
        adjusted = output / 'timed-narration.wav'
        factor = seconds / (45.3 if seconds < 45 else 58.5)
        if not 0.88 <= factor <= 1.12:
            raise ValueError('PREPRODUCTION_VOICE_TEMPO_EXCESSIVE')
        narrator.run('ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', audio, '-af', f'atempo={factor:.6f}', adjusted)
        audio = adjusted
    if os.environ.get('TAYVORIQ_ZACKE_REPAIR_SENTENCE') == '1':
        sentence = plan['scenes'][2]['spoken']
        text = output / 'repair-sentence.txt'
        replacement = output / 'repair-sentence.wav'
        check = output / 'repair-sentence-recognition.json'
        narrator.verify(narrator.TURBO / 'model.bin', narrator.TURBO_HASH)
        for wording, weight in [(sentence, 0.4), (sentence.replace('Zahnstange', 'Zahn-Stange'), 0.32)]:
            text.write_text(wording + '\n', encoding='utf-8')
            narrator.run(sys.executable, '-u', studio / 'tools/tayvoriq_chatterbox_worker.py',
                         '--text-file', text, '--output', replacement, '--report', output / 'repair-voice.json',
                         '--language', 'de', '--model-version', 'v3', '--reference-audio', reference,
                         '--cfg-weight', weight, '--exaggeration', '0.40', '--pause-ms', '160', timeout=400)
            narrator.run(narrator.ASR, studio / 'tools/tayvoriq_story_media.py', 'recognize', replacement,
                         narrator.TURBO, check, timeout=180)
            try:
                narrator.check_speech(sentence, json.loads(check.read_text())['text'], ['Zahnrad', 'Zahnstange'])
                break
            except ValueError:
                continue
        else:
            raise ValueError('PREPRODUCTION_SENTENCE_REPAIR_NOT_VERIFIED')
        repaired = output / 'repaired-narration.wav'
        narrator.run('ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', audio, '-i', replacement,
                     '-filter_complex', '[0:a]atrim=end=13.6,asetpts=PTS-STARTPTS[a];[1:a]asetpts=PTS-STARTPTS[b];'
                     '[0:a]atrim=start=18.5,asetpts=PTS-STARTPTS[c];[a][b][c]concat=n=3:v=0:a=1[out]',
                     '-map', '[out]', '-c:a', 'pcm_s16le', repaired)
        audio = repaired
    observed = output / 'recognition.json'
    critical = [word for scene in plan['scenes'] for word in scene.get('critical', [])]
    failures = []
    for model, checksum in [(narrator.MODEL, narrator.MODEL_HASH), (narrator.TURBO, narrator.TURBO_HASH)]:
        if not (model / 'model.bin').is_file():
            continue
        narrator.verify(model / 'model.bin', checksum)
        try:
            narrator.run(narrator.ASR, studio / 'tools/tayvoriq_story_media.py', 'recognize', audio,
                         model, observed, timeout=240)
            recognition = json.loads(observed.read_text())
            (output / ('recognition-' + model.parent.parent.name + '.json')).write_text(json.dumps(recognition, ensure_ascii=False))
            proof = narrator.check_speech(spoken, recognition['text'], critical)
            break
        except ValueError as error:
            failures.append(str(error))
    else:
        raise ValueError('PREPRODUCTION_SPEECH_CHECKS_FAILED:' + ','.join(failures))
    narrator.run('ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', audio, '-c:a', 'flac', output / 'narration.flac')
    shutil.copyfile(score, output / 'score.m4a')
    (output / 'speech-proof.json').write_text(json.dumps({'script': spoken, 'proof': proof,
        'duration': narrator.duration(audio), 'reference': plan['narration_reference']}, ensure_ascii=False, indent=2) + '\n')
    write_status(plan, 'MEDIA_PREPARATION', 'Sprecheraufnahme geprüft und gesichert. Originalbilder werden gesichert.')
    media = output / 'media'
    media.mkdir(exist_ok=True)
    missing = []
    for asset in plan['assets']:
        if urlparse(asset['url']).hostname != 'upload.wikimedia.org' or not re.fullmatch(r'[a-z-]+', asset['id']):
            raise ValueError('PREPRODUCTION_ASSET_SOURCE_INVALID')
        try:
            response = requests.get(asset['url'], headers={'User-Agent': 'TAYVORIQ licensed production preparation/1.0'}, timeout=45)
            response.raise_for_status()
            if hashlib.sha1(response.content).hexdigest() != asset['sha1']:
                raise ValueError('PREPRODUCTION_ASSET_BYTES_CHANGED')
            (media / (asset['id'] + '.jpg')).write_bytes(response.content)
        except requests.RequestException:
            missing.append(asset['id'])
    state = 'MEDIA_PENDING' if missing else 'PREPRODUCTION_READY'
    detail = ('Die Sprecheraufnahme ist geprüft. Der Abruf einzelner Originalbilder ist noch offen.' if missing
              else 'Sprecheraufnahme und lizenzierte Originalbilder sind gesichert. Bildschnitt und Export folgen.')
    row = write_status(plan, state, detail, voice_duration=narrator.duration(audio), missing_assets=missing)
    (output / 'preproduction-receipt.json').write_text(json.dumps(row, ensure_ascii=False, indent=2) + '\n')
    notify('TAYVORIQ · Vorbereitung für heute Abend\n' + plan['title'] + '\n' + detail)


if __name__ == '__main__':
    plan = json.loads(Path(sys.argv[1]).read_text())
    try:
        prepare(plan, Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve())
    except Exception as error:
        write_status(plan, 'PREPRODUCTION_STOPPED', 'Die Vorbereitung braucht eine technische Korrektur.',
                     failure_type=type(error).__name__)
        raise
