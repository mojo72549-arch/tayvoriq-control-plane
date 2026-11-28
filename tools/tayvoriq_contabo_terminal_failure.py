"""Read a consumed continuation's failure without granting another production attempt."""
import hashlib
import io
import json
import os
import re
import subprocess
import zipfile

from tayvoriq_contabo_handoff import STUDIO

LIMIT = 5 * 1024 * 1024
FILES = ("control-plane/production-manifest.json", "self-heal/report.json",
         "control-plane/contabo-result.json")
WORKFLOW = ".github/workflows/tayvoriq-contabo-produce.yml"


class TerminalFailureError(ValueError):
    pass


def require(condition, code):
    if not condition:
        raise TerminalFailureError(code)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def read_terminal_failure(worker, token):
    """Authenticate the current worker's small diagnostic ZIP; never load its old checkpoint."""
    def api(path):
        payload = subprocess.check_output(["gh", "api", f"repos/{STUDIO}{path}"],
            env={**os.environ, "GH_TOKEN": token}, timeout=20, stderr=subprocess.DEVNULL)
        require(len(payload) <= LIMIT, "TERMINAL_DIAGNOSTIC_RESPONSE_TOO_LARGE")
        return payload

    run = json.loads(api(f"/actions/runs/{worker}"))
    require(run.get("id") == worker and run.get("status") == "completed"
            and run.get("conclusion") == "failure" and run.get("head_branch") == "main"
            and str(run.get("path", "")).split("@")[0] == WORKFLOW
            and type(run.get("run_attempt")) is int and run["run_attempt"] > 0,
            "TERMINAL_DIAGNOSTIC_WORKER_UNVERIFIED")
    expected = f"tayvoriq-x-diagnostics-{worker}-attempt-{run['run_attempt']}"
    artifacts = json.loads(api(f"/actions/runs/{worker}/artifacts?name={expected}"))["artifacts"]
    matches = [a for a in artifacts if a.get("name") == expected and a.get("expired") is False
               and (a.get("workflow_run") or {}).get("id") == worker
               and 0 < a.get("size_in_bytes", 0) <= LIMIT]
    require(len(matches) == 1, "TERMINAL_DIAGNOSTIC_ARTIFACT_UNAVAILABLE_OR_AMBIGUOUS")
    artifact = matches[0]
    payload = api(f"/actions/artifacts/{int(artifact['id'])}/zip")
    require(artifact.get("digest") == "sha256:" + hashlib.sha256(payload).hexdigest(),
            "TERMINAL_DIAGNOSTIC_ARTIFACT_DIGEST_MISMATCH")
    records = {}
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        for name in FILES:
            entries = [entry for entry in archive.infolist() if entry.filename == name]
            require(len(entries) == 1 and entries[0].file_size <= LIMIT,
                    "TERMINAL_DIAGNOSTIC_FILE_MISSING_OR_INVALID")
            raw = archive.read(entries[0])
            value = json.loads(raw)
            require(isinstance(value, dict), "TERMINAL_DIAGNOSTIC_FILE_NOT_OBJECT")
            records[name] = {"document": value, "file_sha256": hashlib.sha256(raw).hexdigest(),
                             "content_sha256": digest(value)}
    return {"worker": {key: run[key] for key in
            ("id", "status", "conclusion", "head_branch", "path", "run_attempt", "updated_at")},
            "artifact_id": artifact["id"], "artifact_digest": artifact["digest"], "files": records}


