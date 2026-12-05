"""Attach one already delivered Contabo review to the existing immutable approval protocol."""
import argparse
import hashlib
import json
import os
import re
import base64
import shutil
import time
from pathlib import Path
import requests
from tayvoriq_artifact_approval import FILES, verify_evidence
from tayvoriq_contabo_handoff import delivery_worker_receipt
from tayvoriq_platform_metadata import metadata_page, platform_metadata
from tayvoriq_review_bundle_seal import verify_seal
from tayvoriq_review_delivery_guard import review_owners

PAGES = 'mojo72549-arch/mind-reset-daily'
REVIEW_URL = 'https://mojo72549-arch.github.io/mind-reset-daily/tayvoriq/runs/'

def evidence_attempt(request, get_run):
    """Verify delivery while keeping the workflow evidence on the original review attempt."""
    receipt = request['production_completion']
    review_id = receipt['golden_path_run_id']
    review_run = get_run(review_id)
    delivery_id = receipt.get('delivery_run_id', review_id)
    delivery_run = review_run if review_id == delivery_id else get_run(delivery_id)
    if not (delivery_run.get('id') == delivery_id and delivery_run.get('status') == 'completed'
            and delivery_run.get('conclusion') == 'success'):
        raise ValueError('CONTABO_REVIEW_DELIVERY_RUN_UNVERIFIED')
    attempt = review_run.get('run_attempt')
    if review_run.get('id') != review_id or type(attempt) is not int or attempt < 1:
        raise ValueError('CONTABO_REVIEW_ATTEMPT_UNVERIFIED')
    return attempt


def pending(root,request,review_id,artifact_run_id,studio_sha,*,include_metadata=False,seal_verified=False):
    assert re.fullmatch(r'[a-f0-9]{40}',studio_sha), 'REVIEW_IMPLEMENTATION_INVALID'
    assert type(artifact_run_id) is int and artifact_run_id>0
    receipt=request['production_completion']
    assert request['execution_backend']=='contabo_private_runner'
    assert request['golden_path_run_id']==int(review_id)==receipt['golden_path_run_id']
    assert receipt['state']=='REVIEW_READY' and receipt['quality_gates_weakened'] is False
    assert type(receipt['telegram_message_id']) is int and receipt['telegram_message_id']>0
    job_path=root/'job.json';job=json.loads(job_path.read_text())
    owners=review_owners(request,review_id,seal_verified=seal_verified)
    assert str(job.get('github_run_id')) in owners, 'REVIEW_PROVENANCE_MISMATCH'
    normalized = str(job['github_run_id']) != str(review_id)
    if normalized:
        job['checkpoint_origin_run_id']=job['github_run_id'];job['github_run_id']=str(review_id)
    metadata = platform_metadata(job, request) if include_metadata else None
    if metadata:
        (root/'tiktok_caption.txt').write_text(metadata['tiktok']['caption']+'\n',encoding='utf-8')
    if normalized or metadata:
        job_path.write_text(json.dumps(job,ensure_ascii=False,indent=2)+'\n')
    hashes={name:hashlib.sha256((root/name).read_bytes()).hexdigest() for name in FILES}
    verify_evidence(root,hashes,str(review_id))
    decision = dict(schema='tayvoriq-artifact-approval',state='PENDING',review_id=str(review_id),
        request_id=request['request_id'],source_context_sha256=request['source_context_sha256'],
        telegram_message_id=receipt['telegram_message_id'],studio_sha=studio_sha,
        artifact_run_id=int(artifact_run_id),files_sha256=hashes)
    if metadata:
        decision['platform_metadata'] = metadata
    return decision


def verify_returned_seal(request, review_id):
    worker = request['contabo_handoff']['worker_run_id']
    receipt = json.loads(Path('returned-worker-receipt.json').read_text())
    delivery_worker_receipt(request, review_id, worker, receipt)
    return verify_seal(Path('returned'), request['request_id'], review_id, worker, receipt.get('media_seal_sha256'))


def verify_delivery(root, request, review_id, delivery):
    receipt = request['production_completion']
    worker = request['contabo_handoff']['worker_run_id']
    files = ('index.html', 'short_youtube.mp4', 'short_tiktok.mp4')
    if not (delivery.get('status') == 'DELIVERED' and delivery.get('controller_run_id') == review_id
            and delivery.get('worker_run_id') == worker and delivery.get('request_id') == request['request_id']
            and delivery.get('source_context_sha256') == request['source_context_sha256']
            and delivery.get('message_id') == receipt['telegram_message_id']
            and all(hashlib.sha256((root / name).read_bytes()).hexdigest() == delivery.get('files_sha256', {}).get(name)
                    for name in files)):
        raise ValueError('REVIEW_DELIVERY_RECEIPT_MISMATCH')


