"""Verify and deliver an owner-requested portfolio MP4."""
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


def delivery_receipt(preview, state=None, sha=None):
    url = (f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/contents/"
           f"run-status/telegram-cut-deliveries/{preview['update_id']}.json")
    data = None
    if state:
        import base64
        receipt = {'id': preview['id'], 'sha256': preview['sha256'], 'state': state}
        data = json.dumps({
            'branch': 'main', 'message': f'Telegram cut delivery {state.lower()}',
            'content': base64.b64encode(json.dumps(receipt).encode()).decode(),
            **({'sha': sha} if sha else {})
        }).encode()
    req = Request(url, data=data, method='PUT' if state else 'GET', headers={
        'Authorization': f"Bearer {os.environ['GITHUB_TOKEN']}",
        'Accept': 'application/vnd.github+json', 'Content-Type': 'application/json',
        'User-Agent': 'tayvoriq-telegram-cut'
    })
    try:
        with urlopen(req, timeout=15) as response:
            return json.load(response)
    except HTTPError as error:
        if state is None and error.code == 404:
            return None
        raise


def send(preview, path):
    token = os.environ['TELEGRAM_BOT_TOKEN']
    owner = os.environ['TELEGRAM_CHAT_ID']
    if not token or not owner:
        raise ValueError('Missing Telegram delivery configuration')
    if delivery_receipt(preview):
        print('This Telegram update was already handled.')
        return
    receipt = delivery_receipt(preview, 'SENDING')['content']['sha']
    result = subprocess.run([
        'curl', '--silent', '--show-error', '--max-time', '90',
        '--form-string', f'chat_id={owner}', '--form-string', 'supports_streaming=true',
        '--form-string', 'caption=' + ('🎬 TAYVORIQ · Schnittfassung\n\n' + preview['topic'])[:1000],
        '--form', f'video=@{path};filename={preview["id"]}.mp4;type=video/mp4',
        f'https://api.telegram.org/bot{token}/sendVideo',
    ], capture_output=True, check=False)
    reply = json.loads(result.stdout) if result.returncode == 0 else {}
    message = reply.get('result', {})
    if (reply.get('ok') is not True or str(message.get('chat', {}).get('id')) != owner
            or not message.get('video', {}).get('file_id')):
        raise RuntimeError('Telegram cut delivery was not confirmed')
    delivery_receipt(preview, 'DELIVERED', receipt)
    print('Telegram confirmed the MP4 in the configured private chat.')


if __name__ == '__main__':
    action, = sys.argv[1:]
    if action == 'resolve':
        resolve()
    else:
        temp = Path(os.environ['RUNNER_TEMP'])
        binding = json.loads((temp / 'telegram-cut.json').read_text())
        video = temp / (binding['id'] + '.mp4')
        assemble(binding, video)
        if action == 'deliver':
            send(binding, video)