def verify_terminal_failure(request, evidence, *, controller, worker, attempt):
    """Return diagnostic facts only; the consumed retry token stays consumed."""
    require(isinstance(evidence, dict), "TERMINAL_DIAGNOSTIC_EVIDENCE_MISSING")
    run = evidence.get("worker") or {}
    require(run.get("id") == worker and run.get("run_attempt") == attempt
            and run.get("status") == "completed" and run.get("conclusion") == "failure"
            and run.get("head_branch") == "main" and str(run.get("path", "")).split("@")[0] == WORKFLOW,
            "TERMINAL_DIAGNOSTIC_WORKER_BINDING_MISMATCH")
    require(type(evidence.get("artifact_id")) is int and evidence["artifact_id"] > 0
            and re.fullmatch(r"sha256:[a-f0-9]{64}", str(evidence.get("artifact_digest") or "")),
            "TERMINAL_DIAGNOSTIC_ARTIFACT_UNBOUND")
    records = evidence.get("files") or {}
    require(set(records) == set(FILES), "TERMINAL_DIAGNOSTIC_DOCUMENTS_MISSING")
    for row in records.values():
        require(isinstance(row.get("document"), dict)
                and row.get("content_sha256") == digest(row["document"])
                and re.fullmatch(r"[a-f0-9]{64}", str(row.get("file_sha256") or "")),
                "TERMINAL_DIAGNOSTIC_DOCUMENT_HASH_MISMATCH")
    manifest, report, result = (records[name]["document"] for name in FILES)
    claim = request["editorial_cpu_recovery"]
    require(claim.get("controller_run_id") == controller and claim.get("worker_run_id") == worker
            and claim.get("state") == "DISPATCHED"
            and manifest.get("source_request_id") == request["request_id"]
            and str(manifest.get("run_id")) == str(controller)
            and str(manifest.get("execution_run_id")) == str(worker)
            and str(manifest.get("run_attempt")) == str(attempt)
            and manifest.get("implementation_sha") == claim.get("next_implementation_sha")
            and manifest.get("implementation_ref") == claim.get("next_implementation_sha")
            and manifest.get("execution_backend") == "contabo_private_runner"
            and manifest.get("implementation_binding") == "production-green-immutable-sha"
            and manifest.get("autocodefix_overlay_applied") is False,
            "TERMINAL_DIAGNOSTIC_MANIFEST_BINDING_MISMATCH")
    require(report.get("schema_version") == 2 and report.get("state") == "PUBLISHABLE_OUTPUT_RETRY_REQUIRED"
            and report.get("request_id") == request["request_id"]
            and str(report.get("run_id")) == str(controller)
            and report.get("execution_controller_run_id") == controller
            and report.get("execution_worker_run_id") == worker
            and report.get("execution_worker_run_attempt") == attempt
            and report.get("technical_repair_kind") == claim.get("repair_kind")
            and report.get("technical_decision_key") == claim.get("decision_key")
            and report.get("technical_continuation_content_sha256") == digest(claim)
            and report.get("original_plan_content_sha256") == claim.get("original_plan_content_sha256")
            and report.get("original_checkpoint_preserved") is True,
            "TERMINAL_DIAGNOSTIC_REPORT_BINDING_MISMATCH")
    require(result.get("schema") == "tayvoriq-contabo-result-v1"
            and result.get("request_id") == request["request_id"] and result.get("run_id") == controller
            and result.get("run_attempt") == attempt and result.get("quality_passed") is False
            and all(row.get("source_context_sha256") == request["source_context_sha256"]
                    and row.get("quality_gates_weakened") is False for row in (manifest, report, result)),
            "TERMINAL_DIAGNOSTIC_RESULT_BINDING_MISMATCH")
    reason = report.get("reason")
    require(isinstance(reason, str) and 0 < len(reason) <= 1000 and "\n" not in reason,
            "TERMINAL_DIAGNOSTIC_REASON_INVALID")
    failure = {"failure_reason": reason, "failure_code": reason.split(":", 1)[0],
               "diagnostic_state": "VERIFIED", "stopped_at": run.get("updated_at"),
               "implementation_sha": manifest["implementation_sha"], "artifact_id": evidence["artifact_id"],
               "failure_evidence": {"artifact_id": evidence["artifact_id"],
                   "artifact_digest": evidence["artifact_digest"], "worker_run_id": worker,
                   "worker_run_attempt": attempt, "file_sha256": {
                       name: row["file_sha256"] for name, row in records.items()}},
               "decision_required": "VERIFY_TARGETED_FIX_FOR_NEW_CONTINUATION_FAILURE"}
    duration = re.fullmatch(r"NATIVE_DURATION_OUTSIDE_TARGET:raw_voice:([0-9.]+):expected=([0-9.]+)\.\.([0-9.]+)", reason)
    if duration:
        measured, minimum, maximum = map(float, duration.groups())
        require(0 < minimum < maximum < 3600 and 0 < measured < 3600
                and not minimum <= measured <= maximum, "TERMINAL_DIAGNOSTIC_DURATION_INVALID")
        failure.update(voice_duration_seconds=measured, minimum_voice_duration_seconds=minimum,
                       maximum_voice_duration_seconds=maximum,
                       decision_required="VERIFY_SOURCE_BOUND_VOICE_DURATION_FIX")
    failure["failure_signature"] = digest([controller, worker, attempt, evidence["artifact_digest"], reason])
    return failure
