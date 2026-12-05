import base64
import io
import json
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
from urllib.error import HTTPError

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from tayvoriq_review_delivery_guard import MEDIA, deliver, delivery_decision, verify_media, verify_public

REQ = dict(request_id="approved-case", source_context_sha256="a"*64)
URL = "https://example.invalid/review/"
WORKER = dict(**REQ, schema="tayvoriq-contabo-worker-v1",controller_run_id=10,worker_run_id=7,status="SUCCEEDED",result_release="contabo-result-10")


def setup_files(root):
    for name in ("index.html", *MEDIA):
        (root/name).write_bytes(("checked-"+name).encode())


class Page(io.BytesIO):
    status = 200

    def __init__(self, url, body):
        super().__init__(body)
        self.url = url

    def geturl(self):
        return self.url


def test_only_failed_delivery_after_bound_master_gate_can_resume():
    pointer = dict(**REQ,state="ACTIVE",execution_backend="contabo_private_runner",golden_path_run_id=10,execution_run_id=7)
    run=dict(id=10,status="completed",conclusion="failure")
    steps = [{"name":name,"conclusion":outcome} for name,outcome in [
        ("Assert immutable result and final quality proof","success"),("Verify both final platform masters locally","success"),
        ("Publish review page","failure"),("Send Telegram review","skipped")]]
    def decision(worker):
        return delivery_decision(pointer,REQ,run,worker,[{"steps":steps}])
    assert decision(WORKER)["action"]=="CONTABO_REVIEW_DELIVERY"
    assert decision({**WORKER,"source_context_sha256":"b"*64}) is None
    assert decision({**WORKER,"status":"FAILED"}) is None
    steps.pop(1)
    steps[-1]["conclusion"]="failure"
    assert decision(WORKER)["reason"]=="LEGACY_REVIEW_ACK_REQUIRED"


def test_bound_voice_retry_can_reach_delivery_after_controller_stops_monitoring():
    pointer = dict(**REQ, state="ACTIVE", execution_backend="contabo_private_runner",
                   golden_path_run_id=10, execution_run_id=7)
    run = dict(id=10, status="completed", conclusion="failure")
    revision = dict(**REQ, schema="tayvoriq-contabo-voice-review-v1", scope="voice_only",
                    controller_run_id=10, quality_gates_weakened=False)
    request = {**REQ, "contabo_voice_review_revision": revision}
    jobs = [{"steps": [{"name": "Monitor the private worker receipt", "conclusion": "failure"}]}]
    assert delivery_decision(pointer, request, run, WORKER, jobs) is None
    sealed = {**WORKER, "media_seal_sha256": "b" * 64}
    assert delivery_decision(pointer, REQ, run, sealed, jobs) is None
    assert delivery_decision(pointer, request, run, sealed, jobs)["action"] == "CONTABO_REVIEW_DELIVERY"


def test_reachable_page_does_not_cover_a_stale_platform_master(tmp_path):
    setup_files(tmp_path)
    def opener(url,timeout):
        file=url.rsplit("/",1)[1]
        return Page(url,b"wrong" if file==MEDIA[1] else (tmp_path/file).read_bytes())
    with pytest.raises(ValueError, match="REVIEW_PUBLIC_BYTES_CHANGED"):
        verify_public(tmp_path,URL,opener=opener)


def fake_repo(parent=None,reserved=None):
    data={}
    if parent:
        data["run-status/contabo/notifications/10.json"]={"sha":"1","content":base64.b64encode(json.dumps(parent).encode()).decode()}
    if reserved:
        data["run-status/contabo/review-deliveries/10.json"]={"sha":"1","content":base64.b64encode(json.dumps(reserved).encode()).decode()}
    def repo(_,path,token,body=None):
        if body is None:
            if path not in data:
                raise HTTPError(URL,404,"missing",{},None)
            return data[path]
        assert body.get("sha")==data.get(path,{}).get("sha")
        data[path]={"content":body["content"],"sha":str(int(data.get(path,{}).get("sha",0))+1)}
        return {"content":data[path]}
    return repo


