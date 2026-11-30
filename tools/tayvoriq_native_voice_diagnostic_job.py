"""Queue a bounded check of retained audio without reopening production claims."""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

REPOSITORY = "mojo72549-arch/shorts-agent-studio"
ACTION = "CONTABO_VOICE_DIAGNOSTIC"
SCHEMA = "tayvoriq-native-voice-diagnostic-job-v1"
RESULT_SCHEMA = "tayvoriq-native-voice-diagnostic-result-v1"
OPERATION_VERSION = "retained-native-offline-v1"
OWNER = "tayvoriq-agent-orchestrator-v2"
IDENTITY = ("request_id", "source_context_sha256", "controller_run_id", "worker_run_id",
            "worker_run_attempt", "artifact_id", "artifact_digest", "raw_audio_sha256",
            "input_sha256", "implementation_sha", "decision_key", "operation_version")
SAFE_ERRORS = {"OFFLINE_MODEL_MISSING", "MODEL_PREFLIGHT_FAILED", "MODEL_DOWNLOAD_FAILED",
               "ASR_TIMEOUT", "ASR_FAILED", "ARTIFACT_UNAVAILABLE", "ARTIFACT_HASH_MISMATCH",
               "AUDIO_BINDING_MISMATCH", "INPUT_BINDING_MISMATCH", "RESULT_BINDING_MISMATCH",
               "DIAGNOSTIC_ATTEMPTS_EXHAUSTED", "DIAGNOSTIC_RESULT_UNVERIFIED"}
SAFE_ERRORS |= {"DIAGNOSTIC_EXECUTION_FAILED", "DIAGNOSTIC_TRANSIENT_EXECUTION_FAILURE",
    "DIAGNOSTIC_ARCHIVE_CHANGED", "DIAGNOSTIC_ARCHIVE_INVALID", "DIAGNOSTIC_ARTIFACT_BINDING_CHANGED",
    "DIAGNOSTIC_MODEL_HASH_MISMATCH", "DIAGNOSTIC_RUNTIME_UNAVAILABLE", "DIAGNOSTIC_ASR_MODEL_CHANGED"}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                    ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def require(condition, code):
    if not condition:
        raise ValueError(code)


def queue_path(job):
    return ".automation/native-voice-diagnostics/" + job["decision_key"] + ".json"


def result_path(job):
    return "run-status/native-voice-diagnostics/" + job["decision_key"] + ".json"


def project_environment_failure(report, request, *, controller, worker, attempt, implementation, artifact, artifact_digest):
    """Expose one known safe cause only from an already verified terminal report."""
    try:
        native = report["native_voice_failure"]
        proof = native["utterance_completeness"]
        binding = {"request_id": request["request_id"], "source_context_sha256": request["source_context_sha256"],
                   "controller_run_id": controller, "worker_run_id": worker, "worker_run_attempt": attempt}
        hashes = {"raw_audio_sha256": native["files"]["voice_chatterbox_raw.wav"]["sha256"],
                  "input_sha256": native["files"]["voice_chatterbox_input.txt"]["sha256"]}
        require(native.get("schema") == "tayvoriq-rejected-native-voice-diagnostic-v1"
                and native.get("implementation_sha") == implementation and native.get("production_state") == "FAILED"
                and native.get("quality_approved") is False and native.get("quality_gates_weakened") is False
                and native.get("error", {}).get("message") == report.get("reason")
                and proof.get("schema") == "tayvoriq-native-utterance-completeness-v1"
                and proof.get("status") == "UNVERIFIED" and proof.get("diagnostic_only") is True
                and proof.get("quality_approved") is False and proof.get("quality_gates_weakened") is False
                and proof.get("rate_recalibration_allowed") is False
                and proof.get("reason") == "ValueError:NATIVE_COMPLETENESS_OFFLINE_MODEL_MISSING"
                and all(str(row.get(key)) == str(value) for row in (native, proof) for key, value in binding.items())
                and all(re.fullmatch(r"[a-f0-9]{64}", str(value)) and proof.get(key) == value
                        for key, value in hashes.items()), "NATIVE_DIAGNOSTIC_ENVIRONMENT_UNVERIFIED")
        return {"voice_completeness_error_code": "OFFLINE_MODEL_MISSING",
                "native_voice_diagnostic_binding": {**binding, **hashes, "artifact_id": artifact,
                    "artifact_digest": artifact_digest, "implementation_sha": implementation}}
    except (KeyError, TypeError, AttributeError, ValueError):
        return {}


