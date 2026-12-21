"""Offline verifier for an owned TikTok Studio handoff. No network or browser access."""
import argparse
from datetime import datetime
import hashlib
from pathlib import Path

import tayvoriq_daily_shorts as daily
from tayvoriq_platform_plan import load, require, stamp, write
from tayvoriq_telegram_cut import assemble


def claim(d, pub, policy, lock, at, output):
    day, slot, rid = d['target_date'], d['daily_release']['slot'], str(d['review_id'])
    require(daily.studio_enabled(policy) and daily.new_daily(d) and daily.ready(d)
            and d.get('decided_via') == daily.VIA and daily.digest(policy) == d['daily_release']['policy_sha256']
            and lock == daily.reservation(d, slot), 'STUDIO_NOT_AUTHORIZED')
    daily.validate_portfolio_authority(d, rid)
    daily.validate_plan(d, slot, at)
    brief = d['platform_plan']['tiktok']
    require(daily.due(day, slot, at) and at >= stamp(brief['publish_at']), 'NOT_STUDIO_TIME')
    require(pub.get('state') == 'YOUTUBE_PUBLISHED' and pub.get('decision_id') == d['decision_id']
            and pub.get('decided_via') == daily.VIA and pub.get('authorization') == d['daily_release']
            and pub.get('youtube_verification', {}).get('visibility') == 'public'
            and str(pub.get('review_id')) == rid and pub.get('tiktok_status') == 'TIKTOK_STUDIO_READY'
            and pub.get('telegram_handoff', {}).get('state') == 'DELIVERED'
            and not pub.get('tiktok_post_ids') and not pub.get('tiktok_studio_claimed_at'), 'STUDIO_HELD')
    item = d['tiktok_cut']
    base = Path('portfolio/telegram-cuts') / d['portfolio_release_id'] / 'tiktok'
    proof = Path('studio-cut') / base / 'release'
    binding = load(proof / 'publication-preparation.json', {})
    require(binding.get('plan_sha256') == d['platform_plan_sha256']
            and all(binding.get(k) == item[k] for k in ('review_id', 'files_sha256', 'size_bytes',
                                                         'source_context_sha256')), 'UNBOUND_CUT')
    hashes = item['files_sha256']
    caption = (proof / 'tiktok_caption.txt').read_bytes()
    require(hashlib.sha256(caption).hexdigest() == hashes['tiktok_caption.txt']
            and caption.decode('utf-8').strip(), 'CAPTION_CHANGED')
    output.mkdir(parents=True, exist_ok=False)
    assemble(dict(asset_path=str(base / 'tiktok'), id=d['portfolio_release_id'],
                  sha256=hashes['short_tiktok.mp4'], size_bytes=item['size_bytes']), output / 'short_tiktok.mp4')
    (output / 'tiktok_caption.txt').write_bytes(caption)
    # Caller must compare-and-set this exact public ledger record before one submission.
    write(output / 'claim.json', dict(pub, tiktok_status='TIKTOK_STUDIO_CLAIMED',
                                      tiktok_studio_claimed_at=at.isoformat()))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('day', type=lambda v: datetime.strptime(v, '%Y-%m-%d').date().isoformat())
    parser.add_argument('slot', choices=daily.HOURS)
    args = parser.parse_args()
    lock = load(daily.slot_path(args.day, args.slot), {})
    name = str(int(lock['review_id'])) + '.json'
    claim(load(daily.DECISIONS / name, {}), load(daily.PUBLICATIONS / name, {}),
          load(daily.POLICY, {}), lock, daily.local_now(), Path('.platform-private/studio'))
