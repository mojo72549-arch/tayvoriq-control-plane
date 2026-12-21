"""Direct TikTok Accounts API transport for an authorized, owned account.

No browser session, public file mirror or third-party scheduling service.
Only a successfully verified daily YouTube release can start a new post.
"""
import hashlib
import os
import re
from urllib.parse import urlparse

import requests

import tayvoriq_daily_shorts as daily

ROOT = 'https://business-api.tiktok.com/open_api/v1.3/business/'
KEYS = ('TIKTOK_BUSINESS_ACCESS_TOKEN', 'TIKTOK_BUSINESS_ID', 'TIKTOK_MEDIA_ENDPOINT',
        'TIKTOK_MEDIA_BUCKET', 'TIKTOK_MEDIA_ACCESS_KEY', 'TIKTOK_MEDIA_SECRET_KEY')
MANUAL = 'MANUAL_UPLOAD_REQUIRED'
READY = 'TIKTOK_READY'
STARTED = 'TIKTOK_POST_STARTED'
PROCESSING = 'TIKTOK_PROCESSING'
UNKNOWN = 'TIKTOK_UNCONFIRMED'
LIVE = 'TIKTOK_PUBLISHED'
FAILED = 'TIKTOK_FAILED'


def configured():
    return all(os.environ.get(key, '').strip() for key in KEYS)


def eligible(policy, d):
    return (daily.scheduled_run() and daily.enabled(policy) and policy.get('tiktok_business_enabled') is True
            and d.get('decided_via') == daily.VIA and d.get('daily_release', {}).get('policy_sha256') == daily.digest(policy)
            and daily.due(d.get('target_date'), d.get('daily_release', {}).get('slot'), daily.local_now())
            and configured())


def account(method, resource, **params):
    """No implicit redirect or retry of POST. Do not echo credentials or platform errors."""
    data = {'business_id': os.environ['TIKTOK_BUSINESS_ID'], **params}
    response = requests.request(method, ROOT + resource,
        headers={'Access-Token': os.environ['TIKTOK_BUSINESS_ACCESS_TOKEN']},
        allow_redirects=False, timeout=(5, 35), **({'params': data} if method == 'GET' else {'json': data}))
    if response.status_code != 200:
        raise RuntimeError('TIKTOK_HTTP_UNCONFIRMED')
    record = response.json()
    if record.get('code') != 0 or not isinstance(record.get('data'), dict):
        raise RuntimeError('TIKTOK_API_UNCONFIRMED')
    return record['data']


class PrivateMedia:
    """Short-lived links on an operator-owned, TikTok-verified HTTPS host."""
    def __init__(self, rid):
        import boto3
        from botocore.config import Config
        endpoint = os.environ['TIKTOK_MEDIA_ENDPOINT']
        url = urlparse(endpoint)
        if (url.scheme != 'https' or not url.hostname or url.username or url.password or url.query
                or url.fragment or url.path not in ('', '/')):
            raise ValueError('TIKTOK_OWNED_HTTPS_ORIGIN_REQUIRED')
        self.host = url.netloc
        self.bucket = os.environ['TIKTOK_MEDIA_BUCKET']
        self.key = 'tayvoriq/' + rid
        self.client = boto3.client('s3', endpoint_url=endpoint, region_name=os.environ.get('TIKTOK_MEDIA_REGION') or 'us-east-1',
            aws_access_key_id=os.environ['TIKTOK_MEDIA_ACCESS_KEY'],
            aws_secret_access_key=os.environ['TIKTOK_MEDIA_SECRET_KEY'],
            config=Config(signature_version='s3v4', s3={'addressing_style': 'path'}, retries={'max_attempts': 1}))

    def stage(self, path):
        params = dict(Bucket=self.bucket, Key=self.key + '.mp4')
        with path.open('rb') as stream:
            self.client.put_object(**params, Body=stream, ContentType='video/mp4')
        signed = self.client.generate_presigned_url('get_object', Params=params, ExpiresIn=3600)
        url = urlparse(signed)
        if url.scheme != 'https' or url.netloc != self.host or not url.query:
            raise ValueError('TIKTOK_SIGNED_ORIGIN_INVALID')
        return signed

    def remember(self, share):
        self.client.put_object(Bucket=self.bucket, Key=self.key + '.receipt', Body=share.encode('utf-8'))

    def lookup(self):
        return self.client.get_object(Bucket=self.bucket, Key=self.key + '.receipt')['Body'].read(512).decode('utf-8')

    def clear(self):
        for suffix in ('.mp4', '.receipt'):
            try:
                self.client.delete_object(Bucket=self.bucket, Key=self.key + suffix)
            except Exception:
                print('TikTok private bucket lifecycle cleanup required.')