def test_lost_ack_reuses_one_review_message_and_confirms_both_hashes(tmp_path):
    setup_files(tmp_path)
    repo=fake_repo(reserved={**REQ,"controller_run_id":10,"worker_run_id":7,
        "files_sha256":{name:hashlib.sha256((tmp_path/name).read_bytes()).hexdigest() for name in ("index.html",*MEDIA)},
        "status":"RESERVED","target":14,"transport":"edit"})
    calls=[]
    def post(url,**kw):
        calls.append(url.rsplit("/",1)[1])
        payload=kw["json"]
        assert payload["message_id"]==14
        assert payload["reply_markup"]["inline_keyboard"]==[[{"text":"Beide Fassungen prüfen","url":URL}]]
        if len(calls)==1:
            raise TimeoutError("lost reply after editing accepted message")
        repeated=len(calls)==2
        result={"description":"Bad Request: message is not modified"} if repeated else {
            "ok":True,"result":{"message_id":14,"video":{"file_id":"video-id"},"chat":{"id":99}}}
        return type("Response",(),{"status_code":400 if repeated else 200,"json":lambda self: result})()
    def run():
        return deliver(tmp_path,REQ,10,7,URL,token="t",bot="b",chat=99,fetch=repo,post=post,
            verify=lambda root,url:verify_public(root,url,opener=lambda url,timeout:Page(url,(root/url.rsplit("/",1)[1]).read_bytes())))
    with pytest.raises(TimeoutError):
        run()
    assert run()==14
    assert run()==14
    assert calls==["editMessageMedia","editMessageMedia","editMessageCaption"]
    row=json.loads(base64.b64decode(repo(None,"run-status/contabo/review-deliveries/10.json","t")["content"]))
    assert row["file_id"]=="video-id" and set(row["files_sha256"])=={"index.html",*MEDIA}
    (tmp_path/MEDIA[1]).write_bytes(b"changed after quality confirmation")
    with pytest.raises(ValueError,match="IDENTITY_CHANGED"):
        run()


def test_uncertain_new_send_cannot_send_another_copy(tmp_path):
    setup_files(tmp_path)
    calls=[]
    def post(url,**kw):
        calls.append(url.rsplit("/",1)[1])
        raise TimeoutError
    repo=fake_repo()
    def run():
        deliver(tmp_path,REQ,10,7,URL,token="t",bot="b",chat=99,fetch=repo,post=post,verify=lambda root,url:{})
    with pytest.raises(TimeoutError):
        run()
    with pytest.raises(ValueError,match="PRIOR_SEND_ACK_REQUIRED"):
        run()
    assert calls==["sendVideo"]


def test_finished_story_sends_a_new_video_even_when_a_progress_message_exists(tmp_path):
    setup_files(tmp_path)
    request={**REQ,"production_profile":"story_explainer_v1"}
    repo=fake_repo({**REQ,"controller_run_id":10,"telegram_message_id":14})
    calls=[]
    def post(url,**kwargs):
        calls.append(url.rsplit("/",1)[1])
        assert "message_id" not in kwargs["data"]
        assert kwargs["files"]["video"][1].read()==(tmp_path/MEDIA[0]).read_bytes()
        assert json.loads(kwargs['data']['reply_markup'])['inline_keyboard']==[[{"text":"Beide Fassungen prüfen","url":URL}]]
        result={"ok":True,"result":{"message_id":15,"video":{"file_id":"story-video"},"chat":{"id":99}}}
        return type("Response",(),{"status_code":200,"json":lambda self:result})()
    assert deliver(tmp_path,request,10,7,URL,token="t",bot="b",chat=99,fetch=repo,post=post,
                   verify=lambda root,url:{})==15
    assert calls==["sendVideo"]


def test_story_transport_budget_also_blocks_a_new_send_before_reserving_it(tmp_path):
    setup_files(tmp_path)
    with (tmp_path/MEDIA[0]).open('wb') as video:video.truncate(45_000_001)
    def forbidden(*args,**kwargs):raise AssertionError('Oversized review must not be reserved or sent')
    with pytest.raises(ValueError,match='STORY_MASTER_TRANSPORT_BUDGET_EXCEEDED'):
        deliver(tmp_path,{**REQ,'production_profile':'story_explainer_v1'},10,7,URL,
            token='t',bot='b',chat=99,fetch=forbidden,post=forbidden,verify=lambda root,url:{})


