"""Check the immutable bundle attached to an authenticated review decision."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path


FILES = frozenset({'job.json', 'preapproval_ai_audit.json', 'publication_quality_gate.json',
                   'short_tiktok.mp4', 'short_youtube.mp4', 'tiktok_caption.txt', 'index.html'})


def validate_decision(decision, review_id):
    if (not isinstance(review_id, str) or not re.fullmatch(r'[0-9]{1,20}', review_id)
            or str(decision.get('review_id')) != review_id or decision.get('schema') != 'tayvoriq-artifact-approval'
            or decision.get('state') != 'APPROVED'
            or decision.get('decided_via') not in {'telegram_callback', 'control_center'}
            or not decision.get('decision_id')):
        raise ValueError('TELEGRAM_BOUND_APPROVAL_REQUIRED')
    if decision.get('review_channel') == 'control_center':
        if (decision.get('decided_via') != 'control_center'
                or decision.get('decision_id') != f'control-center-approval-{review_id}'
                or decision.get('telegram_message_id') is not None
                or not re.fullmatch(r'[a-z0-9-]{3,60}', str(decision.get('portfolio_release_id') or ''))
                or not re.fullmatch(r'[0-9a-f]{40}', str(decision.get('studio_asset_sha') or ''))
                or not re.fullmatch(r'[0-9a-f]{64}', str(decision.get('source_context_sha256') or ''))
                or type(decision.get('size_bytes')) is not int or decision['size_bytes'] < 1):
            raise ValueError('CONTROL_CENTER_BOUND_APPROVAL_REQUIRED')
    elif type(decision.get('telegram_message_id')) is not int or decision['telegram_message_id'] < 1:
        raise ValueError('TELEGRAM_BOUND_APPROVAL_REQUIRED')
    if decision.get('review_channel') == 'portfolio_telegram':
        validate_portfolio_binding(decision, review_id)
        delivery = decision.get('portfolio_delivery') or {}
        if (decision['decided_via'] != 'telegram_callback' or delivery.get('state') != 'READY'
                or delivery.get('buttons_confirmed') is not True
                or delivery.get('message_id') != decision['telegram_message_id']):
            raise ValueError('PORTFOLIO_TELEGRAM_APPROVAL_REQUIRED')
    if not re.fullmatch(r'[0-9a-f]{40}', str(decision.get('studio_sha') or '')):
        raise ValueError('APPROVED_STUDIO_SHA_INVALID')
    artifact_run = decision.get('artifact_run_id')
    if artifact_run is not None and (type(artifact_run) is not int or artifact_run < 1):
        raise ValueError('APPROVED_ARTIFACT_RUN_INVALID')
    hashes = decision.get('files_sha256')
    if not isinstance(hashes, dict) or hashes.keys() != FILES or any(
            not re.fullmatch(r'[a-f0-9]{64}', str(digest)) for digest in hashes.values()):
        raise ValueError('APPROVED_REVIEW_HASHES_MISSING')


def validate_portfolio_binding(record, review_id):
    """Check the stored master and immutable source binding before review or upload."""
    hashes = record.get('files_sha256')
    if (not re.fullmatch(r'[1-9][0-9]{0,15}', str(review_id))
            or str(record.get('review_id')) != str(review_id)
            or record.get('schema') != 'tayvoriq-artifact-approval'
            or record.get('review_channel') != 'portfolio_telegram'
            or not re.fullmatch(r'[a-z0-9-]{3,60}', str(record.get('portfolio_release_id') or ''))
            or not re.fullmatch(r'[A-Za-z0-9_-]{4,80}', str(record.get('request_id') or ''))
            or not re.fullmatch(r'[0-9a-f]{64}', str(record.get('source_context_sha256') or ''))
            or any(not re.fullmatch(r'[0-9a-f]{40}', str(record.get(key) or ''))
                   for key in ('studio_sha', 'studio_asset_sha'))
            or type(record.get('size_bytes')) is not int or not 1 <= record['size_bytes'] <= 50_000_000
            or not isinstance(hashes, dict) or hashes.keys() != FILES
            or any(not re.fullmatch(r'[a-f0-9]{64}', str(digest)) for digest in hashes.values())):
        raise ValueError('PORTFOLIO_MASTER_BINDING_INVALID')


def verify_package(directory: Path, decision, review_id):
    validate_decision(decision, review_id)
    verify_evidence(directory, decision['files_sha256'], review_id)


def verify_evidence(directory: Path, hashes, review_id):
    if hashes.keys() != FILES:
        raise ValueError('APPROVED_REVIEW_HASHES_MISSING')
    for name, expected in hashes.items():
        path = directory / name
        if not path.is_file() or path.is_symlink():
            raise ValueError('APPROVED_REVIEW_FILE_MISSING:' + name)
        with path.open('rb') as handle:
            if hashlib.file_digest(handle, 'sha256').hexdigest() != expected:
                raise ValueError('APPROVED_REVIEW_FILE_CHANGED:' + name)
    job = json.loads((directory / 'job.json').read_text(encoding='utf-8'))
    audit = json.loads((directory / 'publication_quality_gate.json').read_text(encoding='utf-8'))
    if (str(job.get('github_run_id')) != review_id or job.get('render_status') != 'DONE'
            or job.get('quality_report', {}).get('passed') is not True
            or audit.get('passed') is not True or audit.get('quality_gates_weakened') is not False
            or set(audit.get('targets') or ()) != {'youtube_shorts', 'tiktok'}):
        raise ValueError('APPROVED_REVIEW_GATE_UNCONFIRMED')
