"""Validate the deployed review bytes and make Telegram delivery restartable on one message."""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

from tayvoriq_contabo_observation import CONTROL,api
from tayvoriq_notification_outbox import read

MEDIA=("short_youtube.mp4","short_tiktok.mp4")



def delivery_decision(pointer,request,controller,worker,jobs):
    rid=pointer.get("golden_path_run_id")
    if not (pointer.get("state")=="ACTIVE" and pointer.get("execution_backend")=="contabo_private_runner"
            and controller.get("id")==rid and controller.get("status")=="completed" and controller.get("conclusion")=="failure"
            and worker.get("schema")=="tayvoriq-contabo-worker-v1" and worker.get("status")=="SUCCEEDED"
            and worker.get("request_id")==request.get("request_id")==pointer.get("request_id")
            and worker.get("source_context_sha256")==request.get("source_context_sha256")==pointer.get("source_context_sha256")
            and worker.get("controller_run_id")==rid and worker.get("worker_run_id")==pointer.get("execution_run_id")
            and worker.get("result_release")=="contabo-result-"+str(rid)
            and not (request.get("production_completion") or {}).get("telegram_message_id")):
        return None
    revision = request.get("contabo_voice_review_revision") or {}
    finished_voice_retry = (
        revision.get("schema") == "tayvoriq-contabo-voice-review-v1"
        and revision.get("scope") == "voice_only" and revision.get("controller_run_id") == rid
        and revision.get("request_id") == request["request_id"]
        and revision.get("source_context_sha256") == request["source_context_sha256"]
        and revision.get("quality_gates_weakened") is False
        and re.fullmatch(r"[a-f0-9]{64}", str(worker.get("media_seal_sha256", "")))
    )
    for job in jobs:
        steps={s["name"]:s.get("conclusion") for s in job.get("steps") or []}
        if steps.get("Assert immutable result and final quality proof")!="success":
            stage = "Monitor the private worker receipt"
            if not finished_voice_retry or steps.get(stage) not in {"failure", "timed_out"}:
                continue
        else:
            stage=next((name for name in ("Publish review page","Send Telegram review","Finalize verified review delivery")
                        if steps.get(name) in {"failure","timed_out","cancelled"}),None)
        if stage and "Verify both final platform masters locally" not in steps and steps.get("Send Telegram review") in {"failure","success","timed_out","cancelled"}:
            return {"state":"EXTERNAL_BLOCKER","action":"NONE","reason":"LEGACY_REVIEW_ACK_REQUIRED"}
        if stage:
            key=hashlib.sha256(json.dumps(["review-delivery-v1",request["request_id"],rid,
                worker["worker_run_id"],worker["result_release"]],separators=(",",":")).encode()).hexdigest()
            return {"action":"CONTABO_REVIEW_DELIVERY","state":"RECOVERY_REQUIRED","reason":"REVIEW_TRANSPORT_FAILED",
                    "decision_key":key,"failed_stage":stage}
    return None


def file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()


def verify_public(root, url, *, opener=urlopen):
    hashes={}
    for name in ("index.html", *MEDIA):
        path=root/name
        if not path.is_file() or path.is_symlink() or path.stat().st_size==0:
            raise ValueError("REVIEW_FILE_MISSING")
        expected=file_hash(path)
        with opener(url+name,timeout=15) as response:
            if response.status!=200 or response.geturl().split("?")[0]!=url+name:
                raise ValueError("REVIEW_URL_UNVERIFIED")
            check=hashlib.sha256()
            count=0
            for block in iter(lambda:response.read(65536),b""):
                count+=len(block)
                if count>path.stat().st_size:
                    raise ValueError("REVIEW_PUBLIC_BYTES_CHANGED")
                check.update(block)
        if count!=path.stat().st_size or check.hexdigest()!=expected:
            raise ValueError("REVIEW_PUBLIC_BYTES_CHANGED")
        hashes[name]=expected
    return hashes


