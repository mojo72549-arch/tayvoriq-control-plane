"""Owner's publishing schedule for verified, dated Control Center Shorts."""
from datetime import datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
from zoneinfo import ZoneInfo

from tayvoriq_artifact_approval import validate_decision, validate_portfolio_binding
from tayvoriq_platform_plan import validate_plan, new_daily, stamp, HOURS, START as PAIR_START, load

POLICY = Path('state/tayvoriq-daily-shorts.json')
BACKLOG = Path('state/tayvoriq-portfolio-backlog.json')
STOCK = Path('state/tayvoriq-preproduction.json')
DECISIONS = Path('.automation/tayvoriq-artifact-decisions')
PUBLICATIONS = Path('.automation/tayvoriq-publications')
SLOTS = Path('.automation/tayvoriq-daily-slots')
ZONE = ZoneInfo('Europe/Berlin')
VIA = 'owner_daily_schedule'
START = '2026-12-16T19:00'


def local_now():
    return datetime.now(ZONE)


def scheduled_run():
    event = os.getenv('GITHUB_EVENT_NAME')
    wake = event == 'repository_dispatch' and os.getenv('TAYVORIQ_SHORTS_EVENT') == 'tayvoriq_daily_shorts_tick'
    return ((event == 'schedule' or wake)
            and os.getenv('GITHUB_REF') == 'refs/heads/main'
            and os.getenv('GITHUB_REPOSITORY') == 'mojo72549-arch/tayvoriq-control-plane'
            and os.getenv('TAYVORIQ_AUTO_PAUSED', '').lower().strip() in ('', 'false', '0'))


def enabled(policy):
    return (policy.get('schema') == 'tayvoriq-daily-shorts-v1' and policy.get('enabled') is True
            and policy.get('timezone') == ZONE.key and policy.get('first_local_slot') == START
            and policy.get('slots') == {slot: f'{h:02d}:00' for slot, h in HOURS.items()}
            and policy.get('window_minutes') == 120 and policy.get('youtube_privacy') == 'public')


def studio_enabled(policy):
    return (enabled(policy) and policy.get('tiktok_studio_enabled') is True
            and policy.get('tiktok_business_enabled') is False)


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def slot_path(day, slot):
    return SLOTS / f'{day}-{slot}.json'


def bound_slot(d, backlog, stock):
    """Only one exact, current CC release for this episode. No undated backfill."""
    day, rid = d.get('target_date'), d.get('review_id')
    if not day or type(rid) is not int or d.get('review_channel') != 'portfolio_telegram':
        return None
    entries = [(b.get('slot'), i) for b in backlog.get('batches', []) for i in b.get('items', [])
               if i.get('request_id') == d.get('request_id')]
    masters = [i for i in stock.get('items', []) if i.get('request_id') == d.get('request_id')]
    if len(entries) != 1 or len(masters) != 1:
        return None
    (slot, item), master = entries[0], masters[0]
    release = item.get('control_center_release') or {}
    if (slot not in HOURS or item.get('placement') != 'VIDEOVORRAT' or item.get('state') != 'CUT_READY'
            or item.get('target_date') != day or master.get('target_date') != day
            or item.get('preview_run_id') != rid or release.get('review_id') != rid
            or release.get('id') != d.get('portfolio_release_id')
            or item.get('preview_sha256') != (d.get('files_sha256') or {}).get('short_youtube.mp4')
            or not d.get('title') or item.get('topic') != d['title'] or master.get('title') != d['title']
            or not item.get('cut_id') or master.get('episode_id') != item['cut_id']
            or master.get('state') != 'STOCKED' or master.get('storage_transport') != 'private_pinned_portfolio'
            or not master.get('head_sha') or master['head_sha'] != d.get('production_implementation_sha')
            or any(master.get(k) != rid for k in ('run_id', 'review_run_id', 'storage_run_id'))):
        return None
    validate_portfolio_binding(d, str(rid))
    expected = ('https://github.com/mojo72549-arch/shorts-agent-studio/tree/'
                + d['studio_asset_sha'] + '/portfolio/telegram-cuts/' + d['portfolio_release_id'])
    return slot if item.get('archive') == expected else None


