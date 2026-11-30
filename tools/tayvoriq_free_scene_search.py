"""Find existing free stock videos. Never starts a paid generation or voice request."""
import base64
from datetime import datetime,timezone
import json
import os
import re
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request,urlopen

QUERIES={
 'frage':['man train station watch','train station clock'],
 'sonne':['sundial shadow','sunlight city timelapse'],
 'reisen':['steam train moving','steam locomotive station'],
 'fahrplan':['train timetable station','railway station clock'],
 'bahnzeit':['train conductor','pocket watch hand'],
 'grenzen':['europe map hand','map germany'],
 'gesetz':['antique book pages','old document hands'],
 'meridian':['globe rotating','earth globe'],
 'erklaerung':['steam train departure','train conductor platform'],
 'heute':['passenger train station platform','train departure board'],
 'schluss':['train leaving station','man railway station']}


def get(url,headers):
    headers={**headers,'User-Agent':'TAYVORIQ/1.0 free-stock-video-client','Accept':'application/json'}
    with urlopen(Request(url,headers=headers),timeout=20) as response:
        return json.load(response),dict(response.headers)


def save(report):
    url='https://api.github.com/repos/'+os.environ['GITHUB_REPOSITORY']+'/contents/.automation/free-scene-search/'+str(report['source_run_id'])+'.json'
    headers={'Authorization':'Bearer '+os.environ['GH_TOKEN'],'Accept':'application/vnd.github+json','Content-Type':'application/json'}
    payload=dict(branch='main',message='Record free Pexels scene search '+report['state'],
        content=base64.b64encode(json.dumps(report,ensure_ascii=False).encode()).decode())
    try:payload['sha']=get(url,headers)[0]['sha']
    except HTTPError as error:
        if error.code!=404:raise
    with urlopen(Request(url,headers=headers,data=json.dumps(payload).encode(),method='PUT'),timeout=20) as response:json.load(response)


def public_video(url):
    assert url.startswith('https://www.pexels.com/video/'),'FREE_SCENE_SOURCE_INVALID'
    headers={'User-Agent':'TAYVORIQ/1.0 free-stock-video-client','Referer':'https://www.pexels.com/'}
    with urlopen(Request(url,headers=headers),timeout=25) as response:html=response.read(5_000_000).decode()
    match=re.search(r'<script[^>]+id="__NEXT_DATA__"[^>]*>(.*?)</script>',html,re.S)
    video=json.loads(match[1])['props']['pageProps']['medium']['attributes']
    files=[f for f in video['video']['video_files'] if f.get('file_type')=='video/mp4' and min(f['width'],f['height'])>=720]
    chosen=min(files,key=lambda f:abs(max(f['width'],f['height'])-1920))
    assert chosen['link'].startswith('https://videos.pexels.com/'),'FREE_SCENE_FILE_INVALID'
    user=video.get('user') or {}
    return dict(id=video['id'],url=url,preview=video['video']['thumbnail']['medium'],duration=video['duration'],
        creator=' '.join(user.get(k,'') or '' for k in ('first_name','last_name')).strip(),
        retrieval='public_pexels_download',license=video['license'],license_url='https://www.pexels.com/license/',
        additional_cost_eur=0,file=dict(url=chosen['link'],width=chosen['width'],height=chosen['height']))


def search(request,key):
    catalog_path=Path('config/free-stock')/(request['source_context']['story_plan']['episode_id']+'.json')
    catalog=json.loads(catalog_path.read_text()) if catalog_path.is_file() else {}
    api_available=bool(key)
    assert set(QUERIES)=={s['id'] for s in request['source_context']['story_plan']['scenes']},'FREE_SCENE_PLAN_CHANGED'
    report=dict(schema='tayvoriq-free-scene-search-v1',request_id=request['request_id'],
        source_context_sha256=request['source_context_sha256'],source_run_id=request['golden_path_run_id'],
        search_run_id=int(os.environ['GITHUB_RUN_ID']),implementation_sha=os.environ['GITHUB_SHA'],
        provider='pexels',additional_cost_budget_eur=0,paid_generation_started=False,
        state='SEARCHING',started_at=datetime.now(timezone.utc).isoformat(),scenes=[])
    save(report)
    try:
        for scene in request['source_context']['story_plan']['scenes']:
            candidates={}
            for query in QUERIES[scene['id']]:
                if not api_available:break
                try:
                    result,headers=get('https://api.pexels.com/v1/videos/search?'+urlencode(dict(query=query,per_page=8)),{'Authorization':key})
                except HTTPError as error:
                    if error.code not in {401,403,429}:raise
                    report['api_failure_code']='PEXELS_HTTP_'+str(error.code)
                    api_available=False
                    break
                for video in result.get('videos',[]):
                    files=[f for f in video.get('video_files',[]) if f.get('file_type')=='video/mp4'
                        and min(f.get('width',0),f.get('height',0))>=720]
                    if not files:continue
                    file=min(files,key=lambda f:f['width']*f['height'])
                    candidates[str(video['id'])]=dict(id=video['id'],url=video['url'],preview=video.get('image'),
                        duration=video['duration'],creator=video.get('user',{}).get('name'),query=query,
                        file=dict(url=file['link'],width=file['width'],height=file['height']))
                report['rate_remaining']=headers.get('X-Ratelimit-Remaining') or headers.get('X-RateLimit-Remaining')
            if not candidates:
                for url in catalog.get('scenes',{}).get(scene['id'],[]):
                    video=public_video(url);candidates[str(video['id'])]=video
            report['scenes'].append(dict(scene_id=scene['id'],spoken=scene['spoken'],caption=scene['caption'],candidates=list(candidates.values())))
            print(json.dumps(dict(scene_id=scene['id'],candidates=len(candidates))),flush=True)
        report['state']='CANDIDATES_READY' if all(s['candidates'] for s in report['scenes']) else 'MISSING_SCENE_MATERIAL'
    except Exception as error:
        report['state']='FAILED';report['failure_code']='PEXELS_HTTP_'+str(error.code) if isinstance(error,HTTPError) else 'FREE_SCENE_SEARCH_FAILED'
        if isinstance(error,HTTPError):
            text=error.read(10000).decode(errors='replace').lower()
            report['provider_error_kind']=next((label for phrase,label in [('cloudflare','PROVIDER_EDGE_DENIAL'),
                ('invalid api','API_CREDENTIAL_REJECTED'),('unauthorized','API_CREDENTIAL_REJECTED'),
                ('rate limit','PROVIDER_RATE_LIMIT')] if phrase in text),'UNCLASSIFIED_PROVIDER_DENIAL')
    report['completed_at']=datetime.now(timezone.utc).isoformat();save(report)
    print(json.dumps({k:report[k] for k in ('state','search_run_id','additional_cost_budget_eur')}),flush=True)


if __name__=='__main__':
    request=json.loads(Path(os.environ['SOURCE_REQUEST_PATH']).read_text())
    search(request,os.environ.get('PEXELS_API_KEY',''))