def build_job(repair):
    if not (repair.get("state") == "RECOVERY_EXHAUSTED"
            and repair.get("repair_kind") == "NATIVE_SPEECH_COMPLETENESS_REPAIR"
            and repair.get("attempt_used") is True and repair.get("diagnostic_state") == "VERIFIED"
            and repair.get("voice_completeness_state") == "UNVERIFIED"
            and repair.get("voice_completeness_error_code") == "OFFLINE_MODEL_MISSING"
            and repair.get("quality_gates_weakened") is False):
        return None
    evidence = repair.get("native_voice_diagnostic_binding") or {}
    core = {"schema": SCHEMA, "operation_version": OPERATION_VERSION, "state": "PENDING",
            "diagnostic_only": True, "voice_generation_calls": 0, "quality_approved": False,
            "audio_mutated": False, "quality_gates_weakened": False, "maximum_diagnostic_attempts": 2,
            **{key: evidence.get(key) for key in IDENTITY[:-2]}}
    for key in ("request_id", "source_context_sha256", "controller_run_id", "worker_run_id", "implementation_sha"):
        require(core[key] == repair.get(key), "NATIVE_DIAGNOSTIC_PLAN_BINDING_MISMATCH")
    for key in ("artifact_id", "artifact_digest", "worker_run_attempt"):
        require(core[key] == (repair.get("failure_evidence") or {}).get(key),
                "NATIVE_DIAGNOSTIC_PLAN_EVIDENCE_MISMATCH")
    job = {**core, "decision_key": digest({key: core[key] for key in IDENTITY if key != "decision_key"})}
    validate_job(job)
    return job


def validate_job(job):
    expected = set(IDENTITY) | {"schema", "state", "diagnostic_only", "voice_generation_calls",
                              "quality_approved", "audio_mutated", "quality_gates_weakened", "maximum_diagnostic_attempts"}
    require(isinstance(job, dict) and set(job) == expected and job.get("schema") == SCHEMA
            and job.get("operation_version") == OPERATION_VERSION and job.get("state") == "PENDING",
            "NATIVE_DIAGNOSTIC_JOB_INVALID")
    require(job.get("diagnostic_only") is True and job.get("voice_generation_calls") == 0
            and type(job.get("voice_generation_calls")) is int
            and type(job.get("maximum_diagnostic_attempts")) is int and job["maximum_diagnostic_attempts"] == 2
            and all(job.get(key) is False for key in ("quality_approved", "audio_mutated", "quality_gates_weakened")),
            "NATIVE_DIAGNOSTIC_SCOPE_INVALID")
    require(bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", str(job["request_id"]))),
            "NATIVE_DIAGNOSTIC_REQUEST_INVALID")
    for key in ("controller_run_id", "worker_run_id", "worker_run_attempt", "artifact_id"):
        require(type(job[key]) is int and job[key] > 0, "NATIVE_DIAGNOSTIC_IDENTIFIER_INVALID")
    for key in ("source_context_sha256", "raw_audio_sha256", "input_sha256", "decision_key"):
        require(bool(re.fullmatch(r"[a-f0-9]{64}", str(job[key]))), "NATIVE_DIAGNOSTIC_HASH_INVALID")
    require(bool(re.fullmatch(r"[a-f0-9]{40}", str(job["implementation_sha"])))
            and bool(re.fullmatch(r"sha256:[a-f0-9]{64}", str(job["artifact_digest"]))),
            "NATIVE_DIAGNOSTIC_PROVENANCE_INVALID")
    require(job["decision_key"] == digest({key: job[key] for key in IDENTITY if key != "decision_key"}),
            "NATIVE_DIAGNOSTIC_DECISION_KEY_INVALID")


def next_tick(now):
    """Planned five-minute consumer tick, only exposed after queue acceptance."""
    instant = now.astimezone(timezone.utc)
    return (instant.replace(second=0, microsecond=0) + timedelta(minutes=5 - instant.minute % 5)).isoformat()


