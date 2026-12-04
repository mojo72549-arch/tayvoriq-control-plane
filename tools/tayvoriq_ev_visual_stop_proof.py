"""Reconcile a finished private producer without waiting on its optional recap job."""

import hashlib
import json
import os
from pathlib import Path
import re

from tayvoriq_contabo_recovery_decision import STUDIO_WORKFLOW, ev_visual_retry, unpack
from tayvoriq_native_voice_diagnostic_job import client, digest, require
from tayvoriq_tiktok_cta_worker import CONTROL, STUDIO, read_url


def reconcile(wake, token):
    controller = wake["controller_run_id"]
    worker = wake["worker_run_id"]
    request_id = wake["request_id"]
    require(type(controller) is int and controller > 0 and type(worker) is int and worker > 0
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", request_id), "EV_VISUAL_STOP_WAKE_INVALID")
    pointer = json.loads(read_url(CONTROL + ".github/state/tayvoriq-active-production-request.json"))
    request = json.loads(read_url(CONTROL + f"requests/{request_id}.json"))
    require(pointer.get("state") == "ACTIVE" and pointer.get("request_id") == request_id
            and pointer.get("golden_path_run_id") == controller and pointer.get("execution_run_id") == worker
            and request.get("source_context_sha256") == pointer.get("source_context_sha256"), "EV_VISUAL_STOP_NOT_ACTIVE")
    root = f"https://api.github.com/repos/{STUDIO}"
    run = json.loads(read_url(f"{root}/actions/runs/{worker}", token=token))
    require(run.get("id") == worker and run.get("head_branch") == "main"
            and str(run.get("path") or "").split("@")[0] == STUDIO_WORKFLOW, "EV_VISUAL_STOP_WORKER_CHANGED")
    attempt = run["run_attempt"]
    jobs = json.loads(read_url(f"{root}/actions/runs/{worker}/jobs?filter=latest", token=token))["jobs"]
    producer, = [job for job in jobs if job.get("name") == "produce / orchestrate" and job.get("run_id") == worker]
    steps = {step["name"]: step.get("conclusion") for step in producer["steps"]}
    require(producer.get("status") == "completed" and producer.get("conclusion") == "failure"
            and steps.get("Assert publishable production output") == "failure"
            and steps.get("Upload lean diagnostics") == "success", "EV_VISUAL_STOP_PRODUCER_UNVERIFIED")
    name = f"tayvoriq-x-diagnostics-{worker}-attempt-{attempt}"
    artifacts = json.loads(read_url(f"{root}/actions/runs/{worker}/artifacts?name={name}", token=token))["artifacts"]
    artifact, = [row for row in artifacts if row.get("name") == name and row.get("expired") is False
                 and (row.get("workflow_run") or {}).get("id") == worker]
    raw = read_url(f"{root}/actions/artifacts/{artifact['id']}/zip", token=token, limit=5 * 1024 * 1024)
    expected_hash = artifact["digest"]
    require(expected_hash == "sha256:" + hashlib.sha256(raw).hexdigest(), "EV_VISUAL_STOP_ARCHIVE_CHANGED")
    evidence = unpack(raw, expected_hash)
    manifest, checkpoint, report, audit = evidence
    require(str(manifest.get("run_id")) == str(controller) and str(manifest.get("execution_run_id")) == str(worker)
            and str(checkpoint.get("run_id")) == str(controller)
            and all(row.get("source_request_id") == request_id
                    and row.get("source_context_sha256") == pointer["source_context_sha256"] for row in (manifest, checkpoint))
            and all(row.get("quality_gates_weakened") is False for row in evidence), "EV_VISUAL_STOP_EVIDENCE_UNBOUND")
    scenes = re.findall(r"^visual_agent:scene_off_topic:(tiktok|youtube_shorts):([1-9][0-9]?)$",
                        "\n".join(audit.get("blockers") or []), re.MULTILINE)
    require(ev_visual_retry({}, request, {}, checkpoint, report, audit, scenes), "EV_VISUAL_STOP_NOT_ELIGIBLE")
    source = {"schema": "tayvoriq-contabo-stop-proof-v1", "controller_run_id": controller, "worker_run_id": worker,
              "artifact_id": artifact["id"], "artifact_digest": expected_hash, "evidence": evidence,
              "stopped_at": producer["completed_at"], "producer_job_id": producer["id"],
              "quality_gates_weakened": False}
    read, create = client(token)
    path = f"run-status/contabo/stop-proof/{controller}.json"
    if read(path) is None:
        create(path, {**source, "decision_key": digest(source)})
    return artifact["id"]


if __name__ == "__main__":
    event = json.loads(Path(".automation/contabo-ev-visual-proof-wakeup.json").read_text())
    print("CONTABO_EV_VISUAL_STOP_PROOF_CONFIRMED", reconcile(event, os.environ["GH_TOKEN"]))
