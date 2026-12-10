"""Report the confirmed upload independently of Telegram post-publication errors."""
import base64
import json
import os
from pathlib import Path
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def public_youtube_url(result):
    video_id = str(result.get('video_id') or '')
    url = result.get('url')
    if (result.get('status') == 'uploaded' and result.get('privacy_status') == 'public'
            and re.fullmatch(r'[A-Za-z0-9_-]{11}', video_id)
            and url == 'https://www.youtube.com/watch?v=' + video_id):
        return url


def failure_message(review_id, publication, run_url, receipt=None):
    youtube_url = None
    if (publication.get('state') == 'YOUTUBE_PUBLISHED'
            and str(publication.get('review_id')) == review_id):
        youtube_url = public_youtube_url(publication.get('youtube') or {})
    if not youtube_url and receipt:
        youtube_url = public_youtube_url((receipt.get('results') or {}).get('youtube_shorts') or {})
    if youtube_url:
        text = ('TAYVORIQ · YouTube veröffentlicht · Telegram-Nachbereitung offen\n\n'
            'Der öffentliche YouTube-Upload ist bestätigt.\n' + youtube_url + '\n\n'
            'Die Zustellung des TikTok-Pakets oder das Aufräumen in Telegram ist fehlgeschlagen. '
            'Deine Freigabe bleibt gespeichert. Ein erneuter Upload ist nicht nötig.')
    else:
        text = ('TAYVORIQ · Veröffentlichung gestoppt\n\n'
            'Deine Freigabe ist gespeichert. Der Upload wurde nicht als erfolgreich bestätigt. '
            'Eine erneute Freigabe ist nicht nötig.')
    return text + '\n\nFassung ' + review_id + '\n' + run_url


def main():
    rid = sys.argv[1]
    if not re.fullmatch(r'[0-9]{1,20}', rid):
        raise ValueError('INVALID_REVIEW_ID')
    repository = os.environ['GITHUB_REPOSITORY']
    publication = {}
    # The upload receipt was committed remotely after checkout; read current main.
    request = Request('https://api.github.com/repos/' + repository
        + '/contents/.automation/tayvoriq-publications/' + rid + '.json?ref=main',
        headers={'Authorization':'Bearer ' + os.environ['GH_TOKEN'],
            'Accept':'application/vnd.github+json'})
    try:
        with urlopen(request, timeout=30) as response:
            publication = json.loads(base64.b64decode(json.load(response)['content']))
    except (HTTPError, URLError, TimeoutError) as error:
        print('PUBLICATION_RECEIPT_LOOKUP_UNAVAILABLE:' + type(error).__name__)
    receipt = None
    job = os.environ.get('APPROVED_JOB_DIR')
    if job and Path(job).name == rid and (Path(job) / 'publish_result.json').is_file():
        receipt = json.loads((Path(job) / 'publish_result.json').read_text())
    run_url = (os.environ['GITHUB_SERVER_URL'] + '/' + repository
        + '/actions/runs/' + os.environ['GITHUB_RUN_ID'])
    text = failure_message(rid, publication, run_url, receipt)
    request = Request('https://api.telegram.org/bot' + os.environ['TELEGRAM_BOT_TOKEN'] + '/sendMessage',
        data=json.dumps(dict(chat_id=os.environ['TELEGRAM_CHAT_ID'], text=text)).encode(),
        headers={'Content-Type':'application/json'})
    with urlopen(request, timeout=30) as response:
        assert json.load(response)['ok'] is True, 'TELEGRAM_PUBLICATION_STATUS_UNCONFIRMED'


if __name__ == '__main__':
    main()