def await_public(root,url,*,check=verify_public,pause=time.sleep,clock=time.monotonic,wait_seconds=105):
    deadline=clock()+wait_seconds
    while True:
        try:
            return check(root,url)
        except HTTPError as error:
            if error.code not in (404,408,429,500,502,503,504):
                raise
        except (URLError,TimeoutError):
            pass
        except ValueError as error:
            if str(error)!="REVIEW_PUBLIC_BYTES_CHANGED":
                raise
        if clock()+5>=deadline:
            raise ValueError("REVIEW_PUBLICATION_UNCONFIRMED")
        pause(5)


def audited_final_audio(audit, gate, platform, video):
    """Use the final MP4 transcription from a verified immutable review bundle."""
    audio = audit.get("audio_reports", {}).get(platform, {})
    similarity = audio.get("similarity")
    minimum = audio.get("minimum_transcript_similarity")
    return (
        audit.get("quality_gates_weakened") is False
        and gate.get("spoken_number_proof_required") is True
        and gate.get("variants", {}).get(platform, {}).get("passed") is True
        and audio.get("platform") == platform and audio.get("passed") is True
        and audio.get("blockers") == [] and audio.get("missing_critical_terms") == []
        and (audio.get("strict_number_audit") or {}).get("required") is True
        and bool(audio.get("transcript")) and bool(audio.get("expected_spoken_text"))
        and type(similarity) in (int, float) and type(minimum) in (int, float)
        and 0.82 <= minimum <= similarity <= 1.0
        and audit.get("visual_review", {}).get("scene_export_sha256", {}).get(platform) == file_hash(video)
    )


def review_owners(request, rid, *, seal_verified=False):
    controllers={str(rid),*(str(v) for v in request.get("previous_golden_path_run_ids",[]) if v)}
    owners=controllers.copy()
    original_worker=(request.get("contabo_handoff") or {}).get("worker_run_id")
    if original_worker:
        owners.add(str(original_worker))
    if seal_verified:
        lineage = request.get("quality_recovery_history") or []
        lineage = [*lineage, request.get("quality_recovery") or {}]
        for repair in lineage:
            if (repair.get("schema") == "tayvoriq-contabo-quality-decision-v1"
                    and repair.get("request_id") == request.get("request_id")
                    and repair.get("source_context_sha256") == request.get("source_context_sha256")
                    and repair.get("quality_gates_weakened") is False
                    and str(repair.get("parent_run_id")) in controllers
                    and str(repair.get("controller_run_id")) in controllers
                    and repair.get("worker_run_id")):
                owners.add(str(repair["worker_run_id"]))
    return owners


def verify_media(root, request, rid, *, seal_verified=False):
    gate=json.loads((root/"publication_quality_gate.json").read_bytes())
    audit=json.loads((root/"preapproval_ai_audit.json").read_bytes())
    job=json.loads((root/"job.json").read_bytes())
    if not (gate.get("passed") is True and gate.get("quality_gates_weakened") is False
            and set(gate.get("targets",[]))=={"youtube_shorts","tiktok"} and audit.get("passed") is True
            and job.get("quality_report",{}).get("passed") is True and job.get("render_status")=="DONE"):
        raise ValueError("REVIEW_FINAL_GATE_UNCONFIRMED")
    contract=job.get("text_package",{}).get("retention_contract_v5",{})
    owners=review_owners(request,rid,seal_verified=seal_verified)
    if (str(job.get("github_run_id")) not in owners or contract.get("request_id")!=request.get("request_id")
            or contract.get("source_context_sha256")!=request.get("source_context_sha256")
            or audit.get("visual_review",{}).get("passed") is not True):
        raise ValueError("REVIEW_FINAL_BINDING_UNCONFIRMED")
    for platform,name in zip(("youtube_shorts","tiktok"),MEDIA):
        postmux = job.get("variants", {}).get(platform, {}).get("audio", {}).get("postmux_transcript_validation")
        passed = isinstance(postmux, dict) and postmux.get("passed") is True
        if postmux is None and seal_verified:
            passed = audited_final_audio(audit, gate, platform, root / name)
        if not (audit.get("audio_reports", {}).get(platform, {}).get("passed") is True and passed):
            raise ValueError("REVIEW_POSTMUX_UNCONFIRMED:"+platform)
        scenes=job["variants"][platform].get("render",{}).get("asset_report") or []
        if not scenes or any(s.get("subtitle_present") is not True for s in scenes):
            raise ValueError("REVIEW_CAPTIONS_UNCONFIRMED:"+platform)
        subprocess.run(["ffmpeg","-nostdin","-v","error","-xerror","-i",str(root/name),
                        "-map","0:v:0","-map","0:a:0","-f","null","-"],check=True,timeout=120)