def transfer(job, d, p, policy, save, *, api=account, media=PrivateMedia):
    """CAS before the only POST. Future ticks can only check the private receipt."""
    state = p.get('tiktok_status')
    if state not in (READY, STARTED, PROCESSING):
        return p
    if (p.get('state') != 'YOUTUBE_PUBLISHED' or p.get('decision_id') != d.get('decision_id')
            or p.get('decided_via') != daily.VIA or p.get('authorization') != d.get('daily_release')
            or p.get('youtube_verification', {}).get('visibility') != 'public'
            or p.get('telegram_handoff') or str(p.get('review_id')) != str(d.get('review_id'))):
        raise ValueError('TIKTOK_SOURCE_UNBOUND')
    rid = str(d['review_id'])
    daily.validate_portfolio_authority(d, rid)

    def update(status, **extra):
        nonlocal p
        next_record = {**p, 'tiktok_status': status, **extra}
        save(p, next_record)
        p = next_record

    if state == READY:
        if not eligible(policy, d):
            update(MANUAL)
            return p
        path = job / 'short_tiktok.mp4'
        text = job / 'tiktok_caption.txt'
        for file in (path, text):
            if file.is_symlink() or hashlib.sha256(file.read_bytes()).hexdigest() != (d['tiktok_cut'] if daily.new_daily(d) else d)['files_sha256'][file.name]:
                raise ValueError('TIKTOK_ASSET_CHANGED')
        caption = text.read_text(encoding='utf-8').strip()
        try:
            settings = api('GET', 'video/settings/')
            if (not caption or len(caption) > 2200
                    or 'PUBLIC_TO_EVERYONE' not in (settings.get('privacy_level_options') or [])):
                raise ValueError('TIKTOK_PUBLIC_POST_NOT_AVAILABLE')
            storage = media(rid)
            signed = storage.stage(path)
        except Exception:
            update(MANUAL)
            return p
        post_info = {'caption': caption, 'is_ai_generated': True, 'is_branded_content': False,
                     'is_brand_organic': False, 'disable_duet': settings.get('duet_disabled') is not False,
                     'disable_stitch': settings.get('stitch_disabled') is not False,
                     'disable_comment': settings.get('comment_disabled') is not False}
        update(STARTED)
        try:
            receipt = api('POST', 'video/publish/', video_url=signed, post_info=post_info)
            share = str(receipt.get('share_id') or '').strip()
            if not share or len(share.encode()) > 512:
                raise ValueError('TIKTOK_NO_RECEIPT')
            storage.remember(share)
        except Exception:
            update(UNKNOWN)
            return p
        update(PROCESSING, tiktok_checks=0)
    elif state == STARTED:
        # A previous runner died at the network boundary.
        update(UNKNOWN)
        return p
    checks = p.get('tiktok_checks', 0) + 1
    try:
        storage = media(rid)
        share = storage.lookup()
        if not share:
            raise ValueError('TIKTOK_NO_RECEIPT')
        result = api('GET', 'publish/status/', publish_id=share)
        ids = result.get('post_ids')
    except Exception:
        result, ids = {}, None
    if result.get('status') == 'PUBLISH_COMPLETE' and isinstance(ids, list) and ids and all(
            re.fullmatch(r'[1-9][0-9]{5,24}', str(i)) for i in ids):
        update(LIVE, tiktok_post_ids=[str(i) for i in ids], tiktok_checks=checks)
        storage.clear()
    elif result.get('status') == 'FAILED':
        update(FAILED, tiktok_checks=checks)
        storage.clear()
    else:
        update(PROCESSING if checks < 7 else UNKNOWN, tiktok_checks=checks)
    return p


def preflight():
    import tempfile
    from pathlib import Path
    from uuid import uuid4

    if not configured():
        raise SystemExit('TikTok account or media credentials missing.')
    try:
        settings = account('GET', 'video/settings/')
        if 'PUBLIC_TO_EVERYONE' not in (settings.get('privacy_level_options') or []):
            raise ValueError('Public posting unavailable')
        storage = PrivateMedia('test-' + uuid4().hex)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / 'probe'
                path.write_bytes(b'TAYVORIQ media connectivity test')
                signed = storage.stage(path)
                response = requests.get(signed, allow_redirects=False, timeout=(5, 15))
                if response.status_code != 200 or response.content != path.read_bytes():
                    raise ValueError('Invalid response from staging host')
                unsigned = requests.get(signed.split('?')[0], allow_redirects=False, timeout=(5, 15))
                if unsigned.status_code not in (401, 403, 404):
                    raise ValueError('Media host not private')
        finally:
            storage.clear()
    except Exception:
        raise SystemExit('TikTok settings or private media verification failed. No post attempted.') from None
    print('Public account setting and private HTTPS media round trip confirmed. No post attempted.')


if __name__ == '__main__':
    preflight()
