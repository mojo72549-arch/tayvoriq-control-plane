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
import tayvoriq_tiktok_cta_repair as cta

CONTROL = "mojo72549-arch/tayvoriq-control-plane"
STUDIO = "mojo72549-arch/shorts-agent-studio"
LIFECYCLE = ".github/state/tayvoriq-lifecycle-decision.json"
POINTER = ".github/state/tayvoriq-active-production-request.json"
RECEIPTS = ".github/state/native-voice-completion-wakeups/"
MODULES = {"diagnostic": diagnostic, "corroboration": corroboration, "adjudication": adjudication}
DISPATCH = {"ref": "main", "inputs": {"reconcile_only": "true"}}
require = diagnostic.require


def cta_target(read_public):
    state = (read_public(LIFECYCLE) or {}).get("document") or {}
    observation = state.get("tiktok_cta_repair") or {}
    status = observation.get("status")
    if status not in {"QUEUED", "RUNNING"} or state.get("state") != "REPAIR_" + status or state.get("action") != "NONE":
        return None
    job = state["tiktok_cta_repair_job"]
    cta.validate(job)
    pointer = (read_public(POINTER) or {}).get("document") or {}
    if (pointer.get("state") != "ACTIVE" or pointer.get("request_id") != job["request_id"]
            or pointer.get("source_context_sha256") != job["source_context_sha256"]
            or pointer.get("golden_path_run_id") != job["controller_run_id"]
            or pointer.get("execution_run_id") != job["worker_run_id"]
            or state.get("request_id") != job["request_id"] or state.get("decision_key") != job["decision_key"]):
        return None
    return job, status, observation.get("executor_run_id")


def observe_cta(read_public, read_private, save_receipt, dispatch, target, *, observer_run_id,
                deadline, clock=time.monotonic, pause=time.sleep):
    job, status, executor = target
    while clock() < deadline and cta_target(read_public) == target:
        observed = cta.observe(job, read_private)
        observed_status = observed["status"]
        if observed_status in {"RUNNING", "SUCCEEDED", "FAILED"} and observed_status != status:
            require(executor is None or observed["executor_run_id"] == executor, "CTA_COMPLETION_EXECUTOR_CHANGED")
            phase = "claim" if observed_status == "RUNNING" else "result"
            path = RECEIPTS + job["decision_key"] + "-cta-" + phase + ".json"
            if read_public(path):
                return "ALREADY_DISPATCHED"
            if cta_target(read_public) != target or clock() >= deadline:
                return "SUPERSEDED"
            dispatch(DISPATCH)
            save_receipt(path, dict(schema="tayvoriq-tiktok-cta-wakeup-v1", status="DISPATCHED", kind=phase,
                                   decision_key=job["decision_key"], observer_run_id=observer_run_id))
            return "DISPATCHED"
        pause(min(15, max(0, deadline - clock())))
    return "TIMED_OUT" if cta_target(read_public) == target else "SUPERSEDED"


def follow_cta(read_public, read_private, save_receipt, dispatch, target, *, observer_run_id,
               deadline, clock=time.monotonic, pause=time.sleep):
    def observe(expected):
        return observe_cta(read_public, read_private, save_receipt, dispatch, expected,
                           observer_run_id=observer_run_id, deadline=deadline, clock=clock, pause=pause)

    state = observe(target)
    if target[1] != "QUEUED" or state not in {"DISPATCHED", "ALREADY_DISPATCHED"}:
        return state
    while clock() < deadline:
        current = cta_target(read_public)
        if current is None or current[0] != target[0]:
            return state
        if current[1] == "RUNNING":
            return observe(current)
        pause(min(5, max(0, deadline - clock())))
    return "TIMED_OUT"


def candidate_target(read_public):
    row = read_public(LIFECYCLE)
    state = row["document"] if row else {}
    recovery = state.get("owned_recovery") or {}
    ticket = recovery.get("candidate") or {}
    phase = {"QUEUED": "claim", "RUNNING": "result"}.get(ticket.get("status"))
    if (not phase or state.get("state") not in {"LOCAL_REPAIR_PENDING", "VOICE_REPAIR_RUNNING"}
            or state.get("action") != "NONE"):
        return None
    pointer = (read_public(POINTER) or {}).get("document") or {}
    key = recovery.get("candidate_decision_key") or ""
    if (not re.fullmatch(r"[a-f0-9]{64}", key) or pointer.get("state") != "ACTIVE"
            or pointer.get("request_id") != state.get("request_id")
            or str(pointer.get("golden_path_run_id")) != state.get("run_id")):
        return None
    return dict(key=key, phase=phase, request_id=pointer["request_id"],
        source_context_sha256=pointer["source_context_sha256"], controller_run_id=pointer["golden_path_run_id"],
        worker_run_id=pointer["execution_run_id"], candidate_run_id=ticket.get("run_id"), deadline_at=ticket["deadline_at"])