def publish_metadata_page(review_id, metadata):
    url = f'https://api.github.com/repos/{PAGES}/contents/tayvoriq/runs/{review_id}/posting.html'
    headers = {'Authorization': 'Bearer '+os.environ['PAGES_TOKEN'], 'Accept': 'application/vnd.github+json'}
    content = metadata_page(metadata).encode('utf-8')
    existing = requests.get(url, headers=headers, timeout=30)
    if existing.status_code == 404:
        response = requests.put(url, headers=headers, json={'branch': 'main',
            'message': f'Add reviewed platform copy for TAYVORIQ {review_id}',
            'content': base64.b64encode(content).decode()}, timeout=30)
        response.raise_for_status()
    else:
        existing.raise_for_status()
        if base64.b64decode(existing.json()['content']) != content:
            raise ValueError('REVIEW_METADATA_PAGE_CONFLICT')

    preview = f'{REVIEW_URL}{review_id}/posting.html'
    deadline = time.monotonic() + 480
    while time.monotonic() < deadline:
        try:
            published = requests.get(preview, headers={'Cache-Control': 'no-cache'}, timeout=12)
            if published.ok and published.content == content:
                return
        except requests.RequestException:
            pass
        time.sleep(8)
    raise ValueError('REVIEW_METADATA_PAGE_NOT_DEPLOYED')

def approval_markup_confirmed(status, payload):
    if status == 200:
        return payload.get('ok') is True
    return (status == 400 and payload.get('ok') is False
        and str(payload.get('description', '')).casefold().startswith('bad request: message is not modified'))


