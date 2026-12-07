"""Publish real local story phases through the existing private progress channel."""
from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from tayvoriq_story_profile import digest, validate_request

PHASES = {'PREFLIGHT':'preflight', 'VOICE_RUNNING':'voice', 'VOICE_REPAIR_RUNNING':'repair',
          'VOICE_COMPLETED':'voice', 'VISUALS_RUNNING':'visuals', 'RENDERED':'quality',
          'VOICE_TIMING_RUNNING':'repair',
          'VOICE_ROUTE_CHANGED':'voice', 'VISUAL_RUNNING':'visuals', 'RENDER_RUNNING':'render',
          'FINAL_AUDIO_AUDIT':'quality', 'QUALITY_PASSED':'quality'}


def envelope(request, row, controller, worker, now, events):
    plan = validate_request(request)
    phase = PHASES[row['stage']]
    scene = next((i+1 for i,s in enumerate(plan['scenes']) if s['id']==row.get('scene_id')), None)
    current = {'phase':phase, 'at':row['at'], 'status':'completed' if row['stage'] in {'VOICE_COMPLETED','QUALITY_PASSED'} else 'started'}
    if scene:
        current.update(scene=scene,total=len(plan['scenes']))
    if row['stage'] in {'VOICE_REPAIR_RUNNING','VOICE_TIMING_RUNNING'}:
        current['target']='voice'
    completed = ['script','scenes']
    if row['stage'] in {'VOICE_COMPLETED','VISUAL_RUNNING','VISUALS_RUNNING','RENDER_RUNNING','RENDERED','FINAL_AUDIO_AUDIT','QUALITY_PASSED'}:
        completed.append('voice')
    if row['stage'] in {'RENDERED','FINAL_AUDIO_AUDIT','QUALITY_PASSED'}:
        completed.extend(['visuals','captions','render'])
    if row['stage']=='QUALITY_PASSED':
        completed.append('quality')
    return {'schema':'tayvoriq-production-progress-v1', 'request_id':request['request_id'],
            'run_id':controller, 'run_attempt':1, 'worker_run_id':worker,
            'source_context_sha256':request['source_context_sha256'], 'production_profile':'story_explainer_v1',
            'updated_at':now, 'observed_at':now, 'current':current,
            'completed_phases':completed, 'events':events[-40:]}


def publish(path, data):
    url = 'https://api.github.com/repos/mojo72549-arch/shorts-agent-studio/contents/'+path
    headers = {'Authorization':'Bearer '+os.environ['GH_TOKEN'], 'Accept':'application/vnd.github+json',
               'Content-Type':'application/json', 'User-Agent':'tayvoriq-story-progress'}
    previous = None
    try:
        with urlopen(Request(url,headers=headers),timeout=15) as response:
            previous = json.load(response)
    except HTTPError as error:
        if error.code != 404:
            raise
    if previous:
        old = json.loads(base64.b64decode(previous['content']))
        assert all(old.get(k)==data[k] for k in ('request_id','run_id','worker_run_id','source_context_sha256')), 'STORY_PROGRESS_OWNER_CHANGED'
    body = {'branch':'main','message':'Observe the bound story production phase',
            'content':base64.b64encode(json.dumps(data,ensure_ascii=False).encode()).decode()}
    if previous:
        body['sha']=previous['sha']
    with urlopen(Request(url,headers=headers,data=json.dumps(body).encode(),method='PUT'),timeout=15) as response:
        json.load(response)


def failure_envelope(request, report, controller, worker, now):
    assert report.get('schema')=='tayvoriq-story-failure-v1'
    for key,value in {'request_id':request['request_id'],'source_context_sha256':request['source_context_sha256'],
                      'controller_run_id':controller,'worker_run_id':worker}.items():
        assert report.get(key)==value, 'STORY_FAILURE_OWNER_CHANGED'
    assert report.get('quality_passed') is False and report.get('quality_gates_weakened') is False
    row=report.get('last_observed_phase') or {'stage':'PREFLIGHT','at':report['checked_at']}
    assert row.get('stage') in PHASES
    result=envelope(request,row,controller,worker,now,[])
    result['current'].update(status='failed',failure_code=report['failure_code'])
    result['events'].append({'phase':result['current']['phase'],'state':'FAILED','at':report['checked_at']})
    return result


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--request',type=Path,required=True)
    p.add_argument('--controller',type=int,required=True)
    p.add_argument('--worker',type=int,required=True)
    p.add_argument('--failure-report',type=Path)
    a=p.parse_args()
    request=json.loads(a.request.read_text())
    validate_request(request)
    if a.failure_report:
        report=json.loads(a.failure_report.read_text())
        now=datetime.now(timezone.utc).isoformat()
        publish(f'run-status/live/{a.controller}-1.json',failure_envelope(request,report,a.controller,a.worker,now))
        return
    cache=Path('/var/cache/tayvoriq/story')/digest([request['request_id'],request['source_context_sha256']])/'progress.json'
    started=datetime.now(timezone.utc).isoformat()
    last=None
    events=[]
    for poll in range(240):
        try:
            row=json.loads(cache.read_text())
            if row['at']>=started and row.get('profile')=='story_explainer_v1' and row['stage'] in PHASES:
                if row!=last:
                    last=row
                    events.append({'phase':PHASES[row['stage']],'at':row['at'],'state':row['stage']})
                now=datetime.now(timezone.utc).isoformat()
                publish(f'run-status/live/{a.controller}-1.json',envelope(request,row,a.controller,a.worker,now,events))
        except (OSError,ValueError,KeyError,AssertionError):
            print('STORY_PROGRESS_CHANNEL_AWAITING_CONFIRMATION',flush=True)
        time.sleep(20)


if __name__=='__main__':
    main()
