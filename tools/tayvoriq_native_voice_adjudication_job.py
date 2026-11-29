"""One immutable blind adjudication after two completed uncertain observations."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path

import tayvoriq_native_audio_adjudication_v1 as contract
import tayvoriq_native_voice_diagnostic_job as local
import tayvoriq_native_voice_corroboration_job as corroboration

ACTION = "CONTABO_VOICE_ADJUDICATION"
SCHEMA, RESULT_SCHEMA, IDENTITY = contract.SCHEMA, contract.RESULT_SCHEMA, contract.IDENTITY
validate_job, digest, require = contract.validate_job, contract.digest, contract.require


def queue_path(job):
    return ".automation/native-voice-adjudications/" + job["decision_key"] + ".json"


def result_path(job):
    return "run-status/native-voice-adjudications/" + job["decision_key"] + ".json"


def corroboration_job(job):
    core = {**{key: job[key] for key in contract.PRODUCTION_IDENTITY},
        "operation_version": corroboration.OPERATION_VERSION, "parent_diagnostic_key": job["parent_diagnostic_key"],
        "parent_diagnostic_result_sha256": job["parent_diagnostic_result_sha256"]}
    return {**core, "decision_key": job["parent_corroboration_key"], "schema": corroboration.SCHEMA,
        "state": "PENDING", "diagnostic_only": True, "voice_generation_calls": 0, "quality_approved": False,
        "audio_mutated": False, "quality_gates_weakened": False, "maximum_provider_calls": 1}


def diagnostic_job(job):
    return corroboration.original_job(corroboration_job(job))


def build_job(parent_job, parent_result, diagnostic_result, *, request):
    corroboration.validate_job(parent_job)
    local_summary = local.summarize_result(corroboration.original_job(parent_job), diagnostic_result)
    parent_summary = corroboration.summarize_result(parent_job, parent_result, request=request)
    if not all(row.get("status") == "COMPLETED" and row.get("voice_completeness_state") == "UNVERIFIED"
               for row in (local_summary, parent_summary)):
        return None
    require(corroboration.build_job(corroboration.original_job(parent_job), diagnostic_result) == parent_job,
        "NATIVE_ADJUDICATION_LOCAL_PARENT_JOB_CHANGED")
    return contract.build_job(parent_job, parent_result, diagnostic_result, request=request)


def summarize_result(job, result, *, request, parent_diagnostic_result, parent_corroboration_result):
    require(build_job(corroboration_job(job), parent_corroboration_result, parent_diagnostic_result,
        request=request) == job, "NATIVE_ADJUDICATION_PARENTS_CHANGED")
    summary = contract.summarize_result(job, result, request=request,
        parent_diagnostic_result=parent_diagnostic_result, parent_corroboration_result=parent_corroboration_result)
    summary.update(local.evidence_times(result))
    if summary.get("status") == "COMPLETED" and summary.get("voice_completeness_state") != "COMPLETE":
        summary["decision_required"] = "TECHNICAL_SPEECH_REVIEW_REQUIRED_NO_MORE_AUTOMATIC_ASR"
        summary["automatic_diagnostic_budget_exhausted"] = True
    if summary.get("status") == "BLOCKED":
        summary["automatic_diagnostic_budget_exhausted"] = True
    return summary


def parent_results(job, read_file, *, request):
    validate_job(job)
    parents = (diagnostic_job(job), corroboration_job(job))
    documents = []
    for module, parent in zip((local, corroboration), parents):
        queue, result = read_file(module.queue_path(parent)), read_file(module.result_path(parent))
        require(queue is not None and queue.get("document") == parent and result is not None,
            "NATIVE_ADJUDICATION_ACCEPTED_PARENT_UNAVAILABLE")
        documents.append(result["document"])
    require(build_job(parents[1], documents[1], documents[0], request=request) == job,
        "NATIVE_ADJUDICATION_ACCEPTED_PARENT_CHANGED")
    return {"parent_diagnostic_result": documents[0], "parent_corroboration_result": documents[1]}


def observe(job, read_file, *, request, now=None):
    validate_job(job)
    queue = read_file(queue_path(job))
    if queue is None:
        return {"status": "NOT_QUEUED", "decision_key": job["decision_key"], "queue_verified": False, "next_check_at": None}
    require(queue.get("document") == job, "NATIVE_ADJUDICATION_QUEUE_CHANGED")
    summary = {"status": "QUEUED", "decision_key": job["decision_key"], "queue_verified": True,
        "queue_path": queue_path(job), "queue_blob_sha": queue["sha"], "decision_owner": local.OWNER,
        "queued_at": local.utc_timestamp(queue.get("committed_at")),
        "next_check_at": local.next_tick(now or datetime.now(timezone.utc))}
    try:
        parents = parent_results(job, read_file, request=request)
        row = read_file(result_path(job))
        if row is not None:
            summary.update(summarize_result(job, row["document"], request=request, **parents))
    except (KeyError, ValueError, TypeError, AttributeError):
        summary.update(status="BLOCKED", error_code="ADJUDICATION_RESULT_UNVERIFIED",
            decision_required="REVIEW_BOUND_ADJUDICATION_FAILURE", automatic_diagnostic_budget_exhausted=True)
    if summary["status"] in {"COMPLETED", "BLOCKED"}:
        summary["next_check_at"] = None
    return summary


def enqueue(job, read_file, create_file, *, request, now=None):
    validate_job(job)
    parent_results(job, read_file, request=request)
    if read_file(queue_path(job)) is None:
        try:
            create_file(queue_path(job), job)
        except OSError:
            if read_file(queue_path(job)) is None:
                raise
    observed = observe(job, read_file, request=request, now=now)
    require(observed.get("queue_verified") is True, "NATIVE_ADJUDICATION_QUEUE_NOT_CONFIRMED")
    return observed


def main():
    path = Path("/tmp/tayvoriq-lifecycle-decision.json")
    state = json.loads(path.read_text())
    require(state.get("action") == ACTION, "NATIVE_ADJUDICATION_ACTION_INVALID")
    job = state["native_voice_adjudication_job"]
    validate_job(job)
    request = json.loads((Path("requests") / (job["request_id"] + ".json")).read_text())
    pointer = json.loads(Path(".github/state/tayvoriq-active-production-request.json").read_text())
    require(job["request_id"] == state.get("request_id") and str(job["controller_run_id"]) == str(state.get("run_id"))
        and corroboration_job(job) == state.get("native_voice_corroboration_job")
        and pointer.get("state") == "ACTIVE" and pointer.get("request_id") == request.get("request_id") == job["request_id"]
        and request.get("status") == "DISPATCHED"
        and pointer.get("golden_path_run_id") == request.get("golden_path_run_id") == job["controller_run_id"]
        and pointer.get("execution_run_id") == job["worker_run_id"],
        "NATIVE_ADJUDICATION_DISPATCH_PLAN_CHANGED")
    try:
        observation = enqueue(job, *local.client(os.environ.get("GH_TOKEN", "")), request=request)
        state["native_voice_adjudication"] = observation
        state.update(action="NONE", state="DIAGNOSTIC_" + {"COMPLETED": "COMPLETE"}.get(observation["status"], observation["status"]),
            reason="RETAINED_AUDIO_ADJUDICATION_" + observation["status"], next_check_at=observation.get("next_check_at"))
    except (OSError, KeyError, ValueError, TypeError):
        state.update(state="DIAGNOSTIC_BLOCKED", reason="NATIVE_ADJUDICATION_QUEUE_UNCONFIRMED", next_check_at=None)
        state["native_voice_adjudication"] = {"status": "UNCONFIRMED", "queue_verified": False,
            "decision_key": job["decision_key"], "next_check_at": None, "decision_owner": local.OWNER}
        path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n")
        raise SystemExit("NATIVE_ADJUDICATION_QUEUE_UNCONFIRMED") from None
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n")
    print("NATIVE_ADJUDICATION_QUEUE_CONFIRMED:" + job["decision_key"])


if __name__ == "__main__":
    main()
