"""Turn two source-checked winners into locked briefs and a dated portfolio entry."""
import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import subprocess
import sys

from tayvoriq_platform_trends import (PRIVATE, VERSION, PLATFORMS, HOURS, ZONE, stamp, digest, load,
                                      rank, winners, read_inputs, space_titles)
from tayvoriq_global_duplicate_gate_v1 import run_gate, compare
from tayvoriq_artifact_approval import validate_portfolio_binding
from tayvoriq_retention_v5 import request_fields_from_trend
from tayvoriq_platform_trends import domain
from tayvoriq_space_series import series_brief

START = '2026-12-22'
ROOT = Path('.automation/tayvoriq-artifact-decisions')
BACKLOG = Path('state/tayvoriq-portfolio-backlog.json')
STOCK = Path('state/tayvoriq-preproduction.json')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2)+'\n')


def new_daily(d):
    return (d.get('review_channel') == 'portfolio_telegram' and
            str(d.get('target_date') or '') >= START)


def duplicate_guard(candidate, previous):
    ctx = candidate['source_context']
    result = run_gate(requests_dir=Path('requests'), source_request_id='', topic=candidate['title'],
                      source_context=ctx)
    require(result['passed'] and ctx['duplicate_check']['state'] == 'PASSED', 'DUPLICATE_CONTENT')
    for prior in previous:
        require(not compare(topic=candidate['title'], source_context=ctx, prior_topic=prior['title'],
                            prior_context=prior['source_context'])['blocked'], 'PREVIOUS_PLATFORM_TOPIC')


def bridge(candidate, platform, prior, now):
    other = 'tiktok' if platform == 'youtube' else 'youtube'
    handle = '@tayvoriqofficial' if other == 'tiktok' else '@tayvoriq'
    recent = [item['bridge'] for item in prior if item.get('bridge') and
              item['bridge'].get('to') == other and now - stamp(item['requested_at']) < timedelta(days=2)]
    if recent:
        return None
    for row in load(PRIVATE/'bridges.json', []):
        if row.get('title') != candidate['title'] or row.get('to') != other:
            continue
        line, url = row.get('line',''), row.get('url','')
        if not (domain(url, other) and handle in line and 5 <= len(line.split()) <= 22
                and row.get('verified_public') is True and row.get('extra_value')
                and timedelta(0) <= now - stamp(row['checked_at']) < timedelta(hours=24)
                and not any(line == (i.get('bridge') or {}).get('line') for i in prior)):
            continue
        if other == 'tiktok' and not re.fullmatch(r'https://www.tiktok.com/@tayvoriqofficial/video/\d+',url):
            continue
        if other == 'youtube' and (not re.fullmatch(r'https://www.youtube.com/(?:watch\?v=|shorts/)[\w-]{11}',url)
                or row.get('channel_id') != 'UC1HXp10KjkKmumqslJxxEZA'):
            continue
        return dict(to=other,line=line,url=url)
    return None


def make_plan(selected, history, signals, day, slot, now, prior):
    start = datetime.fromisoformat(day).replace(hour=HOURS[slot], tzinfo=ZONE)
    require(day >= START and now < start + timedelta(hours=2) and start-now <= timedelta(hours=36),
            'OUTSIDE_PREPARATION_WINDOW')
    require(2 <= len(selected) <= 5, 'NO_FILL')
    ranked = rank(selected, slot, signals, history, now)
    chosen = winners(ranked, youtube_titles=space_titles(selected))
    plan = dict(policy=VERSION, target_date=day, slot=slot)
    for p in PLATFORMS:
        lead = chosen[p]
        require(lead, 'NO_PLATFORM_LEAD')
        c, = [c for c in selected if c['title'] == lead['title']]
        ctx = c['source_context']
        require(p in ctx['platform_selection']['targets'], 'RANKING_CHANGED')
        duplicate_guard(c, prior)
        sources = ctx['sources']
        until = min(stamp(s['published_at']) for s in sources) + timedelta(hours=72)
        require(len({s['reporting_origin'].casefold() for s in sources}) >= 2 and
                all(stamp(s['published_at']) <= now for s in sources), 'SOURCE_ORIGIN')
        # Reserve the second hour for Studio. Keep at least 30 minutes between planned starts.
        due = start + timedelta(minutes=60 if p == 'tiktok' else min(30, lead['offset']))
        require(until > max(now, due), 'SOURCE_WILL_EXPIRE')
        direction = ('Suchfrage im Titel, Motiv und Frage sofort zeigen, dann Mechanismus und Auflösung.'
                     if p=='youtube' else 'Effekt im ersten Bild. Schneller Gegenbeweis, wechselnde Einstellungen und Auflösung.')
        # Keep the verified evidence, but give each native renderer its own locked direction.
        c, experiment = series_brief(c, day, slot, prior) if p == 'youtube' else (c, {})
        ctx = {**c['source_context'], 'platform_production': {'target':p, 'direction':direction, **experiment}}
        plan[p] = dict(title=c['title'], scope=c['trend_scope'], category=c.get('category'), requested_at=now.isoformat(),
                       source_context=ctx, source_context_sha256=digest(ctx), angle=c['content_angle'],
                       bridge=bridge(c,p,prior,now), retention=request_fields_from_trend(c),
                       hook=c['primary_hook'], payoff=c['explanation_core'], follow_reason=c['follow_reason'],
                       demand=lead['demand'], publish_at=due.isoformat(), expires_at=until.isoformat(),
                       target_seconds=[28,45] if p=='youtube' else [65,85],
                       direction=direction)
    if plan['youtube']['title'] != plan['tiktok']['title']:
        duplicate_guard(plan['tiktok'], [plan['youtube']])
    return plan


