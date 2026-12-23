"""Small, source-preserving YouTube experiment. Never infer gains from net subscribers."""
from datetime import date
import re

LIFE, VIEW, WORLDS = 'Leben im All', 'Blick vom Mond', 'Fremde Welten'
# Apply the more specific viewpoint before the name of the celestial body.
ANGLES = (
    (VIEW, r'finsternis|wie (?:groß|klein|hell) (?:sähe|sieht|wirkt)|vom [\w-]*mond|von .+ aus (?:sehen|aussehen)|himmel über',
     ('Abonniere TAYVORIQ und schau mit uns vom Mond aus ins All.',
      'Abonniere TAYVORIQ, wenn du den Himmel anderer Welten sehen willst.')),
    (LIFE, r'ozean|enceladus|unter dem eis|eismond|\beuropa\b',
     ('Abonniere TAYVORIQ für mehr über die Ozeane unter dem Eis.',
      'Abonniere TAYVORIQ, wenn du mehr über fremde Eismonde erfahren willst.')),
    (LIFE, r'tageslicht|station|\bmensch|\btitan\b',
     ('Abonniere TAYVORIQ, wenn dich der Alltag auf anderen Welten interessiert.',
      'Abonniere TAYVORIQ für mehr über das Leben unter fremden Himmeln.')),
    (LIFE, r'leben|bewohnbar|biosignatur|mikrob|organism|außerird',
     ('Abonniere TAYVORIQ, wenn dich die Suche nach Leben im All interessiert.',
      'Abonniere TAYVORIQ für mehr über die Bedingungen auf anderen Welten.')),
    (WORLDS, r'mond|\bio\b|phobos|\bpan\b|ringe?\b',
     ('Abonniere TAYVORIQ für mehr Geschichten über die Monde und Ringe unserer Planeten.',
      'Abonniere TAYVORIQ, wenn dich die Monde und Ringe anderer Planeten faszinieren.')),
    (WORLDS, r'venus|hitze|atmosphäre|regen|sturm|stürme',
     ('Abonniere TAYVORIQ für mehr über das Wetter auf anderen Planeten.',
      'Abonniere TAYVORIQ, wenn dich die Atmosphären anderer Planeten interessieren.')),
    (WORLDS, r'merkur|jupiter|mars|neptun|saturn|uranus|pluto|haumea|planet',
     ('Abonniere TAYVORIQ, wenn du mehr über ungewöhnliche Planeten erfahren willst.',
      'Abonniere TAYVORIQ für mehr Geschichten über Planeten und Zwergplaneten.')),
    (WORLDS, r'.', ('Abonniere TAYVORIQ für mehr Antworten auf deine Fragen zum Weltall.',
                     'Abonniere TAYVORIQ, wenn dich die Rätsel des Universums faszinieren.')),
)


def angle(title):
    return next((series, lines) for series, pattern, lines in ANGLES if re.search(pattern, title, re.I))


def series_brief(c, day, slot, prior):
    ctx = c['source_context']
    if (day < '2026-12-24' or c.get('category') != 'weltall' or c.get('trend_scope') != 'science_future'
            or c.get('sensitive_story') or c.get('open_loop_status') == 'HARD' or ctx.get('audience_cta_contract')):
        return c, {}
    series, lines = angle(c['title'])
    last = max((b for b in prior if b.get('source_context', {}).get('platform_production', {}).get('target') == 'youtube'),
               key=lambda b: b.get('requested_at',''), default={})
    index = date.fromisoformat(day).toordinal() + ('morning','midday','evening').index(slot)
    line = lines[sum(map(ord,c['title'])) % len(lines)]
    if last.get('retention',{}).get('cta_text') == line:
        line = next(s for s in lines if s != line)
    # The source body and follow_reason are immutable. Bind the new closing line before hashing.
    context = {**ctx, 'retention_v5': {**(ctx.get('retention_v5') or {}), 'cta_text':line}}
    return ({**c, 'cta_text':line, 'source_context':context},
            dict(space_series=series, planned_variant='AB'[index%2]))


def series_adjustment(title, history):
    """One mature window and one reading per Short. Smooth both sides with a common prior."""
    series = angle(title)[0]
    for h in (168,72):
        groups = [[0,0,0], [0,0,0]]
        seen = set()
        for row in history:
            m = row['metrics']
            views, gained = m.get('views'), m.get('followers_gained')
            if (row.get('source') != 'youtube_studio' or row.get('platform') != 'youtube'
                    or row.get('category') != 'weltall' or row.get('format') != 'short' or row['checkpoint'] != h
                    or type(views) is not int or type(gained) is not int or not 0 <= gained <= views or not views
                    or row['video_id'] in seen):
                continue
            label = row.get('space_series')
            if not label and str(row.get('title') or '').strip():
                label = angle(str(row['title']))[0]
            if label not in (LIFE,VIEW,WORLDS):
                continue
            seen.add(row['video_id'])
            g = groups[int(label == series)]
            g[0] += 1
            g[1] += views
            g[2] += gained
        if all(n >= 3 and v >= 500 for n,v,_ in groups) and sum(g[2] for g in groups) >= 3:
            rate = sum(g[2] for g in groups) / sum(g[1] for g in groups)
            base, topic = [(g + rate*1000)/(v + 1000) for _,v,g in groups]
            return 4*(topic-base)/(topic+base)
    return 0
