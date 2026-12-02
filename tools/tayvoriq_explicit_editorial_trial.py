"""One explicitly delegated, review-only editorial test; not a retry of the regular slot."""
from __future__ import annotations
import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path
import re
from zoneinfo import ZoneInfo
from tayvoriq_editorial_council import validate_report, digest

TRIAL_ID='20261202-d2a6e202'
SELECTION='20261202-evening-agentv2-cd2a6e202'
REQUEST_ID='trial-20261202-evening-d2a6e202'
ACTOR='chat_delegated_editorial_trial'
INTENT=Path('state/editorial-trials/20261202-d2a6e202-intent.json')
ZONE=ZoneInfo('Europe/Berlin')

def read(path):
    return json.loads(path.read_text())

def binding(proof):
    return (isinstance(proof,dict) and proof.get('origin')=='verification'
        and proof.get('selection')==SELECTION and proof.get('slot')=='evening'
        and proof.get('topic')=='')

def authority(request):
    proof=request.get('scheduled_research') or {}
    report=request.get('editorial_council') or {}
    return bool(binding(proof) and proof.get('trial_id')==TRIAL_ID
        and request.get('request_id')==REQUEST_ID and request.get('selection_id')==SELECTION
        and request.get('source')=='scheduled_slot_research' and request.get('approved_via')==ACTOR
        and request.get('approval_key')=='trial:'+TRIAL_ID+':trend:1'
        and request.get('slot')=='evening' and request.get('trend_id')=='1'
        and request.get('telegram_message_id') is None
        and request.get('approval_required_before_youtube_publish') is True
        and request.get('tiktok_delivery')=='telegram_manual'
        and request.get('allow_publish') is not True
        and re.fullmatch(r'[a-f0-9]{40}',str(proof.get('revision') or ''))
        and all(re.fullmatch(r'[1-9]\d*',str(proof.get(key) or '')) for key in ('controller','attempt','worker_run_id'))
        and all(re.fullmatch(r'[a-f0-9]{64}',str(proof.get(key) or '')) for key in ('selection_sha256','audit_sha256'))
        and proof.get('editorial_council_sha256')==digest(report)
        and report.get('status')=='ADVISORY_COMPLETE'
        and report.get('disposition')=='PROPOSALS_AVAILABLE'
        and report.get('source_context_sha256')==request.get('source_context_sha256')
        and report.get('selection_id')==SELECTION and report.get('can_publish') is False
        and report.get('quality_verified') is False and report.get('quality_gates_weakened') is False
        and len(report.get('messages') or [])==4)

def admission(root=Path('.'), now=None):
    now=now or datetime.now(ZONE)
    intent=read(root/INTENT)
    if intent!={'schema':'tayvoriq-explicit-review-trial-v1','trial_id':TRIAL_ID,
        'selection_id':SELECTION,'request_id':REQUEST_ID,'authorization':'user_delegated_one_review_only',
        'publish_requires_human':True,'additional_cost_eur':0}:
        raise ValueError('TRIAL_INTENT_INVALID')
    if now.astimezone(ZONE).strftime('%Y%m%d')!='20261202':
        raise ValueError('TRIAL_WINDOW_EXPIRED')
    if (root/'requests'/f'{REQUEST_ID}.json').exists():
        raise ValueError('TRIAL_ALREADY_RESERVED')
    pointer=read(root/'.github/state/tayvoriq-active-production-request.json')
    archive=read(root/'state/tayvoriq-video-archive.json')
    if (pointer.get('state')!='COMPLETED' or archive.get('schema')!='tayvoriq-video-archive-v1'
        or not any(r.get('request_id')==pointer.get('request_id')
            and r.get('run_id')==pointer.get('golden_path_run_id')
            and r.get('source_context_sha256')==pointer.get('source_context_sha256')
            and r.get('workflow_complete') is True
            and (r.get('platforms') or {}).get('youtube',{}).get('status')=='PUBLISHED'
            for r in archive.get('records',[]))):
        raise ValueError('TRIAL_PREVIOUS_OWNER_NOT_RELEASED')
    from tayvoriq_scheduled_render import owners
    from tayvoriq_portfolio_slot import reserved
    if list(owners(root/'requests','20261202-evening-agentv2')) or reserved(root,now):
        raise ValueError('TRIAL_SLOT_ALREADY_OWNED')

def stage(selection,audit,proof_path,root=Path('.'),now=None):
    now=now or datetime.now(ZONE)
    admission(root,now)
    packet=read(selection)
    evidence=read(audit)
    proof=read(proof_path)
    if (not binding(proof) or packet.get('selection_id')!=SELECTION or evidence.get('selection_id')!=SELECTION
        or packet.get('slot')!='evening' or evidence.get('slot')!='evening'
        or proof.get('selection_sha256')!=hashlib.sha256(selection.read_bytes()).hexdigest()
        or proof.get('audit_sha256')!=hashlib.sha256(audit.read_bytes()).hexdigest()
        or evidence.get('quality_gates_weakened') is not False
        or evidence.get('selected_count')!=len(packet.get('trends') or [])
        or not set(str(evidence.get('provider','')).split('+'))<={'ollama_rss','ollama_gdelt'}):
        raise ValueError('TRIAL_RESEARCH_RECEIPT_INVALID')
    report=evidence.get('editorial_council')
    if not validate_report(report,packet) or report.get('status')!='ADVISORY_COMPLETE':
        raise ValueError('TRIAL_AGENT_COLLABORATION_NOT_CONFIRMED')
    if report.get('disposition')!='PROPOSALS_AVAILABLE':
        raise ValueError('TRIAL_EDITORIAL_CONCERNS_UNRESOLVED')
    proof={**proof,'trial_id':TRIAL_ID,'editorial_council_sha256':digest(report)}
    from tayvoriq_orchestration_contract import create_review_request
    args=argparse.Namespace(trend_id='1',selection_id=SELECTION,trend_request=selection,message_id=None,
        payload_topic='',approved_at=now.isoformat(),text_approval='',out_dir=root/'requests')
    create_review_request(args,scheduled_research=proof,editorial_council=report)

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['check','stage'])
    parser.add_argument('--selection',type=Path)
    parser.add_argument('--audit',type=Path)
    parser.add_argument('--proof',type=Path)
    args=parser.parse_args()
    if args.action=='check':
        admission()
    else:
        stage(args.selection,args.audit,args.proof)