def ready(d):
    m = d.get('telegram_message_id')
    delivery = d.get('portfolio_delivery') or {}
    if new_daily(d) and (type(delivery.get('tiktok_message_id')) is not int
                         or delivery['tiktok_message_id'] <= 0 or delivery['tiktok_message_id'] == m):
        return False
    return (not d.get('daily_hold') and type(m) is int and m > 0 and delivery.get('state') == 'READY'
            and delivery.get('message_id') == m and delivery.get('buttons_confirmed') is True)


def prior_releases_verified(day, slot, active=None):
    # A missing optional noon story must not cancel the evening. A pending one must hold it.
    if slot == 'morning':
        return True
    if active is None:
        backlog, stock = load(BACKLOG, {}), load(STOCK, {})
        active = [(d, load(PUBLICATIONS / path.name, {}), bound_slot(d, backlog, stock))
                  for path in DECISIONS.glob('*.json') if (d := load(path, {})).get('target_date') == day]
    if any(d.get('target_date') == day and not bound and new_daily(d)
           and (d.get('platform_plan') or {}).get('slot') in ('morning', 'midday') for d, _, bound in active):
        return False
    for earlier in (('morning',) if slot == 'midday' else ('morning', 'midday')):
        rows = [(d, p) for d, p, bound in active if d.get('target_date') == day
                and bound == earlier]
        if earlier == 'midday' and not rows:
            continue
        if len(rows) != 1:
            return False
        d, p = rows[0]
        # Before paired releases the preview could stay PENDING after a verified receipt.
        accepted_states = ('APPROVED', 'PENDING') if day < PAIR_START else ('APPROVED',)
        if (not ready(d) or d.get('state') not in accepted_states or not d.get('decision_id')
                or p.get('state') != 'YOUTUBE_PUBLISHED' or p.get('decision_id') != d['decision_id']
                or p.get('youtube_verification', {}).get('visibility') != 'public'):
            return False
    return True


def slot_hour(day, slot):
    # Keep historical receipts verifiable without moving the standing schedule.
    if slot == 'midday' and day < PAIR_START:
        return None
    if slot == 'evening':
        return {'2026-12-16': 19, '2026-12-21': 13}.get(day, HOURS[slot])
    return HOURS.get(slot)


def due(day, slot, instant, decision=None):
    local = instant.astimezone(ZONE)
    hour = slot_hour(day, slot)
    if (day, slot) == ('2026-12-21', 'evening'):
        # This is the original evening reservation, moved once for the lunar eclipse.
        d = decision or {}
        request = d.get('schedule_request') or {}
        if not (d.get('review_id') == request.get('review_id') == 50676500106
                and d.get('request_id') == 'weltall-finsternis-v1-20261221'
                and d.get('planned_time') == '13:00'
                and request.get('scheduled_for') == '2026-12-21T13:00:00+01:00'
                and request.get('timezone') == ZONE.key and request.get('mode') == VIA
                and request.get('platform') == 'youtube' and request.get('visibility') == 'public'
                and request.get('master_sha256') == (d.get('files_sha256') or {}).get('short_youtube.mp4')
                == '807d320464f260f8acb2459390faa5bef33fea15b63fdaf443a183a073923561'):
            return False
    return (local.date().isoformat() == day and hour is not None and hour <= local.hour < hour+2
            and f'{day}T{hour:02d}:00' >= START)


def authorization(d, slot, policy, instant):
    """Preserve the review. Record the actual authority separately from any callback."""
    rid, day = str(d['review_id']), d['target_date']
    validate_plan(d, slot, instant)
    if new_daily(d) and instant < stamp(d['platform_plan']['youtube']['publish_at']):
        raise ValueError('DAILY_RELEASE_NOT_DUE')
    if not enabled(policy) or not due(day, slot, instant, d) or d.get('state') != 'PENDING' or not ready(d):
        raise ValueError('DAILY_RELEASE_NOT_DUE')
    return {**d, 'state': 'APPROVED', 'decided_via': VIA, 'decided_at': instant.isoformat(),
            'decision_id': f'daily-youtube-{day}-{slot}-{rid}',
            'daily_release': dict(slot=slot, platform='youtube', privacy='public',
                                  policy_sha256=digest(policy), pending_sha256=digest(d))}


