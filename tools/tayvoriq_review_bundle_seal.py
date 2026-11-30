"""Bind both immutable exported masters and their supporting QA data to the private worker receipt."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import re

FILES=("job.json","preapproval_ai_audit.json","publication_quality_gate.json","short_youtube.mp4","short_tiktok.mp4",
       "index.html","tiktok_caption.txt")


def file_digest(path):
    if not path.is_file() or path.is_symlink() or path.stat().st_size<1:
        raise ValueError("MISSING_REVIEW_DEPENDENCY:"+path.name)
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()


def make_seal(package,request,controller,worker):
    result=json.loads((package/"out/control-plane/contabo-result.json").read_bytes())
    manifest=json.loads((package/"out/control-plane/production-manifest.json").read_bytes())
    sha=result.get("source_context_sha256")
    if not (re.fullmatch(r"[0-9a-f]{64}",str(sha)) and result.get("schema")=="tayvoriq-contabo-result-v1"
            and result.get("request_id")==request and str(result.get("run_id"))==str(controller)
            and result.get("quality_passed") is True and result.get("quality_gates_weakened") is False
            and str(manifest.get("run_id"))==str(controller) and str(manifest.get("execution_run_id"))==str(worker)
            and manifest.get("source_request_id")==request and manifest.get("source_context_sha256")==sha
            and manifest.get("quality_gates_weakened") is False):
        raise ValueError("REVIEW_PRODUCER_PROOF_MISMATCH")
    root=package/"site/tayvoriq/runs"/str(controller)
    return dict(schema="tayvoriq-review-master-set-v1",request_id=request,controller_run_id=int(controller),worker_run_id=int(worker),
                source_context_sha256=sha,files_sha256={name:file_digest(root/name) for name in FILES})


def verify_seal(package,request,controller,worker,expected):
    path=package/"out/control-plane/review-media-seal.json"
    if not expected and not path.exists():
        return False  # Immutable historical packages predate this receipt field.
    if file_digest(path)!=expected:
        raise ValueError("REVIEW_SEAL_RECEIPT_MISMATCH")
    sealed=json.loads(path.read_bytes())
    if sealed!=make_seal(package,request,controller,worker):
        raise ValueError("CHANGED_MASTER_REQUIRES_CAPTIONS_POSTMUX_AND_FINAL_AUDIT")
    return True


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("package",type=Path)
    parser.add_argument("request")
    parser.add_argument("controller",type=int)
    parser.add_argument("worker",type=int)
    args=parser.parse_args()
    seal=make_seal(args.package,args.request,args.controller,args.worker)
    (args.package/"out/control-plane/review-media-seal.json").write_text(json.dumps(seal,sort_keys=True)+"\n")
