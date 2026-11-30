"""Private execution and public supervision of a retained-audio fallback."""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import re

import tayvoriq_segmented_voice as segment
from tayvoriq_native_voice_diagnostic_job import client, digest, next_tick, require
import tayvoriq_voice_engineering_review as review

WORKFLOW = "tayvoriq-voice-engineering-review.yml"
ALLOWED = {"AUDIT_REPAIR_RUNNING", "EXTERNAL_BLOCKER", "DETERMINISTIC_STOP", "LOCAL_REPAIR_PENDING", "VOICE_REPAIR_RUNNING"}
CREW = "tayvoriq-agent-orchestrator-v2"
PRODUCTION_FOLLOWUP = {"INDEPENDENT_WORDING_UNRESOLVED": "REGENERATE_AND_VERIFY_NARRATION",
                       "DURATION_WORKER_REQUIRED": "REPAIR_AND_VERIFY_NARRATION_DURATION",
                       "SCOPED_VOICE_WORKER_REQUIRED": "REPAIR_AND_VERIFY_NARRATION",
                       "CHECKPOINT_IMPORT_REQUIRED": "IMPORT_VERIFIED_NARRATION_CHECKPOINT"}


def clock():
    return datetime.now(timezone.utc)


def finished(claim):
    path = f"actions/runs/{claim['run_id']}/attempts/{claim['run_attempt']}"
    run = review.api(review.STUDIO, path)
    require(run.get("id") == claim["run_id"] and run.get("run_attempt") == claim["run_attempt"]
            and run.get("path") == ".github/workflows/" + WORKFLOW, "REVIEW_EXECUTOR_BINDING_CHANGED")
    return run["status"] == "completed"


def material(blob, expected):
    row = review.api(review.STUDIO, "git/blobs/" + blob)
    require(row.get("sha") == blob and row.get("encoding") == "base64", "REVIEW_MEDIA_CHANGED")
    data = base64.b64decode(row["content"])
    require(review.sha(data) == expected, "REVIEW_MEDIA_CHANGED")
    return data


def execute(state, job, case):
    path = segment.ledger_path(job["request_id"])
    stored = review.api(review.STUDIO, "contents/" + path, optional=True)
    old = json.loads(base64.b64decode(stored["content"])) if stored else None
    expected = stored["sha"] if stored else None
    row, acquired = segment.reserve(job, old, run=int(os.environ["GITHUB_RUN_ID"]),
        attempt=int(os.environ["GITHUB_RUN_ATTEMPT"]), now=clock(),
        historical=state.get("native_voice_diagnostic") or {}, previous_finished=finished)

    def save(value):
        nonlocal expected
        require(review.active(job), "REVIEW_SUPERSEDED")
        body = dict(branch="main", message="Record bound offline speech evidence",
                    content=base64.b64encode(review.json_bytes(value)).decode())
        if expected:
            body["sha"] = expected
        # A failed compare-and-swap ends this worker. Only the current owner can write its result.
        result = review.api(review.STUDIO, "contents/" + path, method="PUT", body=body)
        expected = result["content"]["sha"]
        require(review.git_blob(review.json_bytes(value)) == expected, "REVIEW_WRITE_UNCONFIRMED")

    if not acquired:
        if row != old:
            save(row)
        return
    save(row)
    try:
        audio = material(case["audio_git_blob"], job["raw_audio_sha256"])
        script = material(case["input_git_blob"], job["input_sha256"]).decode()
        other = review.document(review.STUDIO, "run-status/native-voice-corroborations/" +
                                job["parent_corroboration_key"] + ".json")
        require(other and digest(other) == job["parent_corroboration_result_sha256"]
                and other["raw_audio_sha256"] == job["raw_audio_sha256"], "REVIEW_PARENT_EVIDENCE_CHANGED")
        deadline = datetime.fromisoformat(row["attempts"][-1]["deadline_at"])

        def checkpoint(value):
            value["worker_heartbeat_at"] = clock().isoformat()
            save(value)

        result = segment.run_segments(audio, script, other["transcript_evidence"]["transcript"], row,
                                      deadline=deadline, clock=clock, checkpoint=checkpoint)
    except (KeyError, ValueError, OSError, RuntimeError) as exc:
        if isinstance(exc, review.RepositoryFailure):
            raise
        reason = str(exc) if re.fullmatch(r"REVIEW_[A-Z_]+", str(exc)) else "REVIEW_OFFLINE_ENVIRONMENT_FAILED"
        result = dict(status="BLOCKED", reason=reason)
    row.update(**result, completed_at=clock().isoformat())
    save(row)


