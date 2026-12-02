"""Read-only public YouTube statistics for already verified archive videos.

No upload, private analytics, guessed metrics, or automatic ranking changes.
Raw public API snapshots expire after 30 days.
"""
import argparse
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import re
from statistics import median
from urllib.parse import urlencode
from urllib.request import urlopen

SCHEMA='tayvoriq-public-performance-v1'
OUT='state/tayvoriq-public-performance.json'
WINDOWS=(24,72,168)
TOLERANCE=4

def read(path):
    try:
        data=json.loads(path.read_text())
        return data if isinstance(data,dict) else {}
    except (OSError,ValueError):
        return {}

def timestamp(value):
    try:
        result=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        return result if result.tzinfo else None
    except (ValueError,TypeError):
        return None

def count(value):
    return int(value) if re.fullmatch(r'[0-9]+',str(value or '')) else (0 if value==0 and type(value) is int else None)

def archived_videos(archive):
    result={}
    if archive.get('schema')!='tayvoriq-video-archive-v1' or not isinstance(archive.get('records'),list):
        return result
    for r in archive['records']:
        if r.get('kind')=='rejected_version':
            continue
        yt=(r.get('platforms') or {}).get('youtube') or {}
        match=re.fullmatch(r'https://www\.youtube\.com/(?:shorts/|watch\?v=)([\w-]{11})',str(yt.get('url') or ''))
        if yt.get('status')!='PUBLISHED' or not match or (yt.get('video_id') and yt['video_id']!=match[1]):
            continue
        video_id=match[1]
        plan=(r.get('source_context') or {}).get('story_plan') or {}
        result.setdefault(video_id,{'review_id':r.get('review_id'),'request_id':r.get('request_id'),
            'format':'story' if plan else 'other','title':r.get('topic') or video_id})
    return result

def fetch_videos(ids,key):
    url='https://www.googleapis.com/youtube/v3/videos?'+urlencode({
        'part':'snippet,statistics,status','id':','.join(ids),'key':key,
        'fields':'items(id,snippet(publishedAt),status(privacyStatus),statistics(viewCount,likeCount,commentCount))'})
    # Exceptions are classified by caller, never printed (URLs contain API key).
    with urlopen(url,timeout=20) as response:
        payload=json.load(response)
    if not isinstance(payload.get('items'),list):
        raise ValueError('YOUTUBE_RESPONSE_INVALID')
    return payload['items']

def observation(item,now):
    if (item.get('status') or {}).get('privacyStatus')!='public':
        return None
    stats=item.get('statistics') or {}
    published=timestamp((item.get('snippet') or {}).get('publishedAt'))
    if published is None or published>now:
        return None
    return {'observed_at':now.isoformat(),'published_at':published.isoformat(),
        'age_hours':round((now-published).total_seconds()/3600,3),
        'metrics':{'views':count(stats.get('viewCount')),'likes':count(stats.get('likeCount')),
                   'comments':count(stats.get('commentCount')),
                   'engaged_views':None,'average_view_duration_seconds':None,'completion_rate':None,
                   'subscribers_gained':None}}

def summarize(records):
    result={}
    for hours in WINDOWS:
        groups={}
        for value in records.values():
            obs=(value.get('checkpoints') or {}).get(str(hours)) or {}
            views=(obs.get('metrics') or {}).get('views')
            if type(views) is int:
                groups.setdefault(value['format'],[]).append(views)
        result[str(hours)]={name:{'n':len(values),'median_views':median(values)} for name,values in groups.items()}
    return result

def collect(archive,previous,key,*,now=None,fetcher=fetch_videos):
    now=now or datetime.now(timezone.utc)
    ids=archived_videos(archive)
    prior=previous.get('records',{}) if previous.get('schema')==SCHEMA else {}
    records={}
    def recent(obs):
        t=timestamp((obs or {}).get('observed_at'))
        return t is not None and now-t<timedelta(days=30) and t<=now
    for vid,meta in ids.items():
        old=prior.get(vid,{})
        latest=old.get('latest')
        checkpoints={h:o for h,o in (old.get('checkpoints') or {}).items() if recent(o)}
        if recent(latest) or checkpoints:
            records[vid]={**meta,'latest':latest if recent(latest) else None,'checkpoints':checkpoints}
    status='READY'
    received=set()
    if archive.get('schema')!='tayvoriq-video-archive-v1' or not isinstance(archive.get('records'),list):
        status='ARCHIVE_UNAVAILABLE'
    elif not key:
        status='API_KEY_REQUIRED'
    elif not ids:
        status='NO_VERIFIED_VIDEOS'
    else:
        all_ids=list(ids)
        for start in range(0,len(all_ids),50):
            batch=all_ids[start:start+50]
            try:
                items=fetcher(batch,key)
            except Exception:
                continue
            for item in items:
                vid=item.get('id')
                if vid not in batch or vid in received:
                    continue
                obs=observation(item,now)
                if obs is None or obs['metrics']['views'] is None:
                    continue
                received.add(vid)
                row=records.setdefault(vid,{**ids[vid],'checkpoints':{}})
                row['latest']=obs
                for hours in WINDOWS:
                    age=obs['age_hours']
                    if hours<=age<=hours+TOLERANCE:
                        existing=row['checkpoints'].get(str(hours))
                        if existing is None or age<existing['age_hours']:
                            row['checkpoints'][str(hours)]=obs
        status='READY' if len(received)==len(ids) else 'PARTIAL' if received else 'UNAVAILABLE'
    return {'schema':SCHEMA,'source':'YouTube Data API videos.list (public statistics)',
        'status':status,'checked_at':now.isoformat(),'verified_video_count':len(ids),'fresh_video_count':len(received),
        'records':records,'matched_windows':summarize(records),'checkpoint_tolerance_hours':TOLERANCE,
        'learning':{'status':'OBSERVATION_ONLY','minimum_review_sample':20,'auto_ranking_changes':False,
        'note':'Raw public views are not engaged views. Different publication ages and platforms must not be mixed. TikTok and retention require verified separate access.'}}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=Path('.'))
    args=parser.parse_args()
    target=args.root/OUT
    result=collect(read(args.root/'state/tayvoriq-video-archive.json'),read(target),os.environ.get('YOUTUBE_API_KEY','').strip())
    target.parent.mkdir(parents=True,exist_ok=True)
    target.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({k:result[k] for k in ('status','verified_video_count','fresh_video_count')}))

if __name__=='__main__':
    main()