def validate_portfolio_authority(d, rid):
    if d.get('decided_via') != VIA:
        return validate_decision(d, rid)
    validate_portfolio_binding(d, rid)
    day = d.get('target_date')
    binding = d.get('daily_release') or {}
    slot = binding.get('slot')
    pending = {k: v for k, v in d.items() if k not in ('decided_via', 'decided_at', 'decision_id', 'daily_release')}
    pending['state'] = 'PENDING'
    when = datetime.fromisoformat(d.get('decided_at', ''))
    validate_plan(d, slot, when)
    if new_daily(d) and when < stamp(d['platform_plan']['youtube']['publish_at']):
        raise ValueError('DAILY_RELEASE_NOT_DUE')
    if (d.get('state') != 'APPROVED' or not ready(d) or when.tzinfo is None or not due(day, slot, when, d)
            or binding.get('platform') != 'youtube' or binding.get('privacy') != 'public'
            or len(binding.get('policy_sha256', '')) != 64 or binding.get('pending_sha256') != digest(pending)
            or d.get('decision_id') != f'daily-youtube-{day}-{slot}-{rid}'):
        raise ValueError('DAILY_AUTHORIZATION_INVALID')


def select(read, decisions, instant):
    """Return review IDs to queue or publish. read() must see a consistent checkout."""
    policy = read(POLICY)
    if not enabled(policy):
        return {}
    backlog, stock = read(BACKLOG), read(STOCK)
    today = instant.astimezone(ZONE).date()
    days = {today.isoformat(), (today + timedelta(days=1)).isoformat()}
    records = [(d, read(PUBLICATIONS / (rid + '.json'))) for rid, d in decisions.items()]
    active = [(d, p, bound_slot(d, backlog, stock)) for d, p in records if d.get('target_date') in days]
    result = {}
    for d, pub, slot in active:
        if not slot or pub or d.get('daily_hold'):
            continue
        day, rid = d['target_date'], str(d['review_id'])
        if new_daily(d):
            try:
                validate_plan(d, slot, instant)
            except (TypeError, KeyError, ValueError, AttributeError):
                continue
            if (d.get('tiktok_cut') and any(
                    o.get('review_id') != d['review_id'] and
                    (p or o.get('state') in ('REJECTED','PENDING','APPROVED')) and
                    d['tiktok_cut']['files_sha256']['short_tiktok.mp4'] in (
                        (o.get('files_sha256') or {}).get('short_tiktok.mp4'),
                        ((o.get('tiktok_cut') or {}).get('files_sha256') or {}).get('short_tiktok.mp4'))
                    for o, p in records)):
                continue
            if not prior_releases_verified(day, slot, active):
                continue
        hour = slot_hour(day, slot)
        if hour is None or decisions.get(rid) != d or f'{day}T{hour:02d}:00' < START:
            continue
        if d.get('state') == 'PENDING':
            if any(k in d for k in ('decided_via', 'decided_at', 'decision_id', 'daily_release')):
                continue
        elif d.get('state') == 'APPROVED' and d.get('decided_via') == VIA:
            validate_portfolio_authority(d, rid)
            if d['daily_release']['policy_sha256'] != digest(policy) or d['daily_release']['slot'] != slot:
                continue
        else:
            continue
        if any(other.get('review_id') != d['review_id'] and (
                (p and other.get('request_id') == d['request_id'])
                or ((p or other.get('state') == 'REJECTED') and
                    (other.get('files_sha256') or {}).get('short_youtube.mp4') == d['files_sha256']['short_youtube.mp4']))
               for other, p in records):
            continue
        peers = [(o, p) for o, p, s in active if s == slot and o['target_date'] == day
                 and (p or o.get('state') in ('PENDING', 'APPROVED'))]
        if len(peers) != 1:
            continue
        if d.get('state') == 'PENDING' and not d.get('portfolio_delivery'):
            if instant.astimezone(ZONE).isoformat()[:16] < f'{day}T{hour+2:02d}:00':
                result[rid] = ('queue', slot)
            continue
        if new_daily(d) and instant < stamp(d['platform_plan']['youtube']['publish_at']):
            continue
        if not ready(d) or not due(day, slot, instant, d):
            continue
        if not new_daily(d) and not prior_releases_verified(day, slot, active):
            continue
        lock = read(slot_path(day, slot))
        if not lock or lock == reservation(d, slot):
            result[rid] = ('publish', slot)
    return result


def reservation(d, slot):
    return {'date': d['target_date'], 'slot': slot, 'review_id': d['review_id'],
            'sha256': d['files_sha256']['short_youtube.mp4'], 'request_id': d['request_id']}


def snapshot(root, read):
    return {p.stem: read(p) for p in (root / DECISIONS).glob('*.json')}
