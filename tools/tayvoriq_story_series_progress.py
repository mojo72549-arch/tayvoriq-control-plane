"""Verify the requested series episode against current durable publication evidence."""
from pathlib import Path
import json
import re
from tayvoriq_video_archive import build

def published_episode(record, season, episode):
    plan = (record.get('source_context') or {}).get('story_plan') or {}
    yt = (record.get('platforms') or {}).get('youtube') or {}
    match = re.fullmatch(r'https://www\.youtube\.com/(?:shorts/|watch\?v=)([\w-]{11})', str(yt.get('url') or ''))
    return (record.get('kind') != 'rejected_version' and bool(record.get('request_id'))
            and yt.get('status') == 'PUBLISHED' and match is not None
            and (not yt.get('video_id') or yt['video_id'] == match.group(1))
            and all(plan.get(k) == season.get(k) for k in ('series_id','season_id'))
            and all(plan.get(k) == episode.get(k) for k in ('episode_id','episode_number')))

def next_episode(season, archive):
    if archive.get('schema') != 'tayvoriq-video-archive-v1' or not isinstance(archive.get('records'),list):
        raise ValueError('STORY_ARCHIVE_UNAVAILABLE')
    for episode in sorted(season['episodes'],key=lambda item:item['episode_number']):
        if not any(published_episode(r,season,episode) for r in archive['records']):
            return episode
    return None

def require_next_story(plan, root=Path('.')):
    series = plan.get('series_id')
    if not series:
        return
    if not re.fullmatch(r'[a-z0-9-]{3,60}',series):
        raise ValueError('STORY_SERIES_ID_INVALID')
    # Rebuild from current receipts as well as persisted archive so a lagging
    # archive workflow cannot authorize a duplicate after a successful upload.
    season = json.loads((root/'config/story-series'/f'{series}.json').read_text())
    if season.get('series_id') != series or season.get('season_id') != plan.get('season_id'):
        raise ValueError('STORY_SERIES_LINEAGE_CHANGED')
    wanted = next_episode(season,build(root))
    if wanted is None or any(wanted.get(k)!=plan.get(k) for k in ('episode_id','episode_number')):
        raise ValueError('STORY_EPISODE_NOT_NEXT_OR_ALREADY_PUBLISHED')