def accepted_listener(ticket, now):
    number = ticket.rsplit("/", 1)[-1]
    require(number.isdecimal(), "REVIEW_ISSUE_UNCONFIRMED")
    issue = review.api(review.STUDIO, "issues/" + number)
    users = {u["login"] for u in issue.get("assignees", []) if u.get("type") == "User"}
    if users and issue.get("state") == "open":
        comments = review.api(review.STUDIO, "issues/" + number + "/comments?per_page=100")
        for c in reversed(comments):
            m = re.fullmatch(r"TAYVORIQ Hörprüfung übernommen bis (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)\s*", c.get("body") or "")
            if not m or c["user"]["login"] not in users:
                continue
            until = datetime.fromisoformat(m[1].replace("Z","+00:00"))
            accepted = datetime.fromisoformat(c["created_at"].replace("Z","+00:00"))
            if accepted <= now < until <= accepted + timedelta(hours=24):
                return dict(reviewer=c["user"]["login"], deadline_at=until.isoformat(), receipt=c["html_url"])
    return None


def wake(job, generation):
    key = digest([segment.ROUTE, job["request_id"], generation])
    path = ".automation/voice-recovery/" + key + ".json"
    packet = {k:job[k] for k in review.IDENTITY}
    packet.update(route=segment.ROUTE, takeover=generation)
    read, create = client(os.environ.get("VOICE_ENGINEERING_WAKE_TOKEN", ""))
    previous = read(path)
    if not previous:
        try:
            create(path, packet)
        except OSError:
            if not read(path):
                raise
        previous = read(path)
    require(previous and previous["document"] == packet and previous["committed_at"], "REVIEW_WAKEUP_UNCONFIRMED")
    return datetime.fromisoformat(previous["committed_at"])


