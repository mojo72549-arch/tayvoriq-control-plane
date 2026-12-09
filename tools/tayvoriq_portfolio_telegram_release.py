"""Deliver a verified portfolio master for Telegram approval and reconcile publication."""
from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import urlparse
from urllib.error import HTTPError

import requests

from tayvoriq_artifact_approval import validate_decision, validate_portfolio_binding, verify_evidence, verify_package
from tayvoriq_artifact_approval_notice import deliver_package, telegram
from tayvoriq_artifact_publication_claim import api, decode

DECISIONS = Path('.automation/tayvoriq-artifact-decisions')
PUBLICATIONS = Path('.automation/tayvoriq-publications')
VIDEO_ID = re.compile(r'[A-Za-z0-9_-]{11}')


def now():
    return datetime.now(timezone.utc).isoformat()


def read(path):
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}


def work_for(decision, publication):
    if decision.get('review_channel') != 'portfolio_telegram':
        return None
    if decision.get('state') == 'PENDING':
        if (decision.get('portfolio_delivery') or {}).get('state') in {'QUEUED', 'SENT'}:
            return 'review'
    if decision.get('state') == 'APPROVED':
        if not publication:
            return 'publish'
        if publication.get('decision_id') != decision.get('decision_id'):
            return None
        if publication.get('state') == 'YOUTUBE_UPLOADED':
            return 'verify'
        if (publication.get('state') == 'YOUTUBE_PUBLISHED'
                and (publication.get('telegram_handoff') or {}).get('state') != 'DELIVERED'):
            return 'handoff'
    return None


def plan(root, *, check_pending=False):
    jobs = []
    for path in sorted((root / DECISIONS).glob('*.json')):
        decision = read(path)
        phase = work_for(decision, read(root / PUBLICATIONS / path.name))
        preflight = check_pending and decision.get('review_channel') == 'portfolio_telegram' and (
            decision.get('state') == 'PENDING' and not decision.get('portfolio_delivery'))
        if phase or preflight:
            validate_portfolio_binding(decision, path.stem)
            jobs.append({'review_id': path.stem, 'asset_sha': decision['studio_asset_sha'],
                         'studio_sha': decision['studio_sha'], 'preflight': preflight,
                         'asset_path': 'portfolio/telegram-cuts/' + decision['portfolio_release_id']})
    return jobs


