"""Bounded observation of one accepted private diagnosis; reconcile public state only."""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import json
import os
import re
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import tayvoriq_native_voice_diagnostic_job as diagnostic
import tayvoriq_native_voice_corroboration_job as corroboration
import tayvoriq_native_voice_adjudication_job as adjudication

CONTROL = "mojo72549-arch/tayvoriq-control-plane"
STUDIO = "mojo72549-arch/shorts-agent-studio"
LIFECYCLE = ".github/state/tayvoriq-lifecycle-decision.json"
POINTER = ".github/state/tayvoriq-active-production-request.json"
RECEIPTS = ".github/state/native-voice-completion-wakeups/"
MODULES = {"diagnostic": diagnostic, "corroboration": corroboration, "adjudication": adjudication}
DISPATCH = {"ref": "main", "inputs": {"reconcile_only": "true"}}
require = diagnostic.require


def accepted_target(read_public):
    row = read_public(LIFECYCLE)
    decision = row["document"] if row else {}
    if decision.get("state") not in {"DIAGNOSTIC_QUEUED", "DIAGNOSTIC_RUNNING"}:
        return None
    kind = ("adjudication" if decision.get("native_voice_adjudication_job") is not None else
            "corroboration" if decision.get("native_voice_corroboration_job") is not None else "diagnostic")
    module = MODULES[kind]; field = "native_voice_" + kind
    job, observation = decision.get(field + "_job"), decision.get(field) or {}
    module.validate_job(job)
    if (decision.get("action") != "NONE" or observation.get("queue_verified") is not True
            or observation.get("status") not in {"QUEUED", "RUNNING", "RETRY_PENDING"}):
        return None
    require(decision.get("request_id") == job["request_id"] and str(decision.get("run_id")) == str(job["controller_run_id"])
        and decision.get("decision_key") == job["decision_key"] and observation.get("decision_key") == job["decision_key"]
        and observation.get("queue_path") == module.queue_path(job)
        and re.fullmatch(r"[a-f0-9]{40}", str(observation.get("queue_blob_sha"))) is not None,
        "COMPLETION_ACCEPTED_BINDING_INVALID")
    row = read_public(POINTER); pointer = row["document"] if row else {}
    if not (pointer.get("schema") == "tayvoriq-active-production-request-v1" and pointer.get("state") == "ACTIVE"
        and pointer.get("request_id") == job["request_id"] and pointer.get("golden_path_run_id") == job["controller_run_id"]
        and pointer.get("source_context_sha256") == job["source_context_sha256"]):
        return None
    return {"kind": kind, "job": job, "queue_blob_sha": observation["queue_blob_sha"]}


def observe(read_public, read_private, save_receipt, dispatch, *, observer_run_id, deadline,
            clock=time.monotonic, pause=time.sleep):
    target = accepted_target(read_public)
    if target is None:
        return "NO_ACCEPTED_JOB"
    kind, job = target["kind"], target["job"]; module = MODULES[kind]
    queue = read_private(module.queue_path(job))
    require(queue is not None and queue["document"] == job and queue["sha"] == target["queue_blob_sha"],
            "COMPLETION_QUEUE_CHANGED")
    receipt_path = RECEIPTS + job["decision_key"] + ".json"
    receipt = read_public(receipt_path)
    if receipt:
        require(receipt["document"].get("schema") == "tayvoriq-native-voice-completion-wakeup-v1"
            and receipt["document"].get("status") == "DISPATCHED"
            and receipt["document"].get("kind") == kind
            and receipt["document"].get("decision_key") == job["decision_key"], "COMPLETION_RECEIPT_INVALID")
        return "ALREADY_DISPATCHED"
    while clock() < deadline:
        if accepted_target(read_public) != target:
            return "SUPERSEDED"
        row = read_private(module.result_path(job))
        if row:
            request = {}
            if kind == "adjudication" or (kind == "corroboration" and row["document"].get("status") == "COMPLETED"):
                source = read_public("requests/" + job["request_id"] + ".json")
                require(source is not None, "COMPLETION_REQUEST_UNAVAILABLE")
                request = source["document"]
            if kind == "adjudication":
                local_parent = read_private(diagnostic.result_path(adjudication.diagnostic_job(job)))
                groq_parent = read_private(corroboration.result_path(adjudication.corroboration_job(job)))
                require(local_parent is not None and groq_parent is not None, "COMPLETION_ADJUDICATION_PARENTS_UNAVAILABLE")
                summary = adjudication.summarize_result(job, row["document"], request=request,
                    parent_diagnostic_result=local_parent["document"], parent_corroboration_result=groq_parent["document"])
            else:
                summary = (corroboration.summarize_result(job, row["document"], request=request)
                           if kind == "corroboration" else diagnostic.summarize_result(job, row["document"]))
            if summary["status"] in {"COMPLETED", "BLOCKED"}:
                # A newer owner, key or terminal lifecycle already has this work.
                if accepted_target(read_public) != target or clock() >= deadline:
                    return "SUPERSEDED"
                # Exactly one HTTP attempt in this observer. A lost ACK may be
                # retried by a later observer; reconcile_only is idempotent.
                dispatch(DISPATCH)
                receipt = dict(schema="tayvoriq-native-voice-completion-wakeup-v1", status="DISPATCHED",
                    kind=kind, decision_key=job["decision_key"], result_content_sha256=summary["result_content_sha256"],
                    observer_run_id=observer_run_id, accepted_at=datetime.now(timezone.utc).isoformat())
                try:
                    save_receipt(receipt_path, receipt)
                except (OSError, ValueError, KeyError):
                    return "DISPATCHED_RECEIPT_UNCONFIRMED"
                return "DISPATCHED"
        remaining = deadline - clock()
        if remaining > 0:
            pause(min(10, remaining))
    return "TIMED_OUT"