def deliver(root,request,rid,worker,url,*,token,bot,chat,fetch=api,post=None,verify=await_public):
    from datetime import datetime,timezone
    if post is None:
        import requests
        post=requests.post
    path=f"run-status/contabo/review-deliveries/{rid}.json"
    verified=await_public(root,url,wait_seconds=600) if verify is await_public else verify(root,url)
    if request.get("production_profile")=="story_explainer_v1" and (root/MEDIA[0]).stat().st_size>45_000_000:
        raise ValueError("STORY_MASTER_TRANSPORT_BUDGET_EXCEEDED")
    binding=dict(request_id=request["request_id"],source_context_sha256=request["source_context_sha256"],
                 controller_run_id=rid,worker_run_id=worker,files_sha256=verified)
    row,version=read(path,token,fetch)
    if row and any(row.get(k)!=v for k,v in binding.items()):
        raise ValueError("REVIEW_DELIVERY_IDENTITY_CHANGED")
    if row.get("status")=="DELIVERED":
        return row["message_id"]

    def write(record):
        nonlocal version
        data={"message":"Bind exact review delivery","branch":"main",
              "content":base64.b64encode(json.dumps(record).encode()).decode()}
        if version:
            data["sha"]=version
        version=fetch(CONTROL,path,token,data)["content"]["sha"]

    if not row:
        # A finished review needs a new, visible notification. Progress messages
        # can be hours old; editing one does not bring its video back into view.
        row={**binding,"status":"RESERVED","target":None,"transport":"send"}
        write(row)
    elif row["transport"]=="send":
        raise ValueError("REVIEW_PRIOR_SEND_ACK_REQUIRED")
    caption="TAYVORIQ · Video zur Freigabe\n"+url+"\nTikTok-Fassung: "+url+MEDIA[1]
    markup={"inline_keyboard":[[{"text":"Beide Fassungen prüfen","url":url}]]}
    endpoint=f"https://api.telegram.org/bot{bot}/"
    if row["transport"]=="edit":
        media={"type":"video","media":url+MEDIA[0],"caption":caption,"supports_streaming":True}
        if request.get("production_profile")=="story_explainer_v1":
            media["media"]="attach://video"
            with (root/MEDIA[0]).open("rb") as video:
                response=post(endpoint+"editMessageMedia",data={"chat_id":chat,"message_id":row["target"],
                    "media":json.dumps(media),"reply_markup":json.dumps(markup)},
                    files={"video":(MEDIA[0],video,"video/mp4")},timeout=90)
        else:
            response=post(endpoint+"editMessageMedia",json={"chat_id":chat,"message_id":row["target"],"media":media,"reply_markup":markup},timeout=40)
        payload=response.json()
        if response.status_code==400 and "message is not modified" in str(payload.get("description","")).lower():
            response=post(endpoint+"editMessageCaption",json={"chat_id":chat,"message_id":row["target"],
                "caption":caption+"\nGeprüfte Fassung "+verified[MEDIA[0]][:12],"reply_markup":markup},timeout=15)
            payload=response.json()
        if response.status_code==400 and any(error in str(payload.get("description","")).lower() for error in
                ("message can't be edited","message to edit not found","there is no media in the message to edit")):
            row.update(transport="send",target=None)
            write(row)
    if row["transport"]=="send":
        with (root/MEDIA[0]).open("rb") as video:
            payload=post(endpoint+"sendVideo",data={"chat_id":chat,"caption":caption,
                "supports_streaming":"true","reply_markup":json.dumps(markup)},files={"video":(MEDIA[0],video,"video/mp4")},timeout=90).json()
    msg=payload.get("result") or {}
    mid=msg.get("message_id")
    if not (payload.get("ok") and type(mid) is int and mid>0 and (row["target"] is None or mid==row["target"])
            and (msg.get("video") or {}).get("file_id") and str(msg.get("chat",{}).get("id"))==str(chat)):
        raise ValueError("REVIEW_VIDEO_ACK_REQUIRED")
    write({**row,"status":"DELIVERED","message_id":mid,"file_id":msg["video"]["file_id"],
           "confirmed_at":datetime.now(timezone.utc).isoformat()})
    return mid

