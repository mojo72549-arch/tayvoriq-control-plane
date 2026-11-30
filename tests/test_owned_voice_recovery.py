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
        assert state["state"]=="EXTERNAL_BLOCKER" and event["user_action_required"]
        assert "Kein bestätigter Reparaturworker" in text
        assert event["worker_heartbeat_at"]==NOW.isoformat() and event["last_progress_at"]==NOW.isoformat()
        summaries.append((event["happened_at"],event["next_info_at"]))
    assert summaries[0]==summaries[1]
