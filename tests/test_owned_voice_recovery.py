import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import math
from pathlib import Path
import struct
import sys
from threading import Barrier, Lock
import wave

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import tayvoriq_segmented_voice as segments
import tayvoriq_voice_recovery_owner as owner
from tayvoriq_owned_recovery_notice import project

NOW = datetime(2026, 1, 1, 1, tzinfo=timezone.utc)
JOB = dict(request_id="approved-other-topic", source_context_sha256="a"*64, decision_key="b"*64,
           raw_audio_sha256="c"*64, input_sha256="d"*64, parent_corroboration_key="e"*64)
HISTORY = dict(started_at=(NOW-timedelta(seconds=20)).isoformat(), completed_at=NOW.isoformat())


def test_signal_and_complete_partition_even_without_transcript():
    buf = io.BytesIO()
    frames = b"".join(struct.pack("<h", int(6000*math.sin(n/4))) for n in range(8000*22))
    with wave.open(buf,"wb") as dst:
        dst.setparams((1,2,8000,0,"NONE",""))
        dst.writeframes(frames)
    parts = list(segments.pcm_parts(buf.getvalue()))
    assert len(parts) >= 2
    recovered = bytearray()
    for start, end, rate, packet in parts:
        assert start*2 == len(recovered)
        with wave.open(io.BytesIO(packet)) as recorded:
            recovered.extend(recorded.readframes(end-start))
    assert recovered == frames
    silent = io.BytesIO()
    with wave.open(silent,"wb") as dst:
        dst.setparams((1,2,8000,0,"NONE","")); dst.writeframes(b"\0\0"*8000)
    with pytest.raises(ValueError,match="NO_SIGNAL"):
        list(segments.pcm_parts(silent.getvalue()))


def reserve(previous=None, run=1, attempt=1, completed=False):
    return segments.reserve(JOB,previous,run=run,attempt=attempt,now=NOW,
                            historical=HISTORY,previous_finished=lambda claim:completed)


def test_takeover_once_preserves_verified_parts_and_global_reservations():
    row, go = reserve()
    assert go
    assert not reserve(row,run=2)[1]
    row["segments"].append({"index":0})
    second, go = reserve(row,run=2,completed=True)
    assert go and second["segments"] == row["segments"] and len(second["attempts"])==2
    end, go = reserve(second,run=3,completed=True)
    assert not go and end["reason"]=="REQUEST_OFFLINE_BUDGET_SPENT"
    assert len(end["attempts"])==2 and end["provider_calls"]==0
    with pytest.raises(ValueError,match="BOUND_TO_OTHER_AUDIO"):
        segments.reserve(dict(JOB,raw_audio_sha256="f"*64),end,run=3,attempt=1,now=NOW,
                         historical={},previous_finished=lambda c: True)


def test_process_limit_and_deterministic_errors_do_not_start_same_path_again():
    row, _ = reserve()
    row.update(status="BLOCKED",reason="REVIEW_OFFLINE_PROCESS_TIMEOUT")
    assert reserve(row,run=2,completed=True)==(row,False)
    row.update(reason="REVIEW_OFFLINE_MODEL_CHANGED")
    assert reserve(row,run=3,completed=True)==(row,False)


def test_reported_timeout_resumes_only_after_worker_exit_and_from_saved_segments(monkeypatch):
    row, _ = reserve()
    row["segments"].append({"index": 0})
    row.update(status="BLOCKED", reason="REVIEW_OFFLINE_PROCESS_TIMEOUT", completed_at=NOW.isoformat())
    assert reserve(row, run=2)[1] is False

    monkeypatch.setattr(owner.review, "document", lambda *args: row)
    monkeypatch.setattr(owner, "finished", lambda claim: True)
    wake_calls = []

    def wake(job, generation):
        wake_calls.append((job["request_id"], generation))
        return NOW

    monkeypatch.setattr(owner, "wake", wake)
    state = dict(request_id=JOB["request_id"], voice_engineering=dict(opened_at=NOW.isoformat()))
    owner.supervise(state, JOB, NOW)
    assert state["state"] == "LOCAL_REPAIR_PENDING"
    assert state["reason"] == "CHECKPOINT_TAKEOVER_REQUESTED"
    assert state["owned_recovery"]["deadline_at"] == (NOW + timedelta(minutes=5)).isoformat()
    assert wake_calls == [(JOB["request_id"], 1)]
    owner.supervise(state, JOB, NOW + timedelta(minutes=5))
    assert state["reason"] == "RECOVERY_CONSUMER_UNAVAILABLE"
    assert "überschritten" in project({}, state)

    resumed, acquired = reserve(row, run=2, completed=True)
    assert acquired and resumed["segments"] == row["segments"]
    assert "completed_at" not in resumed
    assert resumed["attempts"][-1]["previous_error"] == row["reason"]
    resumed.update(status="BLOCKED", reason=row["reason"])
    stopped, acquired = reserve(resumed, run=3, completed=True)
    assert not acquired and stopped["reason"] == "REQUEST_OFFLINE_BUDGET_SPENT"