def operator_event(result):
    from datetime import datetime,timedelta,timezone
    from zoneinfo import ZoneInfo
    source=result["delivery_binding"]
    now=datetime.fromisoformat(result.get("checked_at") or datetime.now(timezone.utc).isoformat())
    original=datetime.fromisoformat((source.get("first_failed_at") or now.isoformat()).replace("Z","+00:00"))
    anchor=original+timedelta(minutes=30*max(0,int((now-original).total_seconds()//1800)))
    data={k:source[k] for k in ("request_id","source_context_sha256","controller_run_id","worker_run_id")}
    state=result["state"]
    if state=="RECOVERY_DISPATCHED":
        active="GitHub hat den gebundenen Zustelljob angenommen. Die Bestätigung von Telegram steht aus."
    elif state=="RECOVERING":
        active="Der Zustelljob arbeitet an den geprüften Fassungen."
    elif state in {"WAITING","RECOVERY_REQUIRED"}:
        active="Die Annahme des gebundenen Zustelljobs ist offen."
    else:
        active="Die Zustellung ist blockiert. Der Orchestrator benötigt den ursprünglichen Zustellbeleg oder einen erreichbaren Transport."
    data.update(schema="tayvoriq-contabo-operator-event-v1",diagnostic_operation="review_delivery_recovery",
        state=state,reason=result["reason"],happened_at=anchor.isoformat(),owner="tayvoriq-agent-orchestrator-v2",
        done="Das abgeschlossene Plattformpaket ist dem ursprünglichen Auftrag zugeordnet.",cause="Die Review-Zustellung ist ausgefallen.",
        next=active,next_proof="Abspielbare Plattformfassungen und bestätigte Telegram-Nachricht",
        review_forecast="Für die Zustellung fehlt ein bestätigter Abschluss des Transports.",
        next_info_at=(anchor+timedelta(minutes=30)).isoformat(),decision_required="Die technische Zustellung liegt beim Orchestrator.",
        user_action_required=False)
    if result.get("executor_run_id"):
        data["executor_run_id"]=result["executor_run_id"]
    data["id"]=hashlib.sha256(json.dumps(data,sort_keys=True).encode()).hexdigest()
    data["next_check_at"]=result.get("next_check_at")
    due=datetime.fromisoformat(data["next_info_at"]).astimezone(ZoneInfo("Europe/Berlin")).strftime("%d.%m. %H:%M")
    data["text"]="\n".join(["TAYVORIQ · Review-Zustellung",result.get("topic",data["request_id"]),data["done"],data["cause"],active,
                            data["next_proof"],data["review_forecast"],"Nächste Nachricht spätestens "+due+" Uhr."])
    return data
