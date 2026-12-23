"""Platform-specific ranking AFTER V8 eligibility. No network or publication authority."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from statistics import median
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

VERSION = 'PLATFORM_TRENDS_V1'
ZONE = ZoneInfo('Europe/Berlin')
WINDOWS = (24, 72, 168)
PLATFORMS = ('youtube', 'tiktok')
HOURS = {'morning': 7, 'midday': 12, 'evening': 17}
# Insights remain in the private studio repo. The public controller can use
# public snapshots or a private, ephemeral copy prepared by the owner job.
PRIVATE = Path('.platform-private')
PUBLIC = Path('state/tayvoriq-public-performance.json')


def stamp(value):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError('MISSING_TIMEZONE')
    return dt.astimezone(timezone.utc)


def load(path, default):
    return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else default


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'),
                             allow_nan=False).encode()).hexdigest()


def number(x):
    return type(x) in (float, int) and math.isfinite(x) and x >= 0


def domain(url, platform):
    p = urlparse(url)
    return (p.scheme == 'https' and not p.username and p.hostname in
            {'youtube': {'www.youtube.com', 'youtube.com', 'studio.youtube.com', 'music.youtube.com'},
             'tiktok': {'www.tiktok.com','tiktok.com','ads.tiktok.com','www.tiktokstudio.com'}}[platform]
            and p.path not in ('', '/'))


def demand(c, platform, signals, now):
    # A news report, video lifetime count or unmeasured editorial estimate
    # never substitutes for native demand. Do not count duplicate URLs twice.
    found = {}
    for s in signals:
        if s.get('platform') != platform or s.get('title') != c['title']:
            continue
        try:
            age = now - stamp(s['observed_at'])
            x, url, kind = s['value'], s['url'], s['kind']
            if (not domain(url, platform) or not number(x) or not 0 < x
                    or not timedelta(0) <= age <= timedelta(hours=24)
                    or not str(s.get('label', '')).strip()):
                continue
            if kind in ('search_rank', 'trend_rank') and type(x) is int and x <= 100:
                strength = 101 - x
            elif kind in ('search_growth_pct','view_growth_pct','post_growth_pct') and number(s.get('baseline')) and s['baseline'] > 0:
                strength = min(100, 25 * math.log2(1 + x / 25))
            else:
                continue
            found[url] = max(found.get(url, 0), strength)
        except (ValueError, KeyError, TypeError):
            continue
    return round(max(found.values(), default=0), 2)


def observations(rows, now):
    """Deduplicate by platform + video + checkpoint. Retain the nearest real reading."""
    out = {}
    for row in rows:
        try:
            p, vid = row['platform'], row['video_id']
            if p not in PLATFORMS or not re.fullmatch(r'[\w-]{11}' if p == 'youtube' else r'[1-9]\d{15,20}', vid):
                continue
            if row.get('source') not in ({'youtube_studio','youtube_public'} if p == 'youtube' else {'tiktok_studio'}):
                continue
            at, pub = stamp(row['observed_at']), stamp(row['published_at'])
            age = (at - pub).total_seconds() / 3600
            h = next((h for h in WINDOWS if h <= age <= h + 4), None)
            if not h or not timedelta(0) <= now - at < timedelta(days=30) or not row.get('scope'):
                continue
            views = row['metrics'].get('views')
            if not number(views):
                continue
            key = p, vid, h
            old = out.get(key)
            priority = (row['source'] != 'youtube_public', -age)
            if old is None or priority > old[0]:
                out[key] = priority, dict(row, checkpoint=h, age_hours=age)
        except (TypeError, ValueError, KeyError, AttributeError):
            continue
    return [v for _, v in out.values()]


def read_inputs(now):
    rows = load(PRIVATE/'observations.json', [])
    archive = load(Path('state/tayvoriq-video-archive.json'), {}).get('records', [])
    scopes = {str(r.get('review_id')): r.get('trend_scope') or
              (r.get('source_context') or {}).get('trend_scope') for r in archive}
    for path in Path('.automation/tayvoriq-artifact-decisions').glob('*.json'):
        plan = load(path, {}).get('platform_plan') or {}
        if plan:
            scopes[path.stem] = plan['youtube']['scope']
    for vid, x in load(PUBLIC, {}).get('records', {}).items():
        for obs in x.get('checkpoints', {}).values():
            rows.append(dict(obs, platform='youtube', video_id=vid, source='youtube_public',
                             scope=scopes.get(str(x['review_id']))))
    return load(PRIVATE/'signals.json', []), observations(rows, now)


def learning(rows, platform, scope, slot):
    """Compare like ages only. No private data is serialized with the rank."""
    rows = [r for r in rows if r['platform'] == platform]
    adjustment, offsets = [], {0: [], 30: [], 60: []}
    for h in WINDOWS:
        sample = [r for r in rows if r['checkpoint'] == h]
        if len(sample) < 6:
            continue
        for metric, weight in [('views', .20), ('engaged_views', .15),
                               ('retention_pct', .30), ('completion_pct', .15), ('followers_gained', .20)]:
            group, topic, timed = [], [], {k: [] for k in offsets}
            for r in sample:
                m = r['metrics']
                value = m.get(metric)
                if not number(value) or (not m['views'] and metric != 'views'):
                    continue
                if metric in ('followers_gained', 'engaged_views'):
                    value = value / m['views']
                group.append(value)
                if r['scope'] == scope:
                    topic.append(value)
                t = stamp(r['published_at']).astimezone(ZONE)
                minute = (t.hour - HOURS[slot]) * 60 + t.minute
                if 0 <= minute < 90:
                    timed[minute // 30 * 30].append(value)
            if len(group) < 6:
                continue
            baseline = median(group)
            def delta(values):
                m = median(values)
                return (m - baseline) / (m + baseline) if m + baseline else 0
            if len(topic) >= 3:
                adjustment.append((weight, delta(topic)))
            for start, values in timed.items():
                if len(values) >= 6:
                    offsets[start].append((weight, delta(values)))
    def score(pairs):
        return sum(w*v for w,v in pairs) / max(1, sum(w for w,_ in pairs))
    viable = [k for k in offsets if offsets[k]]
    start = max(viable, key=lambda k: score(offsets[k])) if len(viable) >= 2 else 0
    return round(10*score(adjustment), 3), start


def rank(candidates, slot, signals, history, now):
    from tayvoriq_space_series import series_adjustment
    scores = {}
    for p in PLATFORMS:
        ranked = []
        for c in candidates:
            ctx = c.get('source_context') or {}
            criteria = c.get('criteria') or {}
            fit = (ctx.get('regional_assessment') or {}).get('scores', {}).get(p)
            base = c.get('trend_selection_score', 0)
            fit = fit if number(fit) else base
            fresh = criteria.get('aktualitaet', 0)
            visual = criteria.get('visuell', 0)
            follow = c.get('follow_conversion_potential', 0)
            returning = c.get('return_viewer_score', 0)
            momentum = demand(c, p, signals, now)
            learnt, offset = learning(history, p, c.get('trend_scope'), slot)
            if p == 'youtube' and c['title'] in space_titles([c]):
                learnt += series_adjustment(c['title'],history)
            score = (.20*fresh + .15*base + .15*fit + .25*momentum + learnt +
                     (.15*follow + .10*returning if p == 'youtube' else .20*visual + .05*follow))
            ranked.append(dict(title=c['title'], score=round(score, 3), demand=momentum,
                               feedback=learnt, offset=offset))
        scores[p] = sorted(ranked, key=lambda x: (-x['score'], x['title']))
    return scores


def space_titles(candidates):
    # The science scope alone also includes unrelated technology and research.
    return {c['title'] for c in candidates
            if c.get('trend_scope') == 'science_future' and c.get('category') == 'weltall'}


def winners(scores, *, youtube_titles=None):
    # Constrain only YouTube. Keep TikTok's native ranking and shared-topic rule.
    youtube = [r for r in scores['youtube'] if youtube_titles is None or r['title'] in youtube_titles]
    if not youtube:
        raise ValueError('YOUTUBE_SPACE_TOPIC_REQUIRED')
    yt, tt = youtube[0], scores['tiktok'][0]
    if yt['title'] == tt['title'] and min(yt['demand'], tt['demand']) < 50:
        alternate = next((r for r in youtube if r['title'] != tt['title']), None)
        if alternate and (yt['demand'], yt['score']) < (tt['demand'], tt['score']):
            yt = alternate
        else:
            tt = next((r for r in scores['tiktok'] if r['title'] != yt['title']), None)
    return {'youtube': yt, 'tiktok': tt}


def annotate(selected, slot):
    now = datetime.now(timezone.utc)
    signals, history = read_inputs(now)
    scores = rank(selected, slot, signals, history, now)
    # Other V8 callers can still research general stories. Daily pairs require space in make_plan.
    chosen = winners(scores, youtube_titles=space_titles(selected) or None)
    for c in selected:
        c['source_context']['platform_selection'] = {
            'policy': VERSION, 'targets': [p for p, r in chosen.items() if r and r['title'] == c['title']],
            'scores': {p: next(x['score'] for x in scores[p] if x['title'] == c['title']) for p in PLATFORMS}}
    # The legacy review-only worker accepts one request. A paired daily
    # production consumes both winners by identity through the private brief.
    return sorted(selected, key=lambda c: ('youtube' not in c['source_context']['platform_selection']['targets'],
                                           -c['source_context']['platform_selection']['scores']['youtube']))


def ingest(batch, now):
    """Update an untracked private copy. Publish neither private metrics nor session data."""
    keep = []
    for r in load(PRIVATE/'observations.json', []) + batch:
        if not timedelta(0) <= now - stamp(r['observed_at']) < timedelta(days=30):
            continue
        if r['platform'] not in PLATFORMS or not domain(r['url'], r['platform']):
            raise ValueError('OBSERVATION_SOURCE')
        if r['video_id'] not in r['url'] or r['source'] != r['platform'] + '_studio':
            raise ValueError('VIDEO_MISMATCH')
        if not r['scope'] or stamp(r['published_at']) > stamp(r['observed_at']):
            raise ValueError('MISSING_PUBLICATION')
        if not all(v is None or number(v) for v in r['metrics'].values()):
            raise ValueError('INVALID_MEASUREMENT')
        keep.append(r)
    kept = observations(keep, now)
    out = []
    summary = {}
    for p in PLATFORMS:
        summary[p] = {}
        for h in WINDOWS:
            subset = [r for r in kept if r['platform'] == p and r['checkpoint'] == h]
            summary[p][h] = {'n': len(subset), 'provisional': h < 72}
            for key in ('views','engaged_views','retention_pct','completion_pct','followers_gained'):
                values = [r['metrics'][key] for r in subset if number(r['metrics'].get(key))]
                summary[p][h][key] = median(values) if values else None
            out.extend(subset)
    PRIVATE.mkdir(exist_ok=True)
    (PRIVATE/'observations.json').write_text(json.dumps(out, indent=2, ensure_ascii=False)+'\n')
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == '__main__':
    import sys
    ingest(json.loads(Path(sys.argv[1]).read_text()), datetime.now(timezone.utc))
