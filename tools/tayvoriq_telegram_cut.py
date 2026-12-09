"""Verify and deliver an owner-requested portfolio MP4."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen


BACKLOG = Path('state/tayvoriq-portfolio-backlog.json')
ASSET_ROOT = 'portfolio/telegram-cuts'


def resolve():
    event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text())
    payload = event.get('client_payload', {})
    check = os.environ['GITHUB_EVENT_NAME'] == 'push'
    preview_id = os.environ['CHECK_PREVIEW_ID'] if check else payload.get('id', '')
    update_id = payload.get('update_id')
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{2,43}', preview_id):
        raise ValueError('Invalid cut ID')
    if not check and (type(update_id) is not int or update_id <= 0):
        raise ValueError('Invalid Telegram update')

    backlog = json.loads(BACKLOG.read_text())
    if backlog['schema'] != 'tayvoriq-portfolio-backlog-v1':
        raise ValueError('Invalid portfolio inventory')
    matches = [
        row for batch in backlog['batches'] for row in batch['items']
        if row.get('state') == 'CUT_READY' and row.get('placement') == 'VIDEOVORRAT'
        and (row.get('telegram_preview') or {}).get('id') == preview_id
    ]
    if len(matches) != 1:
        raise ValueError('Cut is no longer available')
    row, = matches
    preview = row['telegram_preview']
    if not re.fullmatch(r'[a-f0-9]{64}', preview.get('sha256', '')):
        raise ValueError('Invalid cut checksum')
    if not check and preview['sha256'] != payload.get('sha256'):
        raise ValueError('The requested revision has changed')
    if not re.fullmatch(r'[a-f0-9]{40}', preview.get('studio_commit', '')):
        raise ValueError('Invalid Studio revision')
    if type(preview.get('size_bytes')) is not int or not 1 <= preview['size_bytes'] <= 50_000_000:
        raise ValueError('Invalid Telegram file size')

    asset_path = f'{ASSET_ROOT}/{preview_id}'
    work = Path(os.environ['RUNNER_TEMP'])
    (work / 'telegram-cut.json').write_text(json.dumps({
        **preview, 'asset_path': asset_path, 'topic': row['topic'], 'update_id': update_id
    }))
    with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as output:
        print(f"studio_commit={preview['studio_commit']}", file=output)
        print(f'asset_path={asset_path}', file=output)


def assemble(preview, path):
    assets = Path('studio-cut') / preview['asset_path']
    manifest = json.loads((assets / 'manifest.json').read_text())
    if (manifest.get('schema') != 'tayvoriq-telegram-cut-v1'
            or any(manifest.get(key) != preview[key] for key in ('id', 'sha256', 'size_bytes'))):
        raise ValueError('Private MP4 manifest does not match the portfolio')
    parts = sorted(assets.glob('part-*'))
    if not parts or len(parts) != manifest.get('parts'):
        raise ValueError('Private MP4 is incomplete')
    digest = hashlib.sha256()
    size = 0
    with path.open('wb') as target:
        for part in parts:
            data = part.read_bytes()
            size += len(data)
            if size > preview['size_bytes']:
                raise ValueError('Private MP4 is larger than advertised')
            digest.update(data)
            target.write(data)
    if size != preview['size_bytes'] or digest.hexdigest() != preview['sha256']:
        raise ValueError('Private MP4 checksum failed')
    print(f"Verified portfolio MP4: {preview['id']} ({size} bytes)")


def repository_file(path, record=None, sha=None):
    url = f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/contents/{path}"
    data = None
    if record:
        data = json.dumps({
            'branch': 'main', 'message': f"Record Telegram cut {record['state'].lower()}",
            'content': base64.b64encode(json.dumps(record).encode()).decode(),
            **({'sha': sha} if sha else {})
        }).encode()
    req = Request(url, data=data, method='PUT' if record else 'GET', headers={
        'Authorization': f"Bearer {os.environ['GITHUB_TOKEN']}",
        'Accept': 'application/vnd.github+json', 'Content-Type': 'application/json',
        'User-Agent': 'tayvoriq-telegram-cut'
    })
    try:
        with urlopen(req, timeout=15) as response:
            return json.load(response)
    except HTTPError as error:
        if record is None and error.code == 404:
            return None
        raise


def read_record(path):
    existing = repository_file(path)
    return json.loads(base64.b64decode(existing['content'])) if existing else None


def receipt_path(preview):
    return f"run-status/telegram-cut-deliveries/{preview['update_id']}.json"


def cut_record(preview, state, **extra):
    return {'id': preview['id'], 'sha256': preview['sha256'], 'state': state, **extra}


def review_markup(preview):
    path = f"state/tayvoriq-portfolio-cut-decisions/{preview['id']}.json"
    decision = read_record(path)
    if decision and decision.get('sha256') == preview['sha256']:
        return None
    return {'inline_keyboard': [[
        {'text': '✅ Schnitt freigeben', 'callback_data': 'tcut:ok:' + preview['id']},
        {'text': '❌ Ablehnen', 'callback_data': 'tcut:no:' + preview['id']}
    ]]}


def telegram(method, body):
    token = os.environ['TELEGRAM_BOT_TOKEN']
    req = Request(f'https://api.telegram.org/bot{token}/{method}',
                  data=json.dumps(body).encode(), headers={'Content-Type': 'application/json'})
    try:
        with urlopen(req, timeout=25) as response:
            result = json.load(response)
    except HTTPError as error:
        result = json.load(error)
        if (method == 'editMessageReplyMarkup' and error.code == 400
                and str(result.get('description', '')).casefold().startswith('bad request: message is not modified')):
            return True
        raise RuntimeError(f'Telegram {method} was not accepted (HTTP {error.code})') from None
    if result.get('ok') is not True:
        raise RuntimeError(f'Telegram {method} was not confirmed')
    return result['result']


def verify_markup(message, owner, markup):
    message_id = message.get('message_id')
    if type(message_id) is not int or message_id <= 0 or str(message.get('chat', {}).get('id')) != owner:
        raise ValueError('Telegram response does not belong to the configured private chat')
    if markup and message.get('reply_markup') != markup:
        changed = telegram('editMessageReplyMarkup', {'chat_id': owner, 'message_id': message_id, 'reply_markup': markup})
        if changed is not True and changed.get('reply_markup') != markup:
            raise RuntimeError('Telegram did not confirm the requested inline buttons')
    return message_id


def add_buttons(preview):
    command_path = Path('.github/run-now/tayvoriq-telegram-cut-buttons.json')
    if not command_path.is_file():
        return
    command = json.loads(command_path.read_text())
    update_id = command.get('update_id')
    if (command.get('id') != preview['id'] or command.get('sha256') != preview['sha256']
            or type(update_id) is not int or update_id <= 0):
        raise ValueError('The delivered cut binding does not match')
    delivered = read_record(receipt_path({**preview, 'update_id': update_id}))
    if not (delivered and delivered.get('state') == 'DELIVERED'
            and all(delivered.get(key) == preview[key] for key in ('id', 'sha256'))):
        raise ValueError('Original Telegram delivery is not confirmed')
    card = f"run-status/telegram-cut-review-cards/{preview['id']}-{update_id}.json"
    markup = review_markup(preview)
    if repository_file(card) or not markup:
        print('The delivered cut already has a decision or a reserved Telegram card.')
        return
    owner = os.environ['TELEGRAM_CHAT_ID']
    if not owner or not os.environ['TELEGRAM_BOT_TOKEN']:
        raise ValueError('Missing Telegram delivery configuration')
    claim = repository_file(card,cut_record(preview,'SENDING'))['content']['sha']
    message = telegram('sendMessage', {
        'chat_id': owner, 'reply_markup': markup,
        'text': '🎬 Chiba Urban Monorail · Rückmeldung zur Schnittfassung\n\n'
                'Hier kannst du die zugestellte Fassung freigeben oder mit Grund ablehnen. '
                'Die Upload-Freigabe setzt eine bestätigte Qualitätsprüfung voraus.'
    })
    message_id = verify_markup(message,owner,markup)
    repository_file(card,cut_record(preview,'DELIVERED',message_id=message_id,buttons_confirmed=True),claim)
    print('Telegram confirmed both buttons for the already delivered cut.')


def send(preview, path):
    token = os.environ['TELEGRAM_BOT_TOKEN']
    owner = os.environ['TELEGRAM_CHAT_ID']
    if not token or not owner:
        raise ValueError('Missing Telegram delivery configuration')
    receipt_file = receipt_path(preview)
    if repository_file(receipt_file):
        print('This Telegram update was already handled.')
        return
    markup = review_markup(preview)
    receipt = repository_file(receipt_file,cut_record(preview,'SENDING'))['content']['sha']
    result = subprocess.run([
        'curl', '--silent', '--show-error', '--max-time', '90',
        '--form-string', f'chat_id={owner}', '--form-string', 'supports_streaming=true',
        '--form-string', 'caption=' + ('🎬 TAYVORIQ · Schnittfassung\n\n' + preview['topic'])[:1000],
        *(['--form-string', 'reply_markup=' + json.dumps(markup,ensure_ascii=False)] if markup else []),
        '--form', f'video=@{path};filename={preview["id"]}.mp4;type=video/mp4',
        f'https://api.telegram.org/bot{token}/sendVideo',
    ], capture_output=True, check=False)
    reply = json.loads(result.stdout) if result.returncode == 0 else {}
    message = reply.get('result', {})
    if (reply.get('ok') is not True or str(message.get('chat', {}).get('id')) != owner
            or not message.get('video', {}).get('file_id')):
        raise RuntimeError('Telegram cut delivery was not confirmed')
    message_id = verify_markup(message,owner,markup)
    repository_file(receipt_file,cut_record(preview,'DELIVERED',
        message_id=message_id,buttons_confirmed=bool(markup)),receipt)
    print('Telegram confirmed the MP4 in the configured private chat.')


def send_tiktok_cut(preview, path):
    command_path = Path('.github/run-now/tayvoriq-telegram-cut-tiktok.json')
    if not command_path.is_file():
        return
    command = json.loads(command_path.read_text())
    if not all(command.get(key) == preview[key] for key in ('id', 'sha256')):
        return
    decision = read_record(f"state/tayvoriq-portfolio-cut-decisions/{preview['id']}.json")
    if (not decision or decision.get('schema') != 'tayvoriq-portfolio-cut-decision-v1'
            or decision.get('state') != 'APPROVED'
            or not all(decision.get(key) == preview[key] for key in ('id', 'sha256'))):
        raise ValueError('The selected cut does not have a recorded editorial approval')
    caption = command['caption']
    if not isinstance(caption, str) or not caption.strip() or len(caption) > 800:
        raise ValueError('Invalid TikTok caption')
    receipt_file = f"run-status/telegram-cut-tiktok-deliveries/{preview['id']}.json"
    token = os.environ['TELEGRAM_BOT_TOKEN']
    owner = os.environ['TELEGRAM_CHAT_ID']
    if not token or not owner:
        raise ValueError('Missing Telegram delivery configuration')
    filename = 'TAYVORIQ_' + preview['id'] + '_TikTok.mp4'
    text = '🎵 TikTok · Schnittfassung zum Download\n\nBeschreibung zum Kopieren\n\n' + caption
    caption_sha = hashlib.sha256(text.encode()).hexdigest()
    existing = repository_file(receipt_file)
    if existing:
        delivered = json.loads(base64.b64decode(existing['content']))
        if (delivered.get('state') != 'DELIVERED'
                or not all(delivered.get(key) == preview[key] for key in ('id', 'sha256'))):
            raise ValueError('The delivered Telegram document could not be established')
        if delivered.get('caption_sha256') != caption_sha:
            changed = telegram('editMessageCaption', {
                'chat_id': owner, 'message_id': delivered['message_id'], 'caption': text
            })
            if verify_markup(changed,owner,None) != delivered['message_id'] or changed.get('caption') != text:
                raise RuntimeError('Telegram did not confirm the revised caption')
            repository_file(receipt_file,{**delivered,'caption_sha256':caption_sha},existing['sha'])
            print('Telegram confirmed the revised caption on the original download.')
        return
    receipt = repository_file(receipt_file,cut_record(preview,'SENDING'))['content']['sha']
    result = subprocess.run([
        'curl', '--silent', '--show-error', '--max-time', '90',
        '--form-string', f'chat_id={owner}', '--form-string', f'caption={text}',
        '--form-string', 'protect_content=false',
        '--form', f'document=@{path};filename={filename};type=video/mp4',
        f'https://api.telegram.org/bot{token}/sendDocument'
    ],capture_output=True,check=False)
    reply = json.loads(result.stdout) if result.returncode == 0 else {}
    message = reply.get('result', {})
    document = message.get('document', {})
    if (reply.get('ok') is not True or str(message.get('chat', {}).get('id')) != owner
            or document.get('file_name') != filename or document.get('file_size') != preview['size_bytes']
            or not document.get('file_id')):
        raise RuntimeError('Telegram did not confirm the requested TikTok download')
    message_id = verify_markup(message,owner,None)
    repository_file(receipt_file,cut_record(preview,'DELIVERED',message_id=message_id,filename=filename,caption_sha256=caption_sha),receipt)
    print('Telegram confirmed the MP4 and the caption for the approved cut.')


if __name__ == '__main__':
    action, = sys.argv[1:]
    if action == 'resolve':
        resolve()
    else:
        temp = Path(os.environ['RUNNER_TEMP'])
        binding = json.loads((temp / 'telegram-cut.json').read_text())
        if action == 'add-buttons':
            add_buttons(binding)
        else:
            video = temp / (binding['id'] + '.mp4')
            assemble(binding, video)
            if action == 'deliver':
                send(binding, video)
            elif action == 'tiktok-cut':
                send_tiktok_cut(binding, video)
