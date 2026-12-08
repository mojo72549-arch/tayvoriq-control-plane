"""Admit only the exact authorized documentary after its private quality proof."""
from copy import deepcopy
from datetime import datetime,timezone
import base64,hashlib,json,os,re,urllib.request,urllib.error

def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

def approved_plan(payload,command):
    assert payload['schema']=='tayvoriq-documentary-admission-v1'
    assert payload['run_id']==command['run_id'] and payload['head_sha']==command['head_sha']
    assert payload['quality_gates_weakened'] is False
    plan=deepcopy(payload['plan']);receipt=payload['receipt']
    assert plan['episode_id']==command['episode_id'] and 'production_route' not in plan
    assert re.fullmatch('[a-z0-9-]{3,60}',plan['episode_id']) and re.fullmatch('[a-z0-9-]{8,64}',command['action_id'])
    assert hashlib.sha256(' '.join(s['spoken'] for s in plan['scenes']).encode()).hexdigest()==command['script_sha256']
    assert {a['id']:a['original_sha1'] for a in plan['assets']}==command['original_images_sha1']
    assert receipt['plan_sha256']==digest(plan) and receipt['tested_sha']==command['head_sha']
    assert receipt['run_id']==command['run_id'] and receipt['state']=='LICENSED_DOCUMENTARY_SHORT_VERIFIED'
    assert receipt['quality_gates_weakened'] is False and receipt['postmux_verified'] is True
    assert receipt['verified_visual_scenes']==len(plan['scenes']) and type(receipt['artifact_id']) is int
    assert plan['production_assets']['artifact_run_id']==command['run_id']
    assert set(payload['media_hashes'])=={'youtube_shorts','tiktok'}
    assert all(re.fullmatch('[a-f0-9]{64}',sha) for sha in payload['media_hashes'].values())
    plan['production_route']=dict(schema='tayvoriq-licensed-documentary-short-v1',state=receipt['state'],
        implementation_sha=command['head_sha'],verification_run_id=command['run_id'],additional_cost_budget_eur=0,
        contract_tests_passed=True,ffmpeg_smoke_passed=True,verification_receipt=receipt,
        original_images_reviewed=True,final_export_check='PRIVATE_FULL_QUALITY_GATE')
    return plan

def admit(payload,command,api):
    plan=approved_plan(payload,command)
    repository=os.environ['GITHUB_REPOSITORY'];token=os.environ['GITHUB_TOKEN']
    pointer=api(repository,'contents/.github/state/tayvoriq-active-production-request.json',token)
    current=json.loads(base64.b64decode(pointer['content']))
    rid='story-'+command['action_id']
    available=current['state']=='IDLE' or current.get('request_id')==rid
    if not available and current.get('state')=='COMPLETED':
        from tayvoriq_ready_portfolio import published_current
        previous=current.get('golden_path_run_id')
        try:
            decision=api(repository,f'contents/.automation/tayvoriq-artifact-decisions/{previous}.json',token)
            publication=api(repository,f'contents/.automation/tayvoriq-publications/{previous}.json',token)
            available=published_current(current,json.loads(base64.b64decode(decision['content'])),
                json.loads(base64.b64decode(publication['content'])))
        except urllib.error.HTTPError as error:
            if error.code!=404:raise
    assert available,'CURRENT_PRODUCTION_MUST_FINISH_FIRST'
    path='contents/config/story-episodes/'+plan['episode_id']+'.json'
    try:
        old=api(repository,path+'?ref=main',token)
        assert json.loads(base64.b64decode(old['content']))==plan,'EXISTING_EPISODE_CHANGED'
    except urllib.error.HTTPError as error:
        if error.code!=404:raise
        api(repository,path,token,dict(branch='main',message='Admit verified documentary '+plan['episode_id'],
            content=base64.b64encode((json.dumps(plan,ensure_ascii=False,indent=2)+'\n').encode()).decode()))
    dispatch=dict(ref='main',inputs=dict(episode_id=plan['episode_id'],action_id=command['action_id'],requested_via='chat_direct_user_authorization'))
    request=urllib.request.Request('https://api.github.com/repos/'+repository+'/actions/workflows/tayvoriq-story-start.yml/dispatches',
        data=json.dumps(dispatch).encode(),method='POST',headers={'Authorization':'Bearer '+token,
            'Accept':'application/vnd.github+json','Content-Type':'application/json'})
    with urllib.request.urlopen(request,timeout=30) as response:assert response.status==204