def write(path, data, previous):
    body = {'branch': 'main', 'message': f'Record TAYVORIQ portfolio state for {path.stem}',
            'content': base64.b64encode((json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode()).decode()}
    if previous:
        body['sha'] = previous['sha']
    for attempt in range(3):
        try:
            return api(path.as_posix(), body)
        except HTTPError as error:
            if error.code not in {429, 500, 502, 503, 504} or attempt == 2:
                raise
            time.sleep(2 ** attempt)


def read_remote(path):
    file = api(path.as_posix())
    return file, decode(file) if file else {}


def deliver_review(job, path, file, decision):
    review_id = path.stem
    validate_portfolio_binding(decision, review_id)
    verify_evidence(job, decision['files_sha256'], review_id)
    delivery = decision['portfolio_delivery']
    chat = str(os.environ['TELEGRAM_CHAT_ID'])
    message_id = delivery.get('message_id')
    if delivery['state'] == 'QUEUED':
        with (job / 'short_youtube.mp4').open('rb') as video:
            message = telegram('sendVideo', dict(chat_id=chat, supports_streaming='true',
                caption=f'🎬 TAYVORIQ · Videofreigabe\n\n{decision["title"]}\n\nFreigeben startet den öffentlichen YouTube-Upload.'),
                {'video': ('TAYVORIQ_'+decision['portfolio_release_id']+'.mp4', video, 'video/mp4')})
        media = message.get('video') or {}
        message_id = message.get('message_id')
        if (type(message_id) is not int or message_id <= 0 or str(message.get('chat', {}).get('id')) != chat
                or not media.get('file_id') or media.get('file_size', decision['size_bytes']) != decision['size_bytes']):
            raise RuntimeError('TELEGRAM_REVIEW_VIDEO_UNCONFIRMED')
        delivery = {**delivery, 'state': 'SENT', 'message_id': message_id, 'sent_at': now()}
        write(path, {**decision, 'telegram_message_id': message_id, 'portfolio_delivery': delivery}, file)

    if type(message_id) is not int or message_id <= 0:
        raise RuntimeError('TELEGRAM_REVIEW_MESSAGE_UNBOUND')
    keyboard = {'inline_keyboard': [[
        {'text': '✅ Freigeben', 'callback_data': 'tayvoriq:portfolio:approve:' + review_id},
        {'text': '❌ Ablehnen', 'callback_data': 'tayvoriq:portfolio:reject:' + review_id},
    ]]}
    try:
        edited = telegram('editMessageReplyMarkup', {'chat_id': chat, 'message_id': message_id,
                                                     'reply_markup': json.dumps(keyboard)})
    except requests.HTTPError as error:
        if error.response is None:
            raise
        detail = error.response.json().get('description', '').lower()
        if 'message to edit not found' in detail:
            latest, record = read_remote(path)
            if record.get('state') == 'PENDING' and record.get('portfolio_delivery', {}).get('id') == delivery['id']:
                queue = {key: delivery[key] for key in ('id', 'requested_at')}
                write(path, {**record, 'telegram_message_id': None,
                             'portfolio_delivery': {**queue, 'state': 'QUEUED'}}, latest)
            return
        if 'message is not modified' not in detail:
            raise
        edited = True
    if edited is not True and (edited.get('message_id') != message_id or edited.get('reply_markup') != keyboard):
        raise RuntimeError('TELEGRAM_REVIEW_BUTTONS_UNCONFIRMED')
    latest, record = read_remote(path)
    if record.get('state') != 'PENDING' or record.get('portfolio_delivery', {}).get('id') != delivery['id']:
        return
    write(path, {**record, 'portfolio_delivery': {**delivery, 'state': 'READY', 'buttons_confirmed': True,
                                                 'confirmed_at': now()}}, latest)


def youtube_result(job):
    result = read(job / 'publish_result.json').get('results', {}).get('youtube_shorts', {})
    video_id = result.get('video_id') or ''
    if (result.get('status') != 'uploaded' or result.get('privacy_status') != 'public'
            or not VIDEO_ID.fullmatch(video_id) or result.get('url') != 'https://www.youtube.com/watch?v=' + video_id):
        raise RuntimeError('YOUTUBE_UPLOAD_RECEIPT_MISSING')
    return result


def verify_youtube_upload_access():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    names = ('YOUTUBE_CLIENT_ID', 'YOUTUBE_CLIENT_SECRET', 'YOUTUBE_REFRESH_TOKEN')
    values = [os.environ.get(name, '').strip() for name in names]
    if not all(values):
        raise RuntimeError('YOUTUBE_CREDENTIALS_UNAVAILABLE')
    client_id, client_secret, refresh_token = values
    creds = Credentials(token=None, client_id=client_id, client_secret=client_secret,
                        refresh_token=refresh_token, token_uri='https://oauth2.googleapis.com/token',
                        scopes=['https://www.googleapis.com/auth/youtube.upload'])
    creds.refresh(Request())
    if not creds.token:
        raise RuntimeError('YOUTUBE_VERIFICATION_ACCESS_UNCONFIRMED')


def verify_youtube(video_id, *, request=requests.get, pause=time.sleep):
    """Confirm that YouTube serves an embed for the exact uploaded video."""
    if not VIDEO_ID.fullmatch(video_id):
        raise ValueError('YOUTUBE_PUBLIC_VERIFICATION_UNAVAILABLE')
    for delay in (0, 8, 15, 25, 40):
        if delay:
            pause(delay)
        try:
            response = request('https://www.youtube.com/oembed',
                               params={'url': 'https://www.youtube.com/watch?v=' + video_id, 'format': 'json'},
                               timeout=(5, 15))
            if not response.ok:
                continue
            data = response.json()
        except (requests.RequestException, ValueError):
            continue
        embed = re.search(r'src="([^"]+)"', str(data.get('html') or ''))
        target = urlparse(embed.group(1)) if embed else None
        if (data.get('provider_name') == 'YouTube' and data.get('type') == 'video'
                and target and target.scheme == 'https' and target.hostname in {'www.youtube.com', 'www.youtube-nocookie.com'}
                and target.path == '/embed/' + video_id):
            return {'provider': 'youtube_oembed', 'video_id': video_id, 'embed_verified': True,
                    'verified_at': now()}
    return None


def publish_or_finish(job, review_path, decision, pub_file, publication, phase):
    rid = review_path.stem
    validate_decision(decision, rid)
    verify_package(job, decision, rid)
    path = PUBLICATIONS / review_path.name

    if phase == 'publish':
        verify_youtube_upload_access()
        _, current = read_remote(review_path)
        if current != decision:
            raise RuntimeError('PORTFOLIO_APPROVAL_CHANGED')
        publication = dict(state='UPLOAD_STARTED', review_id=rid, review_channel='portfolio_telegram',
                           telegram_message_id=decision['telegram_message_id'], decision_id=decision['decision_id'],
                           publish_run_id=os.environ['GITHUB_RUN_ID'], started_at=now())
        # A claimed upload without a receipt is never attempted again automatically.
        write(path, publication, None)
        implementation = Path('implementation').resolve()
        result = subprocess.run([sys.executable, 'tools/tayvoriq_publish_approved_v2.py',
                                 '--job-dir', str(job.resolve()), '--approval', 'FREIGEBEN',
                                 '--targets', 'youtube', '--youtube-privacy', 'public'],
                                cwd=implementation, env={**os.environ, 'PYTHONPATH': '.:tools'}, check=False)
        pub_file, claimed = read_remote(path)
        if claimed != publication:
            raise RuntimeError('PORTFOLIO_PUBLICATION_CLAIM_CHANGED')
        try:
            uploaded = youtube_result(job)
        except RuntimeError:
            write(path, {**publication, 'state': 'UPLOAD_UNCONFIRMED'}, pub_file)
            raise RuntimeError(f'YOUTUBE_UPLOAD_UNCONFIRMED (exit {result.returncode})') from None
        publication = {**publication, 'state': 'YOUTUBE_UPLOADED', 'youtube': uploaded}
        write(path, publication, pub_file)
        pub_file, publication = read_remote(path)
        phase = 'verify'

    if phase == 'verify':
        if publication['youtube'].get('confirmed_privacy_status') != 'public':
            raise RuntimeError('YOUTUBE_PUBLIC_VISIBILITY_UNCONFIRMED')
        verification = verify_youtube(publication['youtube']['video_id'])
        if not verification:
            print('Upload receipt stored. YouTube verification will resume automatically.')
            return
        publication = {**publication, 'state': 'YOUTUBE_PUBLISHED',
                       'youtube_verification': {**verification, 'visibility': 'public'},
                       'published_at': verification['verified_at'], 'tiktok_status': 'MANUAL_UPLOAD_REQUIRED'}
        write(path, publication, pub_file)
    elif phase != 'handoff':
        return

    def save_handoff(handoff):
        latest, stored = read_remote(path)
        if (stored.get('state') != 'YOUTUBE_PUBLISHED' or stored.get('decision_id') != decision['decision_id']
                or stored.get('youtube_verification') != publication.get('youtube_verification')):
            raise RuntimeError('PUBLICATION_CHANGED_DURING_TIKTOK_HANDOFF')
        write(path, {**stored, 'telegram_handoff': handoff}, latest)

    deliver_package(job, decision, publication, save_handoff, keep_review=True)


def run(review_id, job):
    decision_path = DECISIONS / f'{review_id}.json'
    file, decision = read_remote(decision_path)
    pub_file, publication = read_remote(PUBLICATIONS / decision_path.name)
    validate_portfolio_binding(decision, review_id)
    phase = work_for(decision, publication)
    if phase == 'review':
        deliver_review(job, decision_path, file, decision)
    elif phase:
        publish_or_finish(job, decision_path, decision, pub_file, publication, phase)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('plan', 'run'))
    parser.add_argument('--check-pending', action='store_true')
    parser.add_argument('--review-id')
    parser.add_argument('--job', type=Path)
    args = parser.parse_args()
    if args.action == 'plan':
        print(json.dumps(plan(Path('.'), check_pending=args.check_pending), separators=(',', ':')))
    elif args.job and re.fullmatch(r'[1-9][0-9]{0,15}', args.review_id or ''):
        run(args.review_id, args.job)
    else:
        parser.error('run requires a valid review ID and job directory')


if __name__ == '__main__':
    main()
