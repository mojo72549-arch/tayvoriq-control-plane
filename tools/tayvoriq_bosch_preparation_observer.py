"""Mirror only the verified private Bosch worker's actual preparation phase."""
import base64,json,os,time,urllib.request
from pathlib import Path
repo='mojo72549-arch/shorts-agent-studio'
command=json.loads(Path('.github/run-now/tayvoriq-bosch-preparation-observer.json').read_text())

def api(repository,path,token,body=None):
    url='https://api.github.com/repos/'+repository+'/'+path
    data=None if body is None else json.dumps(body).encode()
    request=urllib.request.Request(url,data=data,method='GET' if body is None else 'PUT',headers={
        'Authorization':'Bearer '+token,'Accept':'application/vnd.github+json','Content-Type':'application/json'})
    with urllib.request.urlopen(request,timeout=25) as response:return json.load(response)

last=None
for poll in range(120):
    terminal=False
    try:
        item=api(repo,'contents/state/tayvoriq-bosch-preparation.json?ref=main',os.environ['STUDIO_TOKEN'])
        row=json.loads(base64.b64decode(item['content']))
        if row.get('run_id')!=command['run_id'] or row.get('head_sha')!=command['head_sha']:raise ValueError('Previous worker observation')
        terminal=row['state'] in ['VOICE_VERIFIED','MASTER_VERIFIED','STOPPED']
        if command.get('auto_admit') and row['state']=='MASTER_VERIFIED':
            terminal=False
            assert row['brief_sha256']==command['brief_sha256']
            ready=api(repo,f"contents/state/tayvoriq-short-ready/{command['run_id']}.json?ref=main",os.environ['STUDIO_TOKEN'])
            from tayvoriq_preparation_admission import admit
            admit(json.loads(base64.b64decode(ready['content'])),command,api)
            terminal=True
        row.update(phase_status='stopped' if row['state']=='STOPPED' else 'ready' if terminal else 'running',
            observer_run_id=int(os.environ['GITHUB_RUN_ID']),observed_at=time.time(),observation_verified=True,
            observation_source='PRIVATE_WORKER_PHASE_RECEIPT')
        fingerprint=json.dumps(row['state'])
        if fingerprint!=last or poll%4==0:
            path='contents/state/tayvoriq-bosch-preparation.json'
            token=os.environ['GITHUB_TOKEN']
            try:old=api(os.environ['GITHUB_REPOSITORY'],path,token)
            except urllib.error.HTTPError as error:
                if error.code!=404:raise
                old={}
            body=dict(branch='main',message='Observe verified Bosch preparation '+row['state'],
                content=base64.b64encode(json.dumps(row,ensure_ascii=False).encode()).decode())
            if old.get('sha'):body['sha']=old['sha']
            api(os.environ['GITHUB_REPOSITORY'],path,token,body)
            last=fingerprint
    except (ValueError,urllib.error.HTTPError):
        print('Waiting for this exact worker phase',flush=True)
    if terminal:break
    time.sleep(15)
else:raise RuntimeError('BOSCH_PREPARATION_OBSERVATION_TIMEOUT')
