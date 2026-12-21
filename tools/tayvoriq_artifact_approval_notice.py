"""After confirmed YouTube publication, remove review and deliver the TikTok package."""
import base64
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import sys

import requests
from tayvoriq_artifact_approval import validate_decision


def telegram(method, data, files=None):
    response = requests.post('https://api.telegram.org/bot' + os.environ['TELEGRAM_BOT_TOKEN'] + '/' + method,
        data=data, files=files, timeout=(10, 180))
    payload = response.json()
    if (method == 'deleteMessage' and response.status_code == 400
            and payload.get('description', '').lower() == 'bad request: message to delete not found'):
        return True
    if (method == 'editMessageReplyMarkup' and response.status_code == 400
            and (payload.get('description', '').lower().startswith('bad request: message is not modified')
                or payload.get('description', '').lower() == 'bad request: message to edit not found')):
        return True
    response.raise_for_status()
    if payload.get('ok') is not True:
        raise ValueError('TELEGRAM_HANDOFF_UNCONFIRMED:' + method)
    return payload['result']


def retire_review_message(chat, message_id):
    """Telegram cannot delete reviews older than 48 hours; retire their buttons."""
    data = {'chat_id':chat, 'message_id':message_id}
    try:
        telegram('deleteMessage', data)
        return 'deleted_review_messages'
    except requests.HTTPError as error:
        response = error.response
        if (response is None or response.status_code != 400
                or response.json().get('description', '').lower() not in {
                    "bad request: message can't be deleted",
                    "bad request: message can't be deleted for everyone"}):
            raise
    telegram('editMessageReplyMarkup', {**data, 'reply_markup':json.dumps({'inline_keyboard':[]})})
    return 'cleared_review_messages'