def test_decode_both_real_synthetic_exports_and_reject_missing_tiktok_caption(tmp_path):
    ffmpeg=shutil.which("ffmpeg")
    assert ffmpeg, "The real platform-decode regression needs ffmpeg"
    subprocess.run([ffmpeg,"-nostdin","-v","error","-f","lavfi","-i","color=blue:s=64x96:d=0.4",
        "-f","lavfi","-i","sine=frequency=220:duration=0.4","-c:v","mpeg4","-c:a","aac","-shortest",str(tmp_path/MEDIA[0])],check=True)
    shutil.copy(tmp_path/MEDIA[0],tmp_path/MEDIA[1])
    platforms=("youtube_shorts","tiktok")
    audit={"passed":True,"visual_review":{"passed":True},"audio_reports":{p:{"passed":True} for p in platforms}}
    gate={"passed":True,"quality_gates_weakened":False,"targets":list(platforms)}
    job={"github_run_id":"10","render_status":"DONE","quality_report":{"passed":True},"text_package":{"retention_contract_v5":REQ},
         "variants":{p:{"audio":{"postmux_transcript_validation":{"passed":True}},"render":{"asset_report":[{"subtitle_present":True}]}} for p in platforms}}
    for name,obj in [("job.json",job),("preapproval_ai_audit.json",audit),("publication_quality_gate.json",gate)]:
        (tmp_path/name).write_text(json.dumps(obj))
    verify_media(tmp_path,REQ,10)
    job["github_run_id"]="7"
    (tmp_path/"job.json").write_text(json.dumps(job))
    verify_media(tmp_path,{**REQ,"contabo_handoff":{"worker_run_id":7}},10)
    job["github_run_id"]="10"
    job["variants"]["tiktok"]["render"]["asset_report"][0]["subtitle_present"]=False
    (tmp_path/"job.json").write_text(json.dumps(job))
    with pytest.raises(ValueError,match="CAPTIONS_UNCONFIRMED:tiktok"):
        verify_media(tmp_path,REQ,10)

    from tayvoriq_review_delivery_guard import file_hash
    job["github_run_id"]="77"
    job["variants"]["tiktok"]["render"]["asset_report"][0]["subtitle_present"]=True
    for platform,filename in zip(platforms,MEDIA):
        job["variants"][platform]["audio"].pop("postmux_transcript_validation")
        audit["audio_reports"][platform].update(platform=platform,blockers=[],missing_critical_terms=[],
            transcript="Verified speech",expected_spoken_text="Verified speech",similarity=1.0,
            minimum_transcript_similarity=0.82,strict_number_audit={"required":True})
        audit["visual_review"].setdefault("scene_export_sha256",{})[platform]=file_hash(tmp_path/filename)
    gate.update(spoken_number_proof_required=True,variants={platform:{"passed":True} for platform in platforms})
    audit["quality_gates_weakened"]=False
    for name,obj in [("job.json",job),("preapproval_ai_audit.json",audit),("publication_quality_gate.json",gate)]:
        (tmp_path/name).write_text(json.dumps(obj))
    recovery={**REQ,"schema":"tayvoriq-contabo-quality-decision-v1","quality_gates_weakened":False,
              "parent_run_id":8,"controller_run_id":9,"worker_run_id":77}
    request={**REQ,"previous_golden_path_run_ids":[8,9],"quality_recovery_history":[recovery]}
    with pytest.raises(ValueError,match="FINAL_BINDING_UNCONFIRMED"):
        verify_media(tmp_path,request,10)
    with pytest.raises(ValueError,match="FINAL_BINDING_UNCONFIRMED"):
        verify_media(tmp_path,{**request,"previous_golden_path_run_ids":[9]},10,seal_verified=True)
    verify_media(tmp_path,request,10,seal_verified=True)
    job["variants"]["tiktok"]["audio"]["postmux_transcript_validation"]={"passed":False}
    (tmp_path/"job.json").write_text(json.dumps(job))
    with pytest.raises(ValueError,match="POSTMUX_UNCONFIRMED:tiktok"):
        verify_media(tmp_path,request,10,seal_verified=True)
    job["variants"]["tiktok"]["audio"].clear()
    (tmp_path/"job.json").write_text(json.dumps(job))
    (tmp_path/MEDIA[1]).write_bytes(b"not the audited export")
    with pytest.raises(ValueError,match="POSTMUX_UNCONFIRMED:tiktok"):
        verify_media(tmp_path,request,10,seal_verified=True)

def test_changed_final_audio_or_caption_invalidates_sealed_audits_for_both_masters(tmp_path):
    from tayvoriq_review_bundle_seal import FILES, file_digest, make_seal, verify_seal
    review=tmp_path/"site/tayvoriq/runs/10"
    review.mkdir(parents=True)
    for name in FILES:
        (review/name).write_bytes(("audited "+name).encode())
    control=tmp_path/"out/control-plane"
    control.mkdir(parents=True)
    manifest={"run_id":"10","execution_run_id":"7","source_request_id":REQ["request_id"],
        "source_context_sha256":REQ["source_context_sha256"],"quality_gates_weakened":False}
    (control/"production-manifest.json").write_text(json.dumps(manifest))
    (control/"contabo-result.json").write_text(json.dumps({**REQ,"schema":"tayvoriq-contabo-result-v1",
        "run_id":10,"quality_passed":True,"quality_gates_weakened":False}))
    seal=control/"review-media-seal.json"
    doc=make_seal(tmp_path,REQ["request_id"],10,7)
    seal.write_text(json.dumps(doc,sort_keys=True))
    fingerprint=file_digest(seal)
    assert verify_seal(tmp_path,REQ["request_id"],10,7,fingerprint)
    for name in (MEDIA[1],"tiktok_caption.txt","preapproval_ai_audit.json"):
        path=review/name
        original=path.read_bytes()
        path.write_bytes(b"new audio, captions or downstream audit without revalidation")
        with pytest.raises(ValueError,match="CHANGED_MASTER_REQUIRES_CAPTIONS_POSTMUX"):
            verify_seal(tmp_path,REQ["request_id"],10,7,fingerprint)
        path.write_bytes(original)