def utc_timestamp(value):
    """Return a timestamp only when the immutable evidence supplied UTC."""
    try:
        instant = datetime.fromisoformat(value)
        if instant.tzinfo is not None and instant.utcoffset() == timedelta(0):
            return instant.astimezone(timezone.utc).isoformat()
    except (ValueError, TypeError):
        pass
    return None


def evidence_times(value):
    result = {key: parsed for key in ("started_at", "completed_at", "checked_at")
              if (parsed := utc_timestamp(value.get(key))) is not None}
    if result.get("started_at") and result.get("completed_at"):
        if datetime.fromisoformat(result["completed_at"]) < datetime.fromisoformat(result["started_at"]):
            return {}
    return result


def retain_queue_time(observation, previous):
    """A confirmed immutable commit time survives temporary metadata outages."""
    if (isinstance(observation, dict) and isinstance(previous, dict)
            and observation.get("queue_verified") is True and previous.get("queue_verified") is True
            and re.fullmatch(r"[a-f0-9]{64}", str(observation.get("decision_key")))
            and re.fullmatch(r"[a-f0-9]{40}", str(observation.get("queue_blob_sha")))
            and observation.get("decision_key") == previous.get("decision_key")
            and observation.get("queue_blob_sha") == previous.get("queue_blob_sha")):
        saved = utc_timestamp(previous.get("queued_at"))
        if saved is not None:
            observation["queued_at"] = saved
    return observation