def test_two_watchdogs_cannot_both_start_recognition(monkeypatch):
    lock=Lock(); barrier=Barrier(2); data={}; calls=[]
    monkeypatch.setenv("GITHUB_RUN_ID","5");monkeypatch.setenv("GITHUB_RUN_ATTEMPT","1")
    monkeypatch.setattr(owner.review,"active",lambda j: True)
    def api(repo,path,method="GET",body=None,**kw):
        if method=="GET":
            barrier.wait(timeout=5)
            return None
        with lock:
            if body.get("sha")!=data.get("sha"):
                raise owner.review.RepositoryFailure("CAS",409)
            payload=base64.b64decode(body["content"]); data["sha"]=owner.review.git_blob(payload)
            data["row"]=json.loads(payload)
            return {"content":{"sha":data["sha"]}}
    monkeypatch.setattr(owner.review,"api",api)
    monkeypatch.setattr(owner,"material",lambda *a:b"audio")
    facts={"raw_audio_sha256":JOB["raw_audio_sha256"],"transcript_evidence":{"transcript":"Unabhängige Beobachtung."}}
    monkeypatch.setattr(owner.review,"document",lambda *a:facts)
    monkeypatch.setattr(segments,"run_segments",lambda *a,**kw:calls.append(1) or dict(status="EVIDENCE_CONFLICT",reason="INDEPENDENT_WORDING_UNRESOLVED"))
    job={**JOB,"parent_corroboration_result_sha256":owner.digest(facts)}
    def worker(_):
        try:
            owner.execute({"native_voice_diagnostic":HISTORY},job,{"audio_git_blob":"a","input_git_blob":"b"})
        except owner.review.RepositoryFailure:
            pass
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(worker,range(2)))
    assert calls==[1] and data["row"]["status"]=="EVIDENCE_CONFLICT"


def test_named_assignment_alone_never_counts_as_a_hearing(monkeypatch):
    ticket="https://github.com/private/issues/3"
    issue={"assignees":[{"type":"User","login":"sam"}],"state":"open"}
    rows=[]
    monkeypatch.setattr(owner.review,"api",lambda repo,path:rows if "comments" in path else issue)
    assert owner.accepted_listener(ticket,NOW) is None
    rows.append(dict(user={"login":"sam"},body="TAYVORIQ Hörprüfung übernommen bis 2026-01-01T01:10:00Z",
                     created_at="2026-01-01T00:59:00Z",html_url=ticket+"#comment"))
    assert owner.accepted_listener(ticket,NOW)["reviewer"]=="sam"
    assert owner.accepted_listener(ticket,NOW+timedelta(minutes=11)) is None


def test_poll_does_not_refresh_heartbeat_or_mark_conflicting_result_repaired(monkeypatch):
    row,_=reserve()
    row.update(status="EVIDENCE_CONFLICT",reason="INDEPENDENT_WORDING_UNRESOLVED",completed_at=NOW.isoformat())
    case=dict(opened_at=NOW.isoformat(),ticket_url="https://github.com/private/issues/3")
    monkeypatch.setattr(owner.review,"document",lambda *a:row)
    monkeypatch.setattr(owner,"accepted_listener",lambda *a:None)
    summaries=[]
    for minutes in (1,4):
        state=dict(request_id=JOB["request_id"],voice_engineering=case)
        owner.supervise(state,JOB,NOW+timedelta(minutes=minutes))
        event={}
        text=project(event,state)
        assert state["state"] == "DETERMINISTIC_STOP" and not event["user_action_required"]
        assert state["owned_recovery"]["required_route"] == "REGENERATE_AND_VERIFY_NARRATION"
        assert "Deine Aktion: Keine." in text
        assert "Kein bestätigter Reparaturworker" in text
        assert event["worker_heartbeat_at"]==NOW.isoformat() and event["last_progress_at"]==NOW.isoformat()
        summaries.append((event["happened_at"],event["next_info_at"]))
    assert summaries[0]==summaries[1]