def observe_candidate(read_public, read_private, save_receipt, dispatch, target, *, observer_run_id,
                      deadline, clock=time.monotonic, pause=time.sleep):
    from tayvoriq_voice_candidate import path
    key, phase = target["key"], target["phase"]
    plan = {"decision_key": key}
    queued = (read_private(path(plan, "queue")) or {}).get("document") or {}
    identity = ("request_id", "source_context_sha256", "controller_run_id", "worker_run_id")
    require(queued.get("decision_key") == key and all(queued.get(k) == target[k] for k in identity),
            "COMPLETION_CANDIDATE_QUEUE_CHANGED")
    receipt_path = RECEIPTS + key + "-" + phase + ".json"
    if read_public(receipt_path):
        return "ALREADY_DISPATCHED"
    while clock() < deadline and candidate_target(read_public) == target:
        row = (read_private(path(plan, phase)) or {}).get("document")
        if row:
            require(row.get("decision_key") == key and all(row.get(k) == target[k] for k in identity[:2])
                    and row.get("quality_approved") is False and type(row.get("run_id")) is int
                    and (phase == "claim" and row.get("status") == "RUNNING"
                         or phase == "result" and row.get("run_id") == target["candidate_run_id"]
                         and row.get("status") in {"CANDIDATE_READY", "CANDIDATE_REJECTED"}),
                    "COMPLETION_CANDIDATE_RECEIPT_CHANGED")
            if candidate_target(read_public) != target or clock() >= deadline:
                return "SUPERSEDED"
            dispatch(DISPATCH)
            save_receipt(receipt_path, dict(schema="tayvoriq-voice-candidate-wakeup-v1", status="DISPATCHED",
                decision_key=key, kind=phase, result_content_sha256=diagnostic.digest(row), observer_run_id=observer_run_id))
            return "DISPATCHED"
        if datetime.now(timezone.utc) >= datetime.fromisoformat(target["deadline_at"]):
            dispatch(DISPATCH)
            return "CANDIDATE_DEADLINE_RECONCILED"
        pause(min(20, max(0, deadline - clock())))
    return "TIMED_OUT" if candidate_target(read_public) == target else "SUPERSEDED"


def follow_candidate(read_public, read_private, save_receipt, dispatch, target, *, observer_run_id, deadline,
                     clock=time.monotonic, pause=time.sleep):
    """Keep observing the result when a claim has already woken the orchestrator."""
    def observe_step(expected):
        return observe_candidate(read_public, read_private, save_receipt, dispatch, expected,
                                 observer_run_id=observer_run_id, deadline=deadline, clock=clock, pause=pause)

    state = observe_step(target)
    if target["phase"] != "claim" or state not in {"DISPATCHED", "ALREADY_DISPATCHED"}:
        return state
    while clock() < deadline:
        current = candidate_target(read_public)
        if current is None or current["key"] != target["key"]:
            return "SUPERSEDED"
        if current["phase"] == "result":
            return observe_step(current)
        pause(min(5, max(0, deadline - clock())))
    return "TIMED_OUT"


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

    def rearm_candidate_observer(self):
        self.call("actions/workflows/tayvoriq-native-voice-completion-observer.yml/dispatches", method="POST",
                  body={"ref": "main"})


def main():
    deadline = time.monotonic() + 480
    try:
        public = GitHub(CONTROL, os.environ.get("CONTROL_TOKEN", ""), deadline)
        private = GitHub(STUDIO, os.environ.get("STUDIO_READ_TOKEN", ""), deadline)
        run = int(os.environ["GITHUB_RUN_ID"]); require(run > 0, "COMPLETION_OBSERVER_RUN_INVALID")
        cta_repair = cta_target(public.file)
        target = candidate_target(public.file)
        if cta_repair:
            state = follow_cta(public.file, private.file, public.save_receipt, public.dispatch, cta_repair,
                               observer_run_id=run, deadline=deadline - 15)
        elif target:
            state = follow_candidate(public.file, private.file, public.save_receipt, public.dispatch, target,
                                      observer_run_id=run, deadline=deadline - 30)
            current = candidate_target(public.file)
            if state == "TIMED_OUT" and current and current["key"] == target["key"]:
                public.rearm_candidate_observer()
                state = "CANDIDATE_OBSERVATION_REARMED"
        else:
            state = observe(public.file, private.file, public.save_receipt, public.dispatch,
                            observer_run_id=run, deadline=deadline)
    except (OSError, ValueError, KeyError, TypeError):
        # No upstream body, private transcript, credential or private run id is logged.
        state = "OBSERVATION_OR_DISPATCH_UNCONFIRMED"
    print("NATIVE_VOICE_COMPLETION_OBSERVER:" + state)


if __name__ == "__main__":
    main()