class GitHub:
    def __init__(self, repository, token, deadline):
        require(repository in {CONTROL, STUDIO} and bool(token), "COMPLETION_CONFIGURATION_MISSING")
        self.repository, self.token, self.deadline = repository, token, deadline

    def call(self, path, *, method="GET", body=None):
        require(self.repository == CONTROL or method == "GET", "COMPLETION_PRIVATE_WRITE_FORBIDDEN")
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("COMPLETION_OBSERVER_BUDGET_EXHAUSTED")
        request = Request("https://api.github.com/repos/" + self.repository + "/" + path, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": "Bearer " + self.token, "Accept": "application/vnd.github+json",
                "Content-Type": "application/json", "User-Agent": "tayvoriq-native-voice-completion-observer"})
        with urlopen(request, timeout=min(15, remaining)) as response:
            if method == "POST":
                require(response.status == 204, "COMPLETION_DISPATCH_UNCONFIRMED")
                return None
            data = response.read(1_500_001)
        require(len(data) <= 1_500_000, "COMPLETION_REMOTE_FILE_TOO_LARGE")
        return json.loads(data)

    def file(self, path):
        try:
            row = self.call("contents/" + path + "?ref=main")
        except HTTPError as error:
            if error.code == 404:
                return None
            raise
        require(row.get("encoding") == "base64" and row.get("type") == "file"
            and row.get("size", 0) <= 1_048_576, "COMPLETION_REMOTE_FILE_INVALID")
        return {"document": json.loads(base64.b64decode(row["content"])), "sha": row["sha"]}

    def save_receipt(self, path, receipt):
        return self.call("contents/" + path, method="PUT", body=dict(branch="main",
            message="Record accepted diagnostic completion reconciliation",
            content=base64.b64encode((json.dumps(receipt, sort_keys=True) + "\n").encode()).decode()))

    def dispatch(self, body):
        require(self.repository == CONTROL and body == DISPATCH, "COMPLETION_DISPATCH_SCOPE_INVALID")
        self.call("actions/workflows/tayvoriq-agent-orchestrator-v2.yml/dispatches", method="POST", body=body)


def main():
    deadline = time.monotonic() + 480
    try:
        public = GitHub(CONTROL, os.environ.get("CONTROL_TOKEN", ""), deadline)
        private = GitHub(STUDIO, os.environ.get("STUDIO_READ_TOKEN", ""), deadline)
        run = int(os.environ["GITHUB_RUN_ID"]); require(run > 0, "COMPLETION_OBSERVER_RUN_INVALID")
        state = observe(public.file, private.file, public.save_receipt, public.dispatch,
                        observer_run_id=run, deadline=deadline)
    except (OSError, ValueError, KeyError, TypeError):
        # No upstream body, private transcript, credential or private run id is logged.
        state = "OBSERVATION_OR_DISPATCH_UNCONFIRMED"
    print("NATIVE_VOICE_COMPLETION_OBSERVER:" + state)


if __name__ == "__main__":
    main()