def test_queued_repair_does_not_inherit_previous_run_or_heartbeat(monkeypatch):
    import tayvoriq_voice_candidate as candidate

    row,_=reserve()
    row.update(status="EVIDENCE_CONFLICT",reason="INDEPENDENT_WORDING_UNRESOLVED",completed_at=NOW.isoformat())
    monkeypatch.setattr(owner.review,"document",lambda *args:row)
    monkeypatch.setattr(owner.review,"active",lambda job: True)
    monkeypatch.setattr(candidate,"request_for",lambda job: {})
    monkeypatch.setattr(candidate,"select_plan",lambda *args, **kwargs: {"decision_key":"d"*64,"route":candidate.ROUTE})
    monkeypatch.setattr(candidate,"dispatch",lambda *args: {"status":"QUEUED","queue_at":NOW.isoformat(),
        "deadline_at":(NOW+timedelta(minutes=5)).isoformat()})
    state={"request_id":JOB["request_id"],"voice_engineering":{"opened_at":NOW.isoformat()},
           "contabo_repair":{"diagnostic_state":"VERIFIED"}}
    owner.supervise(state,JOB,NOW)
    assert state["state"]=="LOCAL_REPAIR_PENDING"
    assert "executor_run_id" not in state["owned_recovery"] and state["owned_recovery"]["worker_heartbeat_at"] is None
    assert "Übernahme noch nicht bestätigt" in project({},state)


def test_fixed_pcm_decoder_can_use_only_the_remaining_request_reservation():
    old,_=reserve()
    del old["attempts"][0]["decoder"]
    old.update(status="BLOCKED", reason="REVIEW_OFFLINE_RECOGNIZER_FAILED")
    old["attempts"][0]["reserved_seconds"]=160
    fixed,go=reserve(old,run=8,completed=True)
    assert go and fixed["attempts"][-1]["previous_error"]==old["reason"]
    assert fixed["attempts"][-1]["decoder"]=="ffmpeg-f32le-16khz-v1"
    assert segments.remaining(fixed)>=0
    fixed.update(status="BLOCKED",reason=old["reason"])
    assert not reserve(fixed,run=9,completed=True)[1]


def test_recording_decoder_hands_samples_to_asr_without_reference_text(monkeypatch,tmp_path):
    from types import SimpleNamespace
    from importlib import metadata
    import numpy as np
    from subprocess import CompletedProcess
    refs=[]
    class Model:
        def __init__(self,*args,**kwargs):
            assert kwargs["local_files_only"]
        def transcribe(self,samples,**kwargs):
            assert isinstance(samples,np.ndarray)
            assert "initial_prompt" not in kwargs
            refs.append(samples.size)
            return [SimpleNamespace(start=0,end=.5,text="Blind gehört.",avg_logprob=-.1,no_speech_prob=.01)],None
    monkeypatch.setattr(metadata,"version",lambda name:"1.2.1")
    monkeypatch.setitem(sys.modules,"faster_whisper",SimpleNamespace(WhisperModel=Model))
    monkeypatch.setattr(segments.subprocess,"run",lambda *a,**k:CompletedProcess([],0,np.ones(16000,dtype="<f4").tobytes()))
    (tmp_path/"0000.wav").touch()
    output=tmp_path/"out.jsonl"
    segments.recognize_recording(tmp_path,"pinned-offline-model",output)
    assert refs==[16000] and json.loads(output.read_text())["items"][0]["text"]=="Blind gehört."


def test_imported_report_cannot_pass_quality_or_change_a_single_frame(monkeypatch):
    from tayvoriq_calibrated_native_delivery_v1 import LOCAL_CTA_MODEL_REVISION,LOCAL_CTA_MODEL_HASHES
    raw=io.BytesIO()
    with wave.open(raw,"wb") as out:
        out.setparams((1,2,8000,0,"NONE",""));out.writeframes(b'\x60\x00'*8000)
    pcm=raw.getvalue(); script=b"Es sind nicht zehn."; job={**JOB,"worker_run_id":11,"controller_run_id":10}
    job.update(raw_audio_sha256=owner.review.sha(pcm),input_sha256=owner.review.sha(script))
    monkeypatch.setattr(owner,"material",lambda blob,sha:pcm if blob=="a" else script)
    first=next(segments.pcm_parts(pcm))
    packet=dict(**{k:job[k] for k in owner.review.IDENTITY},status="EVIDENCE_CONFLICT",quality_approved=False,
        model_files=LOCAL_CTA_MODEL_HASHES,model_revision=LOCAL_CTA_MODEL_REVISION,full_human_hearing=False,
        schema="tayvoriq-secondary-offline-evidence-v1",additional_external_provider_calls=0,complete_frames=8000,
        transcript="Es sind zehn.",parts=[dict(index=0,start_frame=0,end_frame=8000,sample_rate=8000,
        audio_sha256=owner.review.sha(first[-1]),items=[dict(start=0,end=.99,text="Es sind zehn.")])])
    case=dict(audio_git_blob="a",input_git_blob="b")
    assert owner.secondary_conflict(job,case,packet)["quality_approved"] is False
    with pytest.raises(ValueError):
        owner.secondary_conflict(job,case,{**packet,"status":"EVIDENCE_MATCH"})
    packet["parts"][0]["end_frame"]-=1
    with pytest.raises(ValueError,match="FRAMES_CHANGED"):
        owner.secondary_conflict(job,case,packet)