def queue_commit_time(path, blob_sha, token):
    """Bind a queue's creation time to its only path commit and exact Git blob.

    Missing commit visibility or a mutable history produces an honest null.
    A reconciliation timestamp is never substituted for the accepted event.
    """
    if not re.fullmatch(r"\.automation/(?:native-voice-(?:diagnostics|corroborations|adjudications)|voice-(?:recovery|candidates))/[a-f0-9]{64}\.json", path):
        return None
    headers = {"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
               "User-Agent": "tayvoriq-native-diagnostic-owner"}
    def get(suffix):
        with urlopen(Request("https://api.github.com/repos/" + REPOSITORY + suffix, headers=headers), timeout=15) as response:
            payload = response.read(2 * 1024 * 1024 + 1)
        require(len(payload) <= 2 * 1024 * 1024, "NATIVE_DIAGNOSTIC_COMMIT_TOO_LARGE")
        return json.loads(payload)
    try:
        commits = get("/commits?sha=main&per_page=2&path=" + quote(path, safe=""))
        if not isinstance(commits, list) or len(commits) != 1:
            return None
        commit = commits[0]
        if not re.fullmatch(r"[a-f0-9]{40}", str(commit.get("sha"))):
            return None
        stamp = utc_timestamp(commit["commit"]["committer"]["date"])
        if stamp is None:
            return None
        record = get("/contents/" + path + "?ref=" + commit["sha"])
        raw = base64.b64decode("".join(record["content"].split()), validate=True)
        actual = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
        if record.get("sha") == blob_sha == actual and record.get("encoding") == "base64":
            return stamp
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def summarize_result(job, value):
    from tayvoriq_calibrated_native_delivery_v1 import (
        LOCAL_CTA_MODEL, LOCAL_CTA_MODEL_REVISION, LOCAL_CTA_MODEL_HASHES, LOCAL_CTA_ASR_VERSION)
    require(isinstance(value, dict) and value.get("schema") == RESULT_SCHEMA
            and all(type(value.get(key)) is type(job[key]) and value.get(key) == job[key] for key in IDENTITY),
            "NATIVE_DIAGNOSTIC_RESULT_BINDING_MISMATCH")
    require(value.get("diagnostic_only") is True and value.get("voice_generation_calls") == 0
            and type(value.get("voice_generation_calls")) is int
            and all(value.get(key) is False for key in ("quality_approved", "audio_mutated", "quality_gates_weakened")),
            "NATIVE_DIAGNOSTIC_RESULT_SCOPE_INVALID")
    status = value.get("status")
    require(status in {"RUNNING", "RETRY_PENDING", "COMPLETED", "BLOCKED"}
            and all(type(value.get(key)) is int and value[key] > 0
                    for key in ("executor_run_id", "executor_run_attempt")), "NATIVE_DIAGNOSTIC_RESULT_STATUS_INVALID")
    summary = {"status": status, "executor_run_id": value["executor_run_id"],
               "executor_run_attempt": value["executor_run_attempt"], "result_content_sha256": digest(value),
               **evidence_times(value)}
    if status == "RETRY_PENDING":
        checked = datetime.fromisoformat(value.get("checked_at", ""))
        due = datetime.fromisoformat(value.get("next_check_at", ""))
        require(checked.tzinfo is not None and due.tzinfo is not None
                and timedelta(0) < due - checked <= timedelta(minutes=6)
                and isinstance(value.get("attempts"), list) and 0 < len(value["attempts"]) < job["maximum_diagnostic_attempts"],
                "NATIVE_DIAGNOSTIC_RETRY_TIME_INVALID")
        summary.update(next_check_at=due.astimezone(timezone.utc).isoformat(),
                       decision_required="RETRY_BOUND_READ_ONLY_DIAGNOSTIC")
    if status == "BLOCKED":
        summary.update(error_code=value.get("error_code") if value.get("error_code") in SAFE_ERRORS else "DIAGNOSTIC_RESULT_UNVERIFIED",
                       decision_required="RESTORE_BOUND_DIAGNOSTIC_EXECUTION")
    if status == "COMPLETED":
        model = value.get("model_preflight") or {}
        require(model.get("model") == LOCAL_CTA_MODEL and model.get("revision") == LOCAL_CTA_MODEL_REVISION
                and model.get("hashes") == LOCAL_CTA_MODEL_HASHES and model.get("faster_whisper_version") == LOCAL_CTA_ASR_VERSION,
                "NATIVE_DIAGNOSTIC_RESULT_MODEL_INVALID")
        proof = value.get("utterance_completeness") or {}
        require(proof.get("schema") == "tayvoriq-native-utterance-completeness-v1"
                and proof.get("diagnostic_only") is True and proof.get("quality_approved") is False
                and proof.get("quality_gates_weakened") is False
                and proof.get("rate_recalibration_allowed") is False
                and proof.get("raw_audio_sha256") == job["raw_audio_sha256"]
                and proof.get("input_sha256") == job["input_sha256"]
                and proof.get("source_context_sha256") == job["source_context_sha256"]
                and all(str(proof.get(key)) == str(job[key]) for key in
                        ("request_id", "controller_run_id", "worker_run_id", "worker_run_attempt")),
                "NATIVE_DIAGNOSTIC_UTTERANCE_BINDING_INVALID")
        from tayvoriq_contabo_terminal_failure import native_utterance_status
        report = {"native_voice_failure": {**{key: job[key] for key in
            ("request_id", "source_context_sha256", "controller_run_id", "worker_run_id", "worker_run_attempt", "implementation_sha")},
            "files": {"voice_chatterbox_raw.wav": {"sha256": job["raw_audio_sha256"]},
                      "voice_chatterbox_input.txt": {"sha256": job["input_sha256"]}},
            "editorial_checkpoint_contract": {key: proof.get(key) for key in
                ("script_sha256", "spoken_text_sha256", "source_context_sha256")}, "utterance_completeness": proof}}
        completeness = native_utterance_status(report, job, controller=job["controller_run_id"], worker=job["worker_run_id"],
                                               attempt=job["worker_run_attempt"], implementation=job["implementation_sha"])
        summary.update(voice_completeness_state=completeness,
            decision_required={"COMPLETE": "VERIFY_NATIVE_DURATION_FIX", "INCOMPLETE": "VERIFY_SOURCE_BOUND_UTTERANCE_REPAIR"}.get(
                completeness, "RESOLVE_RETAINED_UTTERANCE_UNCERTAINTY"))
    return summary


