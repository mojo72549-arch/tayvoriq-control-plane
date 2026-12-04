"""Own one request-bound repair of a rejected TikTok narration ending."""
from __future__ import annotations

import json
import hashlib
import os
from datetime import datetime, timezone
from pathlib import Path
import re
from urllib.error import HTTPError

from tayvoriq_native_voice_diagnostic_job import client, digest, next_tick, require

ACTION = "CONTABO_TIKTOK_CTA_REPAIR"
SCHEMA = "tayvoriq-tiktok-cta-repair-v1"
RESULT = "tayvoriq-tiktok-cta-repair-result-v1"
RUNTIME = "contabo-python-3.11.18"
CALIBRATED = "contabo-chatterbox-v3-de-cfg030"
PLAIN = "contabo-chatterbox-v3-de-plain-cta"
REJECTED_CTA = "Folge dem Kanal für verifizierte Einordnung und konkrete Schritte."
PLAIN_CTA = "Folge uns für Fakten und Tipps."
RESTART = "PRE_VOICE_CTA_RESTART"
QUEUE = ".automation/tiktok-cta-repairs/"
RECEIPTS = "run-status/tiktok-cta-repairs/"
FIELDS = ("request_id", "source_context_sha256", "controller_run_id", "worker_run_id",
          "implementation_sha", "artifact_id", "artifact_digest", "input_checkpoint_sha256")
STATUSES = ("RUNNING", "SUCCEEDED", "FAILED")


def build_job(repair, profile=RUNTIME):
    if repair.get("repair_kind") != "PRE_VOICE_CTA_REPAIR" or repair.get("state") != "QUALITY_REPAIR_REQUIRED":
        return None
    require(repair.get("failure_code") == "VOICE_CTA_MORPHOLOGY"
            and repair.get("quality_gates_weakened") is False
            and repair.get("platform") == "tiktok", "CTA_REPAIR_SCOPE_INVALID")
    core = {"schema": SCHEMA, **{key: repair.get(key) for key in FIELDS},
            "platform": "tiktok", "scope": "closing_sentence", "quality_gates_weakened": False,
            "runtime_profile": profile}
    job = {**core, "decision_key": digest(core)}
    validate(job)
    return job


def validate(job):
    keys = {*FIELDS, "schema", "platform", "scope", "quality_gates_weakened", "decision_key"}
    require(isinstance(job, dict) and (set(job) == keys or
            (set(job) == keys | {"runtime_profile"} and job["runtime_profile"] in {RUNTIME, CALIBRATED, PLAIN})),
            "CTA_REPAIR_JOB_INVALID")
    require(job["schema"] == SCHEMA and job["scope"] == "closing_sentence" and job["platform"] == "tiktok"
            and job["quality_gates_weakened"] is False, "CTA_REPAIR_SCOPE_INVALID")
    require(all(type(job[key]) is int and job[key] > 0 for key in ("controller_run_id", "worker_run_id", "artifact_id")),
            "CTA_REPAIR_RUN_ID_INVALID")
    for key, pattern in {"request_id": r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", "implementation_sha": r"[a-f0-9]{40}",
                         "artifact_digest": r"sha256:[a-f0-9]{64}", "source_context_sha256": r"[a-f0-9]{64}",
                         "input_checkpoint_sha256": r"[a-f0-9]{64}"}.items():
        require(re.fullmatch(pattern, str(job[key])), "CTA_REPAIR_BINDING_INVALID")
    require(job["decision_key"] == digest({key: value for key, value in job.items() if key != "decision_key"}),
            "CTA_REPAIR_DECISION_KEY_INVALID")