def supervise(state, job, now):
    case = state["voice_engineering"]
    ledger = review.document(review.STUDIO, segment.ledger_path(job["request_id"]))
    outcome = dict(owner=CREW, last_polled_at=now.isoformat(), worker_heartbeat_at=None,
                   last_progress_at=case["opened_at"], next_check_at=next_tick(now),
                   route=segment.ROUTE, provider_calls=0, expected_evidence="Zeitmarkierter Volltext der gesicherten Aufnahme")
    stage, reason = "EXTERNAL_BLOCKER", "REVIEWER_ACCEPTANCE_REQUIRED"
    if ledger and (ledger.get("route") != segment.ROUTE or
            any(ledger.get(k) != job[k] for k in ("request_id","source_context_sha256","decision_key","raw_audio_sha256","input_sha256"))):
        reason = "REQUEST_OFFLINE_BUDGET_BOUND"
    elif case.get("followup_kind"):
        reason = ("DURATION_WORKER_REQUIRED" if case["followup_kind"] == "NATIVE_DURATION_ENGINEERING"
                  else "SCOPED_VOICE_WORKER_REQUIRED")
    elif ledger:
        claims = ledger["attempts"]
        claim = claims[-1]
        outcome.update(attempts_used=len(claims), executor_run_id=claim["run_id"], deadline_at=claim["deadline_at"],
                       worker_heartbeat_at=ledger.get("worker_heartbeat_at"), segments_verified=len(ledger["segments"]),
                       last_progress_at=ledger.get("completed_at") or ledger.get("last_progress_at") or case["opened_at"],
                       seconds_reserved=sum(c["reserved_seconds"] for c in claims))
        status = ledger.get("status")
        if status != "RUNNING":
            outcome.pop("deadline_at", None)
        if status == "RUNNING" or segment.checkpoint_timeout(ledger):
            if finished(claim):
                if len(claims) < segment.MAX_STARTS and segment.remaining(ledger) > 0:
                    at = wake(job, len(claims))
                    acceptance_deadline = at + timedelta(minutes=5)
                    stage, reason = "LOCAL_REPAIR_PENDING", "CHECKPOINT_TAKEOVER_REQUESTED"
                    outcome.update(queue_at=at.isoformat(), deadline_at=acceptance_deadline.isoformat())
                    if now >= acceptance_deadline:
                        stage, reason = "EXTERNAL_BLOCKER", "RECOVERY_CONSUMER_UNAVAILABLE"
                else:
                    reason = "REQUEST_OFFLINE_BUDGET_SPENT"
            elif now < datetime.fromisoformat(claim["deadline_at"]):
                stage, reason = "AUDIT_REPAIR_RUNNING", "SEGMENTED_ASR_ACCEPTED"
                outcome["next_check_at"] = min(datetime.fromisoformat(outcome["next_check_at"]),
                                               datetime.fromisoformat(claim["deadline_at"])).isoformat()
            else:
                reason = "OFFLINE_EXECUTOR_OVERDUE"
        elif status == "EVIDENCE_MATCH":
            reason = ("DURATION_WORKER_REQUIRED" if not case["minimum_seconds"] <= case["duration_seconds"] <= case["maximum_seconds"]
                      else "CHECKPOINT_IMPORT_REQUIRED")
        else:
            reason = ledger["reason"]
            secondary = case.get("secondary_check") or {}
            if (secondary.get("status") == "EVIDENCE_CONFLICT" and secondary.get("quality_approved") is False
                    and secondary.get("raw_audio_sha256") == job["raw_audio_sha256"] and secondary.get("segments",0)>0):
                outcome.update(segments_verified=secondary["segments"], last_progress_at=secondary["observed_at"],
                               alternate_evidence_sha256=secondary["packet_sha256"])
                reason = "INDEPENDENT_WORDING_UNRESOLVED"
    else:
        at = wake(job, 0)
        stage, reason = "LOCAL_REPAIR_PENDING", "OFFLINE_WORKER_REQUESTED"
        outcome["queue_at"] = at.isoformat()
        outcome["deadline_at"] = (at + timedelta(minutes=5)).isoformat()
        if now >= at + timedelta(minutes=5):
            stage, reason = "EXTERNAL_BLOCKER", "RECOVERY_CONSUMER_UNAVAILABLE"
    if stage == "EXTERNAL_BLOCKER" and reason in {"REVIEWER_ACCEPTANCE_REQUIRED", "INDEPENDENT_WORDING_UNRESOLVED",
            "REVIEW_OFFLINE_ENGINE_UNAVAILABLE","REVIEW_OFFLINE_RECOGNIZER_FAILED","REVIEW_OFFLINE_PROCESS_TIMEOUT",
            "REVIEW_OFFLINE_ENVIRONMENT_FAILED","REQUEST_OFFLINE_BUDGET_SPENT"}:
        listener = case.get("listener_receipt")
        if (listener and listener.get("reviewer") and
                str(listener.get("receipt") or "").startswith(case["ticket_url"] + "#issuecomment-") and
                datetime.fromisoformat(listener["deadline_at"]) > now):
            outcome.update(listener)
            stage, reason = "LOCAL_REPAIR_PENDING", "NAMED_LISTENER_ACCEPTED"
            outcome["next_check_at"] = min(datetime.fromisoformat(outcome["next_check_at"]),
                                           datetime.fromisoformat(listener["deadline_at"])).isoformat()
    if stage == "EXTERNAL_BLOCKER" and reason in PRODUCTION_FOLLOWUP:
        stage = "DETERMINISTIC_STOP"
        outcome["required_route"] = PRODUCTION_FOLLOWUP[reason]
        if reason != "CHECKPOINT_IMPORT_REQUIRED" and state.get("contabo_repair", {}).get("diagnostic_state") == "VERIFIED":
            import tayvoriq_voice_candidate as candidate
            try:
                plan = candidate.select_plan(job, case, candidate.request_for(job), verify_worker=False)
                if plan and review.active(job):
                    receipt = candidate.dispatch(plan, now)
                    normalized = {"QUEUED": "LOCAL_REPAIR_PENDING", "RUNNING": "VOICE_REPAIR_RUNNING"}
                    stage = normalized.get(receipt["status"], "DETERMINISTIC_STOP")
                    reason = "VOICE_CANDIDATE_" + receipt["status"].removeprefix("CANDIDATE_")
                    outcome.update(candidate=receipt, candidate_decision_key=plan["decision_key"], route=plan["route"])
                    outcome.pop("deadline_at", None)
                    outcome.pop("executor_run_id", None)
                    outcome["worker_heartbeat_at"] = None
                    if receipt.get("run_id"):
                        outcome["executor_run_id"] = receipt["run_id"]
                    if stage in normalized.values():
                        outcome["deadline_at"] = receipt["deadline_at"]
                    if receipt.get("queue_at"):
                        outcome["queue_at"] = receipt["queue_at"]
                    outcome["last_progress_at"] = receipt.get("completed_at") or receipt.get("started_at") or outcome["last_progress_at"]
            except (OSError, KeyError, ValueError, TypeError) as error:
                reason = "VOICE_CANDIDATE_HANDOFF_UNCONFIRMED"
                code = str(error)
                outcome["handoff_error"] = code if re.fullmatch(r"(?:VOICE_CANDIDATE|REVIEW|GITHUB)_[A-Z0-9_]+", code) else type(error).__name__
                if isinstance(error, review.RepositoryFailure):
                    outcome["handoff_stage"] = error.stage
    outcome.update(state=stage, reason=reason)
    state.update(state=stage, reason=reason, owned_recovery=outcome, next_check_at=outcome["next_check_at"])


