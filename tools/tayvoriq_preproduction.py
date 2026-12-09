"""Observe explicitly ordered preparations, admit their checked masters, and park stock."""
import base64
from datetime import datetime, timezone
import json
import os
import time
import urllib.request
import urllib.error

from tayvoriq_preparation_admission import admit

CONTROL = 'mojo72549-arch/tayvoriq-control-plane'
STUDIO = 'mojo72549-arch/shorts-agent-studio'
QUEUE = 'state/tayvoriq-preproduction.json'
TERMINAL_STATES = {'STOCKED', 'BLOCKED', 'STOPPED'}


def api(repository, path, token, body=None):
    request = urllib.request.Request('https://api.github.com/repos/'+repository+'/'+path,
        data=None if body is None else json.dumps(body).encode(), method='GET' if body is None else 'PUT',
        headers={'Authorization':'Bearer '+token,'Accept':'application/vnd.github+json','Content-Type':'application/json'})
    with urllib.request.urlopen(request,timeout=30) as response:
        return json.load(response)


def read(repository, path, token):
    try:
        file=api(repository,'contents/'+path+'?ref=main',token)
        return dict(sha=file['sha'],data=json.loads(base64.b64decode(file['content'])))
    except urllib.error.HTTPError as error:
        if error.code!=404:raise
        return None


def dispatch(command):
    request=urllib.request.Request('https://api.github.com/repos/'+CONTROL+'/dispatches',
        data=json.dumps(dict(event_type='tayvoriq_ready_portfolio',client_payload=command)).encode(),method='POST',
        headers={'Authorization':'Bearer '+os.environ['GITHUB_TOKEN'],'Accept':'application/vnd.github+json','Content-Type':'application/json'})
    with urllib.request.urlopen(request,timeout=30) as response:
        assert response.status==204,'PORTFOLIO_PARK_NOT_ACCEPTED'


def advance(row, allow_admission=True):
    public=os.environ['GITHUB_TOKEN'];private=os.environ['STUDIO_TOKEN']
    request=read(CONTROL,'requests/'+row['request_id']+'.json',public)
    if request:
        request=request['data'];completion=request.get('production_completion') or {}
        if completion.get('state')=='REVIEW_READY' and completion.get('quality_gates_weakened') is False:
            run=completion['golden_path_run_id']
            inventory=read(CONTROL,'state/tayvoriq-ready-portfolio.json',public)
            stock=next((v for v in (inventory or {}).get('data',{}).get('videos',[])
                if v['run_id']==run and v['request_id']==row['request_id']),None)
            row['review_run_id']=run
            if stock:
                assert stock['publish_allowed'] is False
                row.update(state='STOCKED',detail='Geprüftes Video liegt im Portfolio und wartet auf deinen Abruf.')
            else:
                binding=read(CONTROL,f'.automation/tayvoriq-artifact-decisions/{run}.json',public)
                bound=(binding or {}).get('data',{})
                if (bound.get('state')!='PENDING' or bound.get('request_id')!=row['request_id']
                        or str(bound.get('review_id'))!=str(run)):
                    row.update(state='PRODUCTION_RUNNING',detail='Der Freigabedatensatz wird noch gebunden. Erst danach wird die Fassung geparkt.')
                    return
                now=datetime.now(timezone.utc)
                previous=row.get('park_requested_at')
                if (row.get('state')=='PARK_REQUESTED' and previous
                        and (now-datetime.fromisoformat(previous)).total_seconds()<90):return
                if row.get('park_attempts',0)>=3:
                    row.update(state='BLOCKED',detail='Die Portfolio-Ablage wurde noch nicht bestätigt. Geprüfte Fassung und Freigabebindung bleiben erhalten.')
                    return
                dispatch(dict(id='preproduction-park-'+row['action_id'],operation='park',
                    request_id=row['request_id'],run_id=run,portfolio='TAYVORIQ · Videovorrat',actor='authorized_preproduction'))
                row.update(state='PARK_REQUESTED',detail='Geprüfte Fassung wird im Portfolio abgelegt.',
                    park_requested_at=now.isoformat(),park_attempts=row.get('park_attempts',0)+1)
        else:
            row.update(state='PRODUCTION_RUNNING',detail='Geprüfter Master wird an den kanonischen Review gebunden.')
        return
    observed=read(STUDIO,'state/tayvoriq-documentary-preparation/'+row['episode_id']+'.json',private)
    if observed and observed['data'].get('run_id')==row['run_id'] and observed['data'].get('head_sha')==row['head_sha']:
        value=observed['data']
        assert value['run_id']==row['run_id'] and value['head_sha']==row['head_sha'],'PREPARATION_CHANGED'
        assert value['brief_sha256']==row['brief_sha256'],'BRIEF_CHANGED'
        row.update(state=value['state'],detail=value['detail'])
        if value['state']=='STOPPED':
            row['state']='BLOCKED'
            return
    ready=read(STUDIO,'state/tayvoriq-short-ready/'+str(row['run_id'])+'.json',private)
    if ready:
        if not allow_admission:
            row.update(state='WAITING_FOR_CURRENT',detail='Master geprüft. Die vorherige Vorproduktion wird zuerst ins Portfolio gelegt.')
            return
        try:
            admit(ready['data'],row,api)
            row.update(state='ADMITTED',detail='Geprüfter Master für den Videovorrat übernommen. Review wird gebunden.')
        except AssertionError as error:
            if str(error)!='CURRENT_PRODUCTION_MUST_FINISH_FIRST':raise
            row.update(state='WAITING_FOR_CURRENT',detail='Master geprüft. Der aktuelle kanonische Auftrag wird zuerst abgeschlossen.')