def validate_plan(d, slot, instant=None):
    if not new_daily(d):
        return
    plan = d.get('platform_plan') or {}
    require(plan.get('policy') == VERSION and plan.get('slot') == slot and plan.get('target_date') == d['target_date']
            and d.get('platform_plan_sha256') == digest(plan), 'PLATFORM_PLAN_REQUIRED')
    yt, tt = plan['youtube'], plan['tiktok']
    require(yt.get('scope') == 'science_future' and yt.get('category') == 'weltall',
            'YOUTUBE_SPACE_TOPIC_REQUIRED')
    require(yt['title'] == d['title'] and yt['source_context_sha256'] == d['source_context_sha256'],
            'YOUTUBE_BRIEF_CHANGED')
    require(stamp(tt['publish_at']) - stamp(yt['publish_at']) >= timedelta(minutes=30),
            'PLATFORM_SPACING_REQUIRED')
    if yt['title'] == tt['title']:
        require(min(yt['demand'], tt['demand']) >= 50, 'SHARED_TOPIC_WITHOUT_SIGNALS')
    for p in PLATFORMS:
        b = plan[p]
        start = datetime.fromisoformat(d['target_date']).replace(hour=HOURS[slot], tzinfo=ZONE)
        offsets = (0, 30) if p == 'youtube' else (60,)
        require(stamp(b['publish_at'])-start in [timedelta(minutes=i) for i in offsets], 'TIME_OUTSIDE_SLOT')
        require(b['target_seconds']==([28,45] if p=='youtube' else [65,85]), 'DURATION_POLICY_CHANGED')
        ctx = b['source_context']
        require(digest(ctx) == b['source_context_sha256'] and ctx['duplicate_check']['state'] == 'PASSED'
                and p in ctx['platform_selection']['targets'] and ctx['platform_selection']['policy'] == VERSION
                and len({s['reporting_origin'].strip().casefold() for s in ctx['sources']}) >= 2,
                'SOURCE_OR_SELECTION_CHANGED')
        require(stamp(b['expires_at']) <= min(stamp(s['published_at']) for s in ctx['sources'])+timedelta(hours=72),
                'INVALID_EXPIRY')
        if instant is not None:
            require(instant < stamp(b['expires_at']), 'EXPIRED_BRIEF')
    child = d['tiktok_cut']
    validate_portfolio_binding({**d, **{k: child[k] for k in ('review_id','size_bytes','files_sha256',
                                                            'source_context_sha256')}}, str(child['review_id']))
    require(child['source_context_sha256'] == tt['source_context_sha256'] and
            child['files_sha256']['short_tiktok.mp4'] != d['files_sha256']['short_youtube.mp4'],
            'INDEPENDENT_MASTER_REQUIRED')


