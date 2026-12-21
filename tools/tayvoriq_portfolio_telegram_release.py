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
from uuid import uuid4
import tayvoriq_daily_shorts as daily
import tayvoriq_tiktok_accounts as tiktok
from urllib.parse import urlparse
from urllib.error import HTTPError

import requests

from tayvoriq_artifact_approval import validate_portfolio_binding, verify_evidence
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
            return None if decision.get('decided_via') == daily.VIA else 'publish'
        if publication.get('decision_id') != decision.get('decision_id'):
            return None
        if publication.get('state') == 'YOUTUBE_UPLOADED':
            return 'verify'
        if (publication.get('state') == 'YOUTUBE_PUBLISHED'
                and (publication.get('telegram_handoff') or {}).get('state') != 'DELIVERED'):
            return 'handoff'
    return None


def plan(root, *, check_pending=False, schedule=False, preview=None):
    jobs = []
    selected = {}
    if schedule or preview:
        selected = daily.select(lambda path: read(root / path), daily.snapshot(root, read), preview or daily.local_now())
    # A push can exercise the next scheduled restore and credentials, never the timer.
    if check_pending and not schedule and not preview:
        current = daily.local_now()
        for slot in daily.HOURS:
            hour = daily.slot_hour(current.date().isoformat(), slot)
            if hour is None:
                continue
            when = current.replace(hour=hour, minute=0)
            for rid, (mode, _) in daily.select(lambda p: read(root / p), daily.snapshot(root, read), when).items():
                if mode == 'publish':
                    selected[rid] = ('preflight', None)
    for path in sorted((root / DECISIONS).glob('*.json')):
        decision = read(path)
        phase = work_for(decision, read(root / PUBLICATIONS / path.name))
        preflight = check_pending and decision.get('review_channel') == 'portfolio_telegram' and (
            decision.get('state') == 'PENDING' and not decision.get('portfolio_delivery'))
        if selected.get(path.stem, (None,))[0] == 'preflight':
            preflight = True
        if preview:
            phase = None
            preflight = path.stem in selected
        if phase or preflight or path.stem in selected:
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
        slot = daily.bound_slot(decision, read(daily.BACKLOG), read(daily.STOCK))
        note = 'Freigeben startet den öffentlichen YouTube-Upload.'
        if slot and daily.enabled(read(daily.POLICY)):
            note = (f'YouTube ist für {decision["target_date"]} um {daily.HOURS[slot]:02d}:00 Uhr geplant. '
                    'Ablehnen stoppt die Automatik. Freigeben startet den Upload sofort.')
        if daily.new_daily(decision):
            plan = decision['platform_plan']
            daily.validate_plan(decision, slot, daily.local_now())
            mode = 'TikTok Studio' if daily.studio_enabled(read(daily.POLICY)) else 'TikTok-Paket'
            note = (f"YouTube ab {plan['youtube']['publish_at'][11:16]} Uhr · {mode} ab {plan['tiktok']['publish_at'][11:16]} Uhr "
                    f"am {decision['target_date']}. Ablehnen stoppt beide Fassungen.")
            if not delivery.get('tiktok_message_id'):
                child = decision['tiktok_cut']
                verify_evidence(job / 'tiktok', child['files_sha256'], str(child['review_id']))
                with (job / 'tiktok/short_tiktok.mp4').open('rb') as clip:
                    response = telegram('sendVideo', dict(chat_id=chat, supports_streaming='true',
                        caption='TikTok · Vorschau\n'+plan['tiktok']['title']+'\n'+note),
                        {'video': ('TAYVORIQ_TikTok.mp4', clip, 'video/mp4')})
                msg = response.get('message_id')
                if (type(msg) is not int or msg <= 0 or str(response.get('chat',{}).get('id')) != chat
                        or not response.get('video',{}).get('file_id')
                        or response['video'].get('file_size',child['size_bytes']) != child['size_bytes']):
                    raise RuntimeError('TIKTOK_PREVIEW_UNCONFIRMED')
                delivery = {**delivery, 'tiktok_message_id': msg}
                decision = {**decision, 'portfolio_delivery': delivery}
                write(path, decision, file)
                file, stored = read_remote(path)
                if stored != decision:
                    return
        with (job / 'short_youtube.mp4').open('rb') as video:
            message = telegram('sendVideo', dict(chat_id=chat, supports_streaming='true',
                caption=f'🎬 TAYVORIQ · Videofreigabe\n\n{decision["title"]}\n\n{note}'),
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
    daily.validate_portfolio_authority(decision, rid)
    verify_evidence(job, decision['files_sha256'], rid)
    path = PUBLICATIONS / review_path.name

    if phase == 'publish':
        if daily.new_daily(decision):
            daily.validate_plan(decision, decision['platform_plan']['slot'], daily.local_now())
            if not daily.ready(decision):
                raise ValueError('DUAL_PREVIEW_REQUIRED')
        verify_youtube_upload_access()
        _, current = read_remote(review_path)
        if current != decision:
            raise RuntimeError('PORTFOLIO_APPROVAL_CHANGED')
        publication = dict(state='UPLOAD_STARTED', review_id=rid, review_channel='portfolio_telegram',
                           telegram_message_id=decision['telegram_message_id'], decision_id=decision['decision_id'],
                           publish_run_id=os.environ['GITHUB_RUN_ID'], started_at=now())
        if decision.get('decided_via') == daily.VIA:
            if not daily.scheduled_run() or live_action(decision, review_path) != ('publish', decision['daily_release']['slot']):
                raise RuntimeError('DAILY_RELEASE_NO_LONGER_DUE')
            publication['authorization'] = decision['daily_release']
            publication['decided_via'] = daily.VIA
        # A claimed upload without a receipt is never attempted again automatically.
        write(path, publication, None)
        implementation = Path('implementation').resolve()
        result = subprocess.run([sys.executable, 'tools/tayvoriq_publish_approved_v2.py',
                                 '--job-dir', str(job.resolve()), '--approval', 'FREIGEBEN',
                                 '--targets', 'youtube', '--youtube-privacy', 'public'],
                                cwd=implementation, env={k: v for k, v in dict(os.environ, PYTHONPATH='.:tools').items()
                                                         if not k.startswith('TIKTOK_')}, check=False)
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
        if (decision.get('decided_via') == daily.VIA and tiktok.configured()
                and tiktok.eligible(read_remote(daily.POLICY)[1], decision)):
            publication['tiktok_status'] = tiktok.READY
        elif (daily.new_daily(decision) and decision.get('decided_via') == daily.VIA
              and daily.scheduled_run() and daily.studio_enabled(read_remote(daily.POLICY)[1])
              and daily.due(decision['target_date'], decision['daily_release']['slot'], daily.local_now())):
            # One owner. Send the verified backup now so Studio can act at its own time.
            publication['tiktok_status'] = 'TIKTOK_STUDIO_READY'
        write(path, publication, pub_file)
    elif phase != 'handoff':
        return

    if daily.new_daily(decision):
        cut = decision['tiktok_cut']
        job = job / 'tiktok'
        verify_evidence(job, cut['files_sha256'], str(cut['review_id']))
        if publication.get('tiktok_status') in (tiktok.READY, tiktok.MANUAL):
            at = daily.local_now()
            plan = decision['platform_plan']
            if at < daily.stamp(plan['tiktok']['publish_at']):
                return
            if at >= daily.stamp(plan['tiktok']['expires_at']) or not daily.due(decision['target_date'],plan['slot'],at):
                write(path,{**publication,'tiktok_status':'TIKTOK_EXPIRED'},pub_file)
                publication = {**publication,'tiktok_status':'TIKTOK_EXPIRED'}
            elif not daily.scheduled_run() or read_remote(review_path)[1] != decision:
                return

    def save_transfer(previous, updated):
        meta, stored = read_remote(path)
        if stored != previous:
            raise RuntimeError('TIKTOK_RECEIPT_CHANGED')
        if updated.get('tiktok_status') == tiktok.STARTED and (
                read_remote(review_path)[1] != decision or not tiktok.eligible(read_remote(daily.POLICY)[1], decision)):
            raise RuntimeError('TIKTOK_AUTHORITY_CHANGED')
        write(path, updated, meta)

    if publication.get('tiktok_status') in (tiktok.READY, tiktok.STARTED, tiktok.PROCESSING):
        publication = tiktok.transfer(job, decision, publication, read_remote(daily.POLICY)[1], save_transfer)
        if publication.get('tiktok_status') == tiktok.PROCESSING:
            print('TikTok accepted the post. Only its status will be checked on the next tick.')
            return

    def save_handoff(handoff):
        latest, stored = read_remote(path)
        if (stored.get('state') != 'YOUTUBE_PUBLISHED' or stored.get('decision_id') != decision['decision_id']
                or stored.get('youtube_verification') != publication.get('youtube_verification')):
            raise RuntimeError('PUBLICATION_CHANGED_DURING_TIKTOK_HANDOFF')
        write(path, {**stored, 'telegram_handoff': handoff}, latest)

    if decision.get('decided_via') == daily.VIA:
        telegram('editMessageReplyMarkup', {'chat_id': os.environ['TELEGRAM_CHAT_ID'],
                'message_id': decision['telegram_message_id'], 'reply_markup': json.dumps({'inline_keyboard': []})})
    deliver_package(job, decision, publication, save_handoff, keep_review=True)


def live_action(decision, path):
    """Stop when the reviewed checkout is stale. Never publish from a plan alone."""
    if not daily.scheduled_run():
        return None
    local = daily.snapshot(Path('.'), read)
    if path.stem not in local:
        return None
    local[path.stem] = decision
    for p in (daily.POLICY, daily.BACKLOG, daily.STOCK):
        if read_remote(p)[1] != read(p):
            return None
    # Fresh receipt inventory, including manual claims since checkout.
    ledger = api(PUBLICATIONS.as_posix())
    if not isinstance(ledger, list) or len(ledger) >= 1000:
        return None
    claimed = {row['name'] for row in ledger}
    if any((rid + '.json') in claimed and not read(PUBLICATIONS / (rid + '.json')) for rid in local):
        return None
    if read_remote(path)[1] != decision or path.name in claimed:
        return None
    return daily.select(read, local, daily.local_now()).get(path.stem)


def scheduled_action(job, path, file, decision):
    if read(path) != decision:
        return
    action = live_action(decision, path)
    if not action:
        return
    mode, slot = action
    verify_evidence(job, decision['files_sha256'], path.stem)
    if mode == 'queue':
        queue = {**decision, 'portfolio_delivery': {'id': str(uuid4()), 'requested_at': now(), 'state': 'QUEUED'}}
        write(path, queue, file)
        latest, current = read_remote(path)
        if current == queue:
            deliver_review(job, path, latest, current)
        return
    verify_youtube_upload_access()
    lock = daily.slot_path(decision['target_date'], slot)
    claim = daily.reservation(decision, slot)
    existing, stored = read_remote(lock)
    if existing and stored != claim:
        return
    if not existing:
        write(lock, claim, None)
    if decision['state'] == 'PENDING':
        approved = daily.authorization(decision, slot, read(daily.POLICY), daily.local_now())
        daily.validate_portfolio_authority(approved, path.stem)
        # Compare-and-set against the exact Telegram preview. A rejection wins the race.
        write(path, approved, file)
        decision = approved
    if read_remote(lock)[1] != claim:
        raise RuntimeError('DAILY_SLOT_CHANGED')
    publish_or_finish(job, path, decision, None, {}, 'publish')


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
    elif not pub_file and daily.scheduled_run():
        scheduled_action(job, decision_path, file, decision)


def inventory():
    current = daily.local_now()
    if not daily.scheduled_run() or current.hour != 17 or not daily.enabled(read_remote(daily.POLICY)[1]):
        return
    tomorrow = current.date() + daily.timedelta(days=1)
    marker = daily.SLOTS / f'{tomorrow}-stock-warning.json'
    if read_remote(marker)[0]:
        return
    backlog, stock = read(daily.BACKLOG), read(daily.STOCK)
    available = {daily.bound_slot(d, backlog, stock) for d in daily.snapshot(Path('.'), read).values()
                 if d.get('state') in ('PENDING', 'APPROVED') and d.get('target_date') == str(tomorrow)
                 and daily.ready(d) and not read(PUBLICATIONS / (str(d['review_id']) + '.json'))}
    missing = [f'{hour:02d}:00' for key, hour in daily.HOURS.items()
               if key not in available and daily.slot_hour(str(tomorrow), key) is not None]
    if not missing:
        return
    chat = os.environ['TELEGRAM_CHAT_ID']
    message = telegram('sendMessage', {'chat_id': chat, 'text':
        f'TAYVORIQ · Videovorrat für {tomorrow:%d.%m.}\n'
        + 'Noch keine bestätigte Vorschau für ' + ' und '.join(missing) + ' Uhr. '
        + 'Ohne geprüfte Fassung bleibt der Termin frei.\nhttps://tayvoriq-control-center.vercel.app/'})
    if str(message.get('chat', {}).get('id')) != chat or not message.get('message_id'):
        raise RuntimeError('STOCK_NOTICE_UNCONFIRMED')
    write(marker, {'state': 'SENT', 'missing': missing, 'sent_at': now()}, None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('plan', 'run', 'inventory'))
    parser.add_argument('--check-pending', action='store_true')
    parser.add_argument('--preview', type=datetime.fromisoformat)
    parser.add_argument('--review-id')
    parser.add_argument('--job', type=Path)
    args = parser.parse_args()
    if args.action == 'plan':
        print(json.dumps(plan(Path('.'), check_pending=args.check_pending, schedule=daily.scheduled_run(), preview=args.preview), separators=(',', ':')))
    elif args.action == 'inventory':
        inventory()
    elif args.job and re.fullmatch(r'[1-9][0-9]{0,15}', args.review_id or ''):
        run(args.review_id, args.job)
    else:
        parser.error('run requires a valid review ID and job directory')


if __name__ == '__main__':
    main()