def main():
    token=os.environ['GITHUB_TOKEN']
    for tick in range(160):
        file=read(CONTROL,QUEUE,token)
        assert file and file['data']['schema']=='tayvoriq-preproduction-v1'
        before=json.dumps(file['data'],sort_keys=True)
        backlog=read(CONTROL,'state/tayvoriq-portfolio-backlog.json',token)
        filed_requests={
            item['request_id']
            for batch in (backlog or {}).get('data',{}).get('batches',[])
            for item in batch.get('items',[])
            if item.get('placement')=='VIDEOVORRAT' and item.get('state')=='CUT_READY' and item.get('request_id')
        }
        # Refresh both phase receipts; admit only one canonical review at a time.
        occupied=False
        for row in file['data']['items']:
            if row['request_id'] in filed_requests and row['state'] not in TERMINAL_STATES:
                row.update(state='STOPPED',detail='Die vorhandene Schnittfassung wurde im Videovorrat abgelegt.',publication_authorized=False)
            if row['state'] in TERMINAL_STATES:continue
            try:advance(row,not occupied)
            except (urllib.error.HTTPError,TimeoutError) as error:
                print('Will reconcile exact preproduction state:',type(error).__name__,flush=True)
            occupied=occupied or row['state'] in {'ADMITTED','PRODUCTION_RUNNING','PARK_REQUESTED','WAITING_FOR_CURRENT'}
        if json.dumps(file['data'],sort_keys=True)!=before or tick%4==0:
            file['data']['checked_at']=datetime.now(timezone.utc).isoformat()
            try:
                api(CONTROL,'contents/'+QUEUE,token,dict(branch='main',sha=file['sha'],
                    message='Observe authorized preproduction and park verified video stock',
                    content=base64.b64encode((json.dumps(file['data'],ensure_ascii=False,indent=2)+'\n').encode()).decode()))
            except urllib.error.HTTPError as error:
                if error.code!=409:raise
                print('Queue changed concurrently; reload exact bindings before reconciling.',flush=True)
                time.sleep(2)
                continue
        if all(r['state'] in TERMINAL_STATES for r in file['data']['items']):return
        time.sleep(20)
    raise RuntimeError('PREPRODUCTION_OBSERVATION_DEADLINE_REACHED')


if __name__=='__main__':main()
