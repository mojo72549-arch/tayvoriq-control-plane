"""Prepare the platform copy carried by the exact review and publishing artifact."""

import re
from html import escape


GENERIC = {'shorts', 'fyp', 'viral', 'trending', 'trendjagd', 'foryou', 'regional', 'national', 'international', 'story'}
WORD = r'[^\W_]+'
HASHTAG = re.compile(r'(?<!\w)#[\w]+')


def unique(values):
    seen = set()
    for value in values:
        value = ' '.join(value.split()).strip('# ,:–—-')
        key = value.casefold()
        if value and key not in seen and key not in GENERIC:
            seen.add(key)
            yield value


def remove_hashtags(text):
    return HASHTAG.sub('', text).strip()


def hashtags_for(terms, count):
    words = unique([''.join(re.findall(WORD, term)) for term in unique(terms)])
    return ['#' + word for word in words if 1 < len(word) <= 44 and word.casefold() != 'tayvoriq'][:count]


def platform_metadata(job, request):
    variants = job['variants']
    package = job['text_package']
    youtube = variants['youtube_shorts']['text_package']['youtube_metadata']
    tiktok = variants['tiktok']['text_package']['tiktok_metadata']
    topic = request['topic'].strip()
    title = youtube.get('title', '').strip()
    original_description = youtube.get('description', '').strip()
    caption = remove_hashtags(tiktok.get('caption', '')).strip()
    if not all((topic, title, original_description, caption)):
        raise ValueError('PLATFORM_METADATA_INCOMPLETE')

    plan = (request.get('source_context') or {}).get('story_plan') or {}
    subject, *subtitle = re.split(r'\s*[–—:]\s*', topic, maxsplit=1)
    subject = re.sub(r'^(?:Der|Die|Das) ', '', subject)
    season = plan.get('season_name', '')
    if season == 'Täuschungen im Zweiten Weltkrieg':
        season = 'Zweiter Weltkrieg'
    category = request.get('category') or ''
    if '_' in category:
        category = ''
    keywords = [subject, season]

    summary = ''
    if plan.get('episode_id') == 'geisterarmee':
        keywords += ['Ghost Army', 'Panzerattrappen', 'Rheinübergang 1945', 'Militärgeschichte']
        summary = ('Die US-Geisterarmee täuschte im Zweiten Weltkrieg mit Panzerattrappen, '
                   'Motorengeräuschen und gefälschtem Funkverkehr Truppenbewegungen vor.')
    elif plan.get('claims'):
        if not plan.get('platform_description'):
            summary = f"{subject}: {plan['claims'][0]['text']}"
        keywords += plan.get('search_terms', [])
    keywords += subtitle

    youtube_terms = list(unique([*keywords, *(youtube.get('tags') or []), *(youtube.get('hashtags') or []), category, 'TAYVORIQ']))
    # The existing uploader uses at most 15 tags of at most 30 characters each.
    tags = list(unique([term[:30] for term in youtube_terms]))[:12]
    description_lines = original_description.splitlines()
    while description_lines and re.fullmatch(r'(?:\s*#[\w]+\s*)+', description_lines[-1]):
        description_lines.pop()
    description_body = '\n'.join(description_lines).strip()
    if summary and not description_body.startswith(summary + '\n\n') and description_body != summary:
        description_body = '\n\n'.join(filter(None, [summary, description_body]))
    series = ''
    if plan.get('series_name') and type(plan.get('episode_number')) is int:
        series = f"TAYVORIQ · {plan['series_name']} · Folge {plan['episode_number']}"
        if series not in description_body:
            description_body += '\n\n' + series
    youtube_hashtags = ['#shorts', *hashtags_for(keywords, 2)]
    description = description_body + '\n\n' + ' '.join(youtube_hashtags)

    tiktok_terms = [*(plan.get('tiktok_hashtags') or []), *keywords,
                    *(tiktok.get('hashtags') or []), *HASHTAG.findall(tiktok['caption']), category]
    hashtags = hashtags_for(tiktok_terms, 4)
    hashtags.append('#TAYVORIQ')
    caption_body = summary or caption
    if (plan.get("episode_id") == "stuttgart-dreischienengleis"
            and plan.get("format") == "stuttgart_documentary_short_v1"):
        run_id = str(job["github_run_id"])
        if not re.fullmatch(r"[1-9][0-9]{0,19}", run_id):
            raise ValueError("STUTTGART_METADATA_REVIEW_ID_INVALID")
        credits = ("Rathaus – Ubahnverleih (CC0 1.0). Olgaeck 1991 – Smiley.toerist. "
                   "Budapester Platz 2018 – Joma2411 (Olgaeck und Budapester Platz unter CC BY-SA 4.0). "
                   "Bildnachweise und Lizenzen\n"
                   "https://mojo72549-arch.github.io/mind-reset-daily/tayvoriq/runs/" + run_id + "/")
        caption_body = plan["platform_description"] + "\n\n" + credits
    caption = f"{caption_body}\n\n{series}\n\n{' '.join(hashtags)}" if series else f"{caption_body} {' '.join(hashtags)}"
    if len(title) > 100 or len(description.encode('utf-8')) > 5000 or len(caption.encode('utf-16-le')) // 2 > 900:
        raise ValueError('PLATFORM_METADATA_TOO_LONG')

    youtube = {**youtube, 'title': title, 'description': description, 'tags': tags, 'hashtags': youtube_hashtags}
    tiktok = {**tiktok, 'caption': caption, 'hashtags': hashtags}
    package.update(youtube_metadata=youtube, tiktok_metadata=tiktok)
    variants['youtube_shorts']['text_package']['youtube_metadata'] = youtube
    variants['tiktok']['text_package']['tiktok_metadata'] = tiktok
    return {'youtube': youtube, 'tiktok': tiktok}


def metadata_page(metadata):
    youtube, tiktok = metadata['youtube'], metadata['tiktok']
    return ('<!doctype html><html lang="de"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>TAYVORIQ · Veröffentlichungstexte</title>'
            '<style>body{font:1rem/1.6 system-ui;max-width:45rem;margin:auto;padding:1.5rem}'
            'pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit}</style>'
            '<p><a href="./">Zum Video</a></p><h1>Veröffentlichungstexte</h1>'
            '<h2>YouTube</h2><p><a href="short_youtube.mp4">YouTube-Fassung ansehen</a></p>'
            '<p><strong>' + escape(youtube['title']) + '</strong></p>'
            '<h3>Beschreibung</h3><pre>' + escape(youtube['description']) + '</pre>'
            '<h3>Tags</h3><p>' + escape(', '.join(youtube['tags'])) + '</p>'
            '<h2>TikTok</h2><p><a href="short_tiktok.mp4">TikTok-Fassung ansehen</a></p>'
            '<h3>Beschreibung mit Hashtags</h3><pre>' + escape(tiktok['caption']) + '</pre>')