def observe(job, read):
    validate(job)
    key = job["decision_key"]
    queued = read(QUEUE + key + ".json")
    if not queued:
        return {"status": "NOT_QUEUED", "next_check_at": None}
    require(queued["document"] == job, "CTA_REPAIR_QUEUE_CHANGED")
    receipt = read(RECEIPTS + key + ".json")
    if not receipt:
        receipt = read(RECEIPTS + key + "-claim.json")
    if not receipt:
        return {"status": "QUEUED", "next_check_at": next_tick(datetime.now(timezone.utc))}
    result = receipt["document"]
    require(result.get("schema") == RESULT and result.get("job") == job and result.get("status") in STATUSES
            and type(result.get("executor_run_id")) is int and result["executor_run_id"] > 0,
            "CTA_REPAIR_RECEIPT_INVALID")
    if result["status"] == "SUCCEEDED":
        require(result.get("independently_verified") is True
                and re.fullmatch(r"[a-f0-9]{64}", str(result.get("audio_sha256") or ""))
                and re.fullmatch(r"[a-f0-9]{64}", str(result.get("text_sha256") or ""))
                and type(result.get("result_artifact_id")) is int and result["result_artifact_id"] > 0,
                "CTA_REPAIR_AUDIO_PROOF_MISSING")
        if job.get("runtime_profile") == PLAIN:
            require(result["text_sha256"] == hashlib.sha256(PLAIN_CTA.encode()).hexdigest(),
                    "CTA_REPAIR_PLAIN_TEXT_HASH_CHANGED")
    return {"status": result["status"], "executor_run_id": result["executor_run_id"],
            "next_check_at": next_tick(datetime.now(timezone.utc)) if result["status"] == "RUNNING" else None,
            **({"error": result.get("error")} if result["status"] == "FAILED" else {}),
            **({key: result[key] for key in ("result_artifact_id", "audio_sha256", "text_sha256")}
               if result["status"] == "SUCCEEDED" else {})}


def enqueue(job, read, create):
    validate(job)
    path = QUEUE + job["decision_key"] + ".json"
    if read(path) is None:
        try:
            create(path, job)
        except (HTTPError, OSError):
            if read(path) is None:
                raise
    result = observe(job, read)
    require(result["status"] != "NOT_QUEUED", "CTA_REPAIR_QUEUE_NOT_CONFIRMED")
    return result


def observe_repair(repair, read):
    primary = observe(build_job(repair), read)
    if primary.get("error") in {"CTA_REPAIR_WORDING_NOT_VERIFIED", "CTA_REPAIR_AUDIO_NOT_VERIFIED"}:
        alternate = observe(build_job(repair, CALIBRATED), read)
        if alternate.get("error") == "CTA_REPAIR_WORDING_NOT_VERIFIED":
            return {**observe(build_job(repair, PLAIN), read), "profile": PLAIN}
        return {**alternate, "profile": CALIBRATED}
    return primary


def main():
    path = Path("/tmp/tayvoriq-lifecycle-decision.json")
    decision = json.loads(path.read_text())
    profile = decision["tiktok_cta_repair"].get("profile", RUNTIME)
    job = build_job(decision["contabo_repair"], profile)
    require(decision["action"] == ACTION and job == decision["tiktok_cta_repair_job"], "CTA_REPAIR_DISPATCH_CHANGED")
    try:
        result = enqueue(job, *client(os.environ.get("GH_TOKEN", "")))
    except (OSError, KeyError, TypeError, ValueError):
        decision.update(tiktok_cta_repair={"status": "UNCONFIRMED", "next_check_at": None},
                        action="NONE", state="REPAIR_REQUIRED", reason="CTA_REPAIR_QUEUE_UNCONFIRMED")
        path.write_text(json.dumps(decision, ensure_ascii=False))
        raise
    decision.update(tiktok_cta_repair={**result, "profile": profile}, action="NONE", state="REPAIR_" + result["status"],
                    reason="CTA_REPAIR_" + result["status"], next_check_at=result["next_check_at"])
    path.write_text(json.dumps(decision, ensure_ascii=False))
    print("CTA_REPAIR_QUEUE_CONFIRMED", job["decision_key"])


if __name__ == "__main__":
    main()