def secondary_conflict(job, case, packet):
    """Import only negative evidence from another execution environment. This path cannot pass a gate."""
    from tayvoriq_calibrated_native_delivery_v1 import LOCAL_CTA_MODEL_REVISION, LOCAL_CTA_MODEL_HASHES
    require(packet.get("schema") == "tayvoriq-secondary-offline-evidence-v1"
            and all(packet.get(k) == job[k] for k in review.IDENTITY)
            and packet.get("model_revision") == LOCAL_CTA_MODEL_REVISION
            and packet.get("model_files") == LOCAL_CTA_MODEL_HASHES
            and packet.get("status") == "EVIDENCE_CONFLICT" and packet.get("quality_approved") is False
            and packet.get("full_human_hearing") is False and packet.get("additional_external_provider_calls") == 0,
            "REVIEW_SECONDARY_BINDING_CHANGED")
    raw = material(case["audio_git_blob"],job["raw_audio_sha256"])
    script = material(case["input_git_blob"],job["input_sha256"]).decode()
    observed=[]
    count=0
    for (start,end,rate,pcm), row in zip(segment.pcm_parts(raw),packet["parts"],strict=True):
        require(row["index"]==count and (row["start_frame"],row["end_frame"],row["sample_rate"])==(start,end,rate)
                and review.sha(pcm)==row["audio_sha256"]
                and isinstance(row["items"],list), "REVIEW_SECONDARY_FRAMES_CHANGED")
        for item in row["items"]:
            require(isinstance(item["text"],str) and 0<=item["start"]<=item["end"]<=(end-start)/rate+.05,
                    "REVIEW_SECONDARY_TIMING_CHANGED")
            observed.append(item["text"].strip())
        count+=1
    transcript=" ".join(observed).strip()
    require(count>0 and transcript and transcript==packet.get("transcript") and packet["complete_frames"]==end
            and segment.surface(script)!=segment.surface(transcript), "REVIEW_SECONDARY_CONFLICT_UNCONFIRMED")
    return dict(status="EVIDENCE_CONFLICT",segments=count,complete_frames=end,raw_audio_sha256=job["raw_audio_sha256"],
                observed_at=clock().isoformat(),packet_sha256=digest(packet),quality_approved=False)
