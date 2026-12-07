"""Confirm the YouTube receipt and hand the TikTok upload package to Telegram."""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import requests


def deliver_package(job, youtube_url, review_id):
    if not re.fullmatch(r'[0-9]{1,20}', review_id):
        raise ValueError('TIKTOK_REVIEW_ID_INVALID')
    caption = (job / 'tiktok_caption.txt').read_text(encoding='utf-8').strip()
    heading = f'YouTube veröffentlicht\n{youtube_url}\n\nTikTok-Uploadpaket zur manuellen Veröffentlichung\n'
    text = heading + caption if len(heading + caption) <= 1024 else caption
    video = job / 'short_tiktok.mp4'
    token = os.environ['TELEGRAM_BOT_TOKEN']
    chat_id = os.environ['TELEGRAM_CHAT_ID']
    try:
        with video.open('rb') as stream:
            response = requests.post(f'https://api.telegram.org/bot{token}/sendDocument',
                                     data={'chat_id': chat_id, 'caption': text[:1024],
                                           'disable_content_type_detection': 'true', 'protect_content': 'false'},
                                     files={'document': (f'TAYVORIQ_TikTok_{review_id}.mp4', stream, 'video/mp4')},
                                     timeout=(10, 180))
        response.raise_for_status()
        payload = response.json()
        message = payload.get('result') or {}
        media = message.get('document') or message.get('video') or {}
        if (payload.get('ok') is not True or type(message.get('message_id')) is not int
                or message['message_id'] <= 0 or str((message.get('chat') or {}).get('id')) != chat_id
                or message.get('has_protected_content') or not media.get('file_id')
                or (media.get('file_size') is not None and media['file_size'] != video.stat().st_size)):
            raise ValueError('telegram message has no matching downloadable attachment')
    except (requests.RequestException, ValueError, OSError) as exc:
        raise RuntimeError(f'TIKTOK_PACKAGE_DELIVERY_UNCONFIRMED:{type(exc).__name__}') from None
    print(f'TIKTOK_PACKAGE_DELIVERED:{message["message_id"]}')
    return message['message_id']


def main():
    job = Path(sys.argv[1])
    youtube = json.loads((job / 'publish_result.json').read_text())['results']['youtube_shorts']
    deliver_package(job, youtube['url'], job.name)


if __name__ == '__main__':
    main()
