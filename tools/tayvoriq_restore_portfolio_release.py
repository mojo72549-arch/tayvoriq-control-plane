"""Restore a reviewed portfolio master from its pinned private checkout."""
import json
import shutil
import sys
from pathlib import Path

from tayvoriq_artifact_approval import validate_decision, validate_portfolio_binding, verify_evidence
from tayvoriq_telegram_cut import assemble
from tayvoriq_daily_shorts import validate_portfolio_authority


def restore(review_id, asset_path):
    if not review_id.isdecimal():
        raise ValueError('Invalid review ID')
    decision_path = Path('.automation/tayvoriq-artifact-decisions') / (review_id + '.json')
    decision = json.loads(decision_path.read_text(encoding='utf-8'))
    if decision.get('review_channel') == 'portfolio_telegram':
        validate_portfolio_binding(decision, review_id)
        if decision.get('state') == 'APPROVED':
            validate_portfolio_authority(decision, review_id)
        elif decision.get('state') != 'PENDING':
            raise ValueError('Portfolio release cannot be restored for this decision')
    elif decision.get('review_channel') == 'control_center':
        validate_decision(decision, review_id)
    else:
        raise ValueError('Unsupported portfolio review channel')
    if asset_path != 'portfolio/telegram-cuts/' + decision['portfolio_release_id']:
        raise ValueError('Release path does not match the review')
    from tayvoriq_platform_plan import new_daily
    if new_daily(decision):
        from tayvoriq_platform_bundle import restore_pair
        target = Path('approved-artifact/implementation/site/tayvoriq/runs') / review_id
        return restore_pair(decision, asset_path, target)
    assets = Path('studio-cut') / asset_path / 'release'
    proof = json.loads((assets / 'publication-preparation.json').read_text(encoding='utf-8'))
    if (proof['review_id'] != decision['review_id']
            or proof['source_context_sha256'] != decision['source_context_sha256']
            or proof['files_sha256'] != decision['files_sha256']):
        raise ValueError('Release evidence does not match the approval')
    target = Path('approved-artifact/implementation/site/tayvoriq/runs') / review_id
    shutil.copytree(assets, target)
    assemble(dict(id=decision['portfolio_release_id'], asset_path=asset_path,
                  sha256=proof['media_sha256'], size_bytes=decision['size_bytes']), target / 'short_youtube.mp4')
    shutil.copyfile(target / 'short_youtube.mp4', target / 'short_tiktok.mp4')
    verify_evidence(target, decision['files_sha256'], review_id)


if __name__ == '__main__':
    restore(*sys.argv[1:])