def main():
    p=argparse.ArgumentParser();p.add_argument('operation',choices=['resolve','prepare','activate','evidence'])
    p.add_argument('--review',required=True);a=p.parse_args()
    rid=int(a.review)
    requests_for_run=[]
    for file in Path('requests').glob('*.json'):
        request=json.loads(file.read_text())
        if request.get('production_completion',{}).get('golden_path_run_id')==rid and request.get('execution_backend')=='contabo_private_runner':
            requests_for_run.append(request)
    assert len(requests_for_run)==1,'EXACT_DELIVERED_CONTABO_REVIEW_REQUIRED'
    request=requests_for_run[0]
    decision_path=Path('.automation/tayvoriq-artifact-decisions')/(str(rid)+'.json')
    if a.operation=='evidence':
        from tayvoriq_contabo_review_evidence import collect
        headers={'Authorization':'Bearer '+os.environ['CONTROL_TOKEN'],'Accept':'application/vnd.github+json'}
        base='https://api.github.com/repos/'+os.environ['GITHUB_REPOSITORY']
        response=requests.get(base+'/contents/'+str(decision_path),headers=headers,timeout=30);response.raise_for_status()
        decision=json.loads(base64.b64decode(response.json()['content']))
        root=Path('returned/site/tayvoriq/runs')/str(rid)
        sealed=verify_returned_seal(request,rid)
        normalized=pending(root,request,rid,decision['artifact_run_id'],decision['studio_sha'],
                           include_metadata='platform_metadata' in decision,seal_verified=sealed)
        assert normalized['files_sha256']==decision['files_sha256']
        def get_run(run_id):
            run = requests.get(f'{base}/actions/runs/{run_id}', headers=headers, timeout=30)
            run.raise_for_status()
            return run.json()

        attempt = evidence_attempt(request, get_run)
        report=collect(root,request,decision,attempt)
        url=base+'/contents/run-status/production/'+str(rid)+'-'+str(attempt)+'.json'
        previous=requests.get(url,headers=headers,timeout=30)
        body={'branch':'main','message':'Observe verified Contabo review artifacts '+str(rid),
            'content':base64.b64encode((json.dumps(report,ensure_ascii=False,indent=2)+'\n').encode()).decode()}
        if previous.status_code==200:body['sha']=previous.json()['sha']
        else:assert previous.status_code==404
        response=requests.put(url,headers=headers,json=body,timeout=30);response.raise_for_status()
        return
    if a.operation=='resolve':
        with open(os.environ['GITHUB_OUTPUT'],'a') as out:
            out.write('review_id='+str(rid)+'\n')
        return
    if a.operation=='prepare':
        if decision_path.exists():
            decision=json.loads(decision_path.read_text())
            assert decision['request_id']==request['request_id']
            assert decision['telegram_message_id']==request['production_completion']['telegram_message_id']
            if decision['state']!='PENDING':
                print('Review already has a decision.');return
            Path('/tmp/contabo-pending-review.json').write_text(json.dumps(decision))
            with open(os.environ['GITHUB_OUTPUT'],'a') as out:out.write('activate=true\n')
            return
        root=Path('returned/site/tayvoriq/runs')/str(rid)
        manifest=json.loads(Path('returned/out/control-plane/production-manifest.json').read_text())
        result=json.loads(Path('returned/out/control-plane/contabo-result.json').read_text())
        assert result['request_id']==request['request_id'] and str(result['run_id'])==str(rid)
        assert result['source_context_sha256']==request['source_context_sha256']
        assert result['quality_passed'] is True and result['quality_gates_weakened'] is False
        delivery_path=Path('run-status/contabo/review-deliveries')/(str(rid)+'.json')
        verify_delivery(root,request,rid,json.loads(delivery_path.read_text()))
        sealed=verify_returned_seal(request,rid)
        target=Path('approved/implementation/site/tayvoriq/runs')/str(rid)
        shutil.copytree(root,target,dirs_exist_ok=True)
        decision=pending(target,request,rid,int(os.environ['GITHUB_RUN_ID']),manifest['implementation_sha'],
                         include_metadata=True,seal_verified=sealed)
        Path('/tmp/contabo-pending-review.json').write_text(json.dumps(decision,ensure_ascii=False,indent=2)+'\n')
        with open(os.environ['GITHUB_OUTPUT'],'a') as out:
            out.write('prepared=true\nactivate=true\n')
    else:
        decision=json.loads(Path('/tmp/contabo-pending-review.json').read_text())
        # Publish the PENDING record before exposing its buttons. Never approve here.
        base='https://api.github.com/repos/'+os.environ['GITHUB_REPOSITORY']+'/contents/'
        url=base+str(decision_path)
        headers={'Authorization':'Bearer '+os.environ['CONTROL_TOKEN'],'Accept':'application/vnd.github+json'}
        existing=requests.get(url,headers=headers,timeout=30)
        metadata=decision.get('platform_metadata')
        if existing.status_code==404 and metadata:
            publish_metadata_page(rid,metadata)
        pointer_res=requests.get(base+'.github/state/tayvoriq-active-production-request.json',headers=headers,timeout=30)
        pointer_res.raise_for_status()
        pointer=json.loads(base64.b64decode(pointer_res.json()['content']))
        if (pointer.get('state')!='COMPLETED' or pointer.get('golden_path_run_id')!=rid
                or pointer.get('request_id')!=decision['request_id']
                or pointer.get('source_context_sha256')!=decision['source_context_sha256']):
            raise ValueError('ACTIVE_REVIEW_CHANGED')
        if existing.status_code==404:
            response=requests.put(url,headers=headers,json={'branch':'main',
                'message':'Bind exact Contabo review '+str(rid)+' for manual approval',
                'content':base64.b64encode((json.dumps(decision,ensure_ascii=False,indent=2)+'\n').encode()).decode()},timeout=30)
            response.raise_for_status()
        else:
            existing.raise_for_status()
            current=json.loads(base64.b64decode(existing.json()['content']))
            assert current['files_sha256']==decision['files_sha256']
            assert current['telegram_message_id']==decision['telegram_message_id']
            if current['state']!='PENDING':return
        rows=[
            [{'text':'✅ Freigeben','callback_data':f'tayvoriq:artifact:approve:{rid}'},
             {'text':'❌ Ablehnen','callback_data':f'tayvoriq:artifact:reject:{rid}'}],
            [{'text':'Beide Fassungen prüfen','url':f'{REVIEW_URL}{rid}/'}],
            [{'text':'Control Center öffnen','url':'https://tayvoriq-control-center.vercel.app'}]]
        if metadata:
            rows.insert(0,[{'text':'Plattformtexte prüfen','url':f'{REVIEW_URL}{rid}/posting.html'}])
        response=requests.post('https://api.telegram.org/bot'+os.environ['TELEGRAM_BOT_TOKEN']+'/editMessageReplyMarkup',
            json={'chat_id':os.environ['TELEGRAM_CHAT_ID'],'message_id':decision['telegram_message_id'],
                  'reply_markup':{'inline_keyboard':rows}},timeout=30)
        assert approval_markup_confirmed(response.status_code, response.json()), 'TELEGRAM_REVIEW_BUTTON_BINDING_FAILED'

if __name__=='__main__':main()