def prepare(day, slot):
    selected, audit = PRIVATE/'selection.json', PRIVATE/'audit.json'
    subprocess.run([sys.executable, 'tools/tayvoriq_agent_trend_radar_v8.py', '--slot', slot,
                    '--prepared-only', '--output', str(selected), '--audit-output', str(audit)], check=True)
    a, packet = load(audit, {}), load(selected, {})
    require(a['quality_gates_weakened'] is False and a['provider'] == 'editorial' and
            a['selected_count'] == len(packet['trends']) and a['selection_id']==packet['selection_id'],
            'INVALID_RESEARCH')
    now = datetime.now(timezone.utc)
    signals, history = read_inputs(now)
    previous = [d['platform_plan'][p] for f in ROOT.glob('*.json') if (d:=load(f, {})).get('platform_plan')
                for p in PLATFORMS]
    plan = make_plan(packet['trends'], history, signals, day, slot, now, previous)
    path = PRIVATE/f'{day}-{slot}.json'
    require(not path.exists() or load(path,{}) == plan, 'PLAN_ALREADY_LOCKED')
    write(path, plan)
    for p in PLATFORMS:
        b = plan[p]
        request = dict(b['retention'], request_id=f'trends-{day}-{slot}-{p}', topic=b['title'],
                       source_context=b['source_context'], source_context_sha256=b['source_context_sha256'],
                       content_angle=b['angle'], trend_scope=b['scope'], retention_contract_version='v5',
                       retention_contract_sha256=digest({**b['retention'],'next_episode_queue_status':None}),
                       quality_gates_weakened=False, approval_required_before_youtube_publish=True,
                       target_platform=p, platform_brief_sha256=digest(b), platform_plan_sha256=digest(plan),
                       production_direction=b['direction'], target_seconds=b['target_seconds'], bridge=b['bridge'])
        write(PRIVATE/f'{day}-{slot}-{p}-request.json', request)
    # Only queue.json travels to the private worker. It replays the source and ranking gates.
    write(PRIVATE/'queue.json', dict(policy=VERSION, target_date=day, slot=slot,
          topics={p:plan[p]['title'] for p in PLATFORMS}, requested_at=now.isoformat(),
          research=load(Path(f'state/tayvoriq-verified-research-{slot}.json'),{}),
          signals=signals, bridges=load(PRIVATE/'bridges.json',[]), publication_authorized=False))
    print(path, digest(plan))
    return plan


def register(plan, proof):
    """Use actual release receipts. Never mint an audit, a Telegram ID or an approval."""
    day, slot = plan['target_date'], plan['slot']
    stock, backlog = load(STOCK, {}), load(BACKLOG, {})
    key = f'trends-{day}-{slot}'
    rid, release = proof['review_id'], proof['portfolio_release_id']
    path = ROOT/f'{rid}.json'
    require(not path.exists() and not any(b['slot']==slot and i.get('target_date')==day
            for b in backlog['batches'] for i in b['items']), 'EXISTING_SLOT')
    require(not any(i.get('request_id') == key for i in stock['items']), 'EXISTING_REQUEST')
    fields = ('review_id','studio_sha','studio_asset_sha','portfolio_release_id','size_bytes',
              'files_sha256','source_context_sha256','tiktok_cut')
    d = dict(schema='tayvoriq-artifact-approval', state='PENDING', review_channel='portfolio_telegram',
             request_id=key, title=plan['youtube']['title'], target_date=day,
             production_implementation_sha=proof['studio_sha'], platform_plan=plan, platform_plan_sha256=digest(plan),
             **{k:proof[k] for k in fields})
    validate_portfolio_binding(d, str(rid))
    validate_plan(d, slot, datetime.now(timezone.utc))
    for p in PLATFORMS:
        duplicate_guard(plan[p], [old['platform_plan'][q] for f in ROOT.glob('*.json')
                        if (old:=load(f,{})).get('platform_plan') for q in PLATFORMS])
    from tayvoriq_daily_shorts import prior_releases_verified
    require(prior_releases_verified(day, slot), 'PRIOR_RELEASE_UNVERIFIED')
    archive = 'https://github.com/mojo72549-arch/shorts-agent-studio/tree/'+d['studio_asset_sha']+'/portfolio/telegram-cuts/'+release
    item = dict(request_id=key,target_date=day,state='CUT_READY',cut_id=key,placement='VIDEOVORRAT',
                archive=archive,preview_run_id=rid,topic=d['title'],preview_sha256=d['files_sha256']['short_youtube.mp4'],
                control_center_release=dict(id=release,review_id=rid))
    backlog['batches'].append(dict(id=key,slot=slot,created=datetime.now(timezone.utc).isoformat(),items=[item]))
    stock['items'].append(dict(episode_id=key,request_id=key,action_id=key,title=d['title'],target_date=day,
                 state='STOCKED',publication_authorized=False,head_sha=d['studio_sha'],run_id=rid,
                 review_run_id=rid,storage_run_id=rid,storage_transport='private_pinned_portfolio'))
    write(path,d)
    write(BACKLOG,backlog)
    write(STOCK,stock)
    print('Commit together after preflight:', path, BACKLOG, STOCK)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('day',type=lambda x:datetime.strptime(x,'%Y-%m-%d').date().isoformat())
    parser.add_argument('slot',choices=HOURS)
    parser.add_argument('--register',type=Path)
    args = parser.parse_args()
    if args.register:
        register(load(PRIVATE/f'{args.day}-{args.slot}.json',{}),load(args.register,{}))
    else:
        prepare(args.day,args.slot)