def observe(job, read_file, *, now=None):
    validate_job(job)
    clock = now or datetime.now(timezone.utc)
    queue = read_file(queue_path(job))
    if queue is None:
        return {"status": "NOT_QUEUED", "decision_key": job["decision_key"], "queue_verified": False, "next_check_at": None}
    validate_job(queue["document"])
    require(queue["document"] == job, "NATIVE_DIAGNOSTIC_QUEUE_BINDING_MISMATCH")
    result = {"status": "QUEUED", "decision_key": job["decision_key"], "queue_verified": True, "queue_path": queue_path(job),
              "queue_blob_sha": queue["sha"], "queued_at": utc_timestamp(queue.get("committed_at")),
              "next_check_at": next_tick(clock), "decision_owner": OWNER}
    document = read_file(result_path(job))
    if document is not None:
        result.update(summarize_result(job, document["document"]))
        if result["status"] in {"COMPLETED", "BLOCKED"}:
            result["next_check_at"] = None
    return result


def enqueue(job, read_file, create_file, *, now=None):
    """An accepted immutable queue IS the work item; no reserve/dispatch gap."""
    validate_job(job)
    if read_file(queue_path(job)) is None:
        try:
            create_file(queue_path(job), job)
        except (HTTPError, OSError):
            # A lost PUT response may still have committed. Re-read before failing.
            if read_file(queue_path(job)) is None:
                raise
    result = observe(job, read_file, now=now)
    require(result["queue_verified"], "NATIVE_DIAGNOSTIC_QUEUE_NOT_CONFIRMED")
    return result


def client(token):
    def call(path, payload=None):
        require(bool(token), "NATIVE_DIAGNOSTIC_CREDENTIAL_UNAVAILABLE")
        request = Request("https://api.github.com/repos/" + REPOSITORY + "/contents/" + path,
            data=json.dumps(payload).encode() if payload is not None else None,
            method="PUT" if payload is not None else "GET", headers={"Authorization": "Bearer " + token,
                "Accept": "application/vnd.github+json", "User-Agent": "tayvoriq-native-diagnostic-owner",
                "Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=20) as response:
                value = json.load(response)
        except HTTPError as error:
            if error.code == 404 and payload is None:
                return None
            raise
        if payload is not None:
            return value
        require(value.get("encoding") == "base64" and value.get("type") == "file"
                and value.get("size", 0) <= 1024 * 1024, "NATIVE_DIAGNOSTIC_REMOTE_FILE_INVALID")
        return {"document": json.loads(base64.b64decode(value["content"], validate=False)), "sha": value["sha"],
                "committed_at": queue_commit_time(path, value["sha"], token) if path.startswith(".automation/") else None}
    def create(path, job):
        return call(path, {"branch": "main", "message": "Queue retained voice diagnosis " + job["decision_key"],
            "content": base64.b64encode((json.dumps(job, ensure_ascii=False, indent=2) + "\n").encode()).decode()})
    return call, create


def main():
    path = Path("/tmp/tayvoriq-lifecycle-decision.json")
    result = json.loads(path.read_text())
    require(result.get("action") == ACTION, "NATIVE_DIAGNOSTIC_ACTION_INVALID")
    job = build_job(result["contabo_repair"])
    require(job and job == result.get("native_voice_diagnostic_job"), "NATIVE_DIAGNOSTIC_DISPATCH_PLAN_CHANGED")
    try:
        result["native_voice_diagnostic"] = enqueue(job, *client(os.environ.get("GH_TOKEN", "")))
        result["state"] = "DIAGNOSTIC_" + {"COMPLETED": "COMPLETE", "RETRY_PENDING": "QUEUED"}.get(result["native_voice_diagnostic"]["status"], result["native_voice_diagnostic"]["status"])
        result.update(action="NONE", reason="RETAINED_AUDIO_" + result["state"],
                      next_check_at=result["native_voice_diagnostic"].get("next_check_at"))
    except (HTTPError, OSError, KeyError, ValueError, TypeError):
        result.update(state="DIAGNOSTIC_BLOCKED", reason="NATIVE_DIAGNOSTIC_QUEUE_UNCONFIRMED", next_check_at=None)
        result["native_voice_diagnostic"] = {"status": "UNCONFIRMED", "queue_verified": False,
                                             "decision_key": job["decision_key"], "next_check_at": None, "decision_owner": OWNER}
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
        raise SystemExit("NATIVE_DIAGNOSTIC_QUEUE_UNCONFIRMED") from None
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print("NATIVE_DIAGNOSTIC_QUEUE_CONFIRMED:" + job["decision_key"])


if __name__ == "__main__":
    main()