def deliver_package(job, decision, publication, save, replace_messages=(), *, keep_review=False):
    rid = str(decision.get('review_id', ''))
    if decision.get('review_channel') == 'portfolio_telegram':
        from tayvoriq_daily_shorts import validate_portfolio_authority
        validate_portfolio_authority(decision, rid)
    else:
        validate_decision(decision, rid)
    youtube = publication.get('youtube') or {}
    if (publication.get('state') != 'YOUTUBE_PUBLISHED' or str(publication.get('review_id')) != rid
            or publication.get('decision_id') != decision['decision_id']
            or publication.get('telegram_message_id') != decision['telegram_message_id']
            or youtube.get('status') != 'uploaded' or youtube.get('privacy_status') != 'public'
            or not youtube.get('video_id')
            or youtube.get('url') != 'https://www.youtube.com/watch?v=' + youtube['video_id']):
        raise ValueError('CONFIRMED_YOUTUBE_PUBLICATION_REQUIRED')
    job = Path(job)
    files = decision['files_sha256']
    if decision.get('tiktok_cut'):
        from tayvoriq_platform_plan import validate_plan, new_daily
        if not new_daily(decision):
            raise ValueError('UNBOUND_TIKTOK_CUT')
        validate_plan(decision, decision['platform_plan']['slot'])
        files = decision['tiktok_cut']['files_sha256']
    for name in ['short_tiktok.mp4', 'tiktok_caption.txt']:
        if hashlib.sha256((job / name).read_bytes()).hexdigest() != files[name]:
            raise ValueError('APPROVED_REVIEW_FILE_CHANGED:' + name)
    caption = (job / 'tiktok_caption.txt').read_text(encoding='utf-8').strip()
    if not caption or len(caption.encode('utf-16-le')) // 2 > 4096:
        raise ValueError('TIKTOK_DESCRIPTION_INVALID')
    chat = str(os.environ['TELEGRAM_CHAT_ID'])
    handoff = deepcopy(publication.get('telegram_handoff') or {})
    handoff.setdefault('deleted_review_messages', [])
    handoff.setdefault('cleared_review_messages', [])

    def remember(key, value):
        handoff[key] = value
        save(deepcopy(handoff))

    def sent(method, data, files=None):
        message = telegram(method, {'chat_id':chat, **data}, files)
        if (type(message.get('message_id')) is not int or message['message_id'] <= 0
                or str((message.get('chat') or {}).get('id')) != chat):
            raise ValueError('TELEGRAM_HANDOFF_MESSAGE_UNCONFIRMED')
        return message

    messages = [decision['telegram_message_id'], *(row['message_id'] for row in
        decision.get('telegram_review_copies', []) if str(row.get('chat_id')) == chat)]
    for message_id in dict.fromkeys([] if keep_review else messages):
        if message_id not in handoff['deleted_review_messages'] + handoff['cleared_review_messages']:
            outcome = retire_review_message(chat, message_id)
            remember(outcome, handoff[outcome] + [message_id])
    if not handoff.get('youtube_message_id'):
        message = sent('sendMessage', {'text':'✅ YouTube veröffentlicht\n\n' + youtube['url']})
        remember('youtube_message_id', message['message_id'])
    status = publication.get('tiktok_status')
    if status == 'TIKTOK_EXPIRED':
        if not handoff.get('tiktok_status_message_id'):
            result = sent('sendMessage', {'text': 'TikTok-Zeitfenster abgelaufen. Kein Upload gestartet.'})
            remember('tiktok_status_message_id', result['message_id'])
        remember('state','DELIVERED')
        return handoff
    if status in ('TIKTOK_PUBLISHED', 'TIKTOK_UNCONFIRMED'):
        if not handoff.get('tiktok_status_message_id'):
            if status == 'TIKTOK_PUBLISHED':
                text = '✅ TikTok hat die Veröffentlichung bestätigt. Beitrag ' + str(publication['tiktok_post_ids'][0])
            else:
                text = 'TikTok hat die Veröffentlichung noch nicht bestätigt. Bitte zuerst im Konto prüfen, um einen Doppelupload zu vermeiden.'
            message = sent('sendMessage', {'text': text + '\n' + str((decision.get('platform_plan') or {}).get('tiktok', decision).get('title') or '')})
            remember('tiktok_status_message_id', message['message_id'])
        remember('state', 'DELIVERED')
        return handoff
    if status not in (None, 'MANUAL_UPLOAD_REQUIRED', 'TIKTOK_FAILED', 'TIKTOK_STUDIO_READY'):
        raise ValueError('TIKTOK_UPLOAD_STATUS_NOT_TERMINAL')
    if not handoff.get('tiktok_document_message_id'):
        video = job / 'short_tiktok.mp4'
        label = 'TikTok-Video zum Herunterladen'
        if status == 'TIKTOK_STUDIO_READY':
            clock = decision['platform_plan']['tiktok']['publish_at'][11:16]
            label = f'TikTok · Sicherungskopie. Automatischer Upload über Studio ab {clock} Uhr vorgesehen. Bitte nicht doppelt posten.'
        with video.open('rb') as stream:
            message = sent('sendDocument', {'caption':label, 'protect_content':'false',
                'disable_content_type_detection':'true'},
                {'document':(f'TAYVORIQ_TikTok_{rid}.mp4', stream, 'video/mp4')})
        media = message.get('document') or {}
        if (message.get('has_protected_content') or not media.get('file_id')
                or media.get('file_size', video.stat().st_size) != video.stat().st_size):
            raise ValueError('TIKTOK_DOWNLOAD_UNCONFIRMED')
        remember('tiktok_document_message_id', message['message_id'])
    if not handoff.get('tiktok_description_message_id'):
        message = sent('sendMessage', {'text':caption, 'disable_web_page_preview':'true'})
        remember('tiktok_description_message_id', message['message_id'])
    for message_id in replace_messages:
        if type(message_id) is not int or message_id <= 0 or message_id in messages:
            raise ValueError('OBSOLETE_PACKAGE_MESSAGE_INVALID')
        if message_id not in handoff.get('replaced_package_messages', []):
            telegram('deleteMessage', {'chat_id':chat, 'message_id':message_id})
            remember('replaced_package_messages', handoff.get('replaced_package_messages', []) + [message_id])
    remember('state', 'DELIVERED')
    print('YOUTUBE_REVIEW_RETIRED_TIKTOK_PACKAGE_DELIVERED')
    return handoff


def main():
    job = Path(sys.argv[1])
    rid = job.name
    root = 'https://api.github.com/repos/' + os.environ['GITHUB_REPOSITORY'] + '/contents/'
    headers = {'Authorization':'Bearer ' + os.environ['GH_TOKEN'], 'Accept':'application/vnd.github+json'}

    def read(path):
        response = requests.get(root + path + '?ref=main', headers=headers, timeout=30)
        response.raise_for_status()
        file = response.json()
        return file['sha'], json.loads(base64.b64decode(file['content']))

    path = '.automation/tayvoriq-publications/' + rid + '.json'
    _, publication = read(path)
    _, decision = read('.automation/tayvoriq-artifact-decisions/' + rid + '.json')

    def save(handoff):
        sha, latest = read(path)
        if latest.get('decision_id') != publication['decision_id'] or latest.get('youtube') != publication['youtube']:
            raise ValueError('PUBLICATION_CHANGED_DURING_HANDOFF')
        latest['telegram_handoff'] = handoff
        response = requests.put(root + path, headers=headers, timeout=30, json=dict(branch='main', sha=sha,
            message='Record ordered Telegram handoff after verified YouTube publication',
            content=base64.b64encode((json.dumps(latest, ensure_ascii=False, indent=2)+'\n').encode()).decode()))
        response.raise_for_status()

    deliver_package(job, decision, publication, save, [int(value) for value in sys.argv[2:]])


if __name__ == '__main__':
    main()
