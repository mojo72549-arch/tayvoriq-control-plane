"""Persist an observed external checkpoint timeout even if its child was killed."""
from __future__ import annotations

import argparse
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path


def record_timeout(report_path, manifest_path, *, process_exit, seconds, execution_run_id,
                   run_attempt, at=None):
    if process_exit not in {124, 137}:
        raise ValueError("CHECKPOINT_TIMEOUT_EXIT_REQUIRED")
    if type(seconds) is not int or not 60 <= seconds <= 3600:
        raise ValueError("CHECKPOINT_TIMEOUT_BUDGET_INVALID")
    if type(execution_run_id) is not int or execution_run_id <= 0 or run_attempt <= 0:
        raise ValueError("CHECKPOINT_TIMEOUT_EXECUTION_INVALID")
    manifest = json.loads(Path(manifest_path).read_text())
    if (str(manifest.get("execution_run_id")) != str(execution_run_id)
            or not str(manifest.get("run_id", "")).isdigit()
            or not re.fullmatch(r"[a-f0-9]{64}", manifest.get("source_context_sha256", ""))
            or not re.fullmatch(r"[a-f0-9]{40}", manifest.get("implementation_sha", ""))
            or not manifest.get("source_request_id")
            or manifest.get("quality_gates_weakened") is not False):
        raise ValueError("CHECKPOINT_TIMEOUT_MANIFEST_UNVERIFIED")
    target = Path(report_path)
    try:
        previous = json.loads(target.read_text())
    except (FileNotFoundError, ValueError):
        previous = {}
    if not isinstance(previous, dict):
        previous = {}
    observed_at = at or datetime.now(timezone.utc).isoformat()
    report = {
        "schema_version": 3,
        "state": "PUBLISHABLE_OUTPUT_RETRY_REQUIRED",
        "source_request_id": manifest["source_request_id"],
        "source_context_sha256": manifest["source_context_sha256"],
        "implementation_sha": manifest["implementation_sha"],
        "run_id": manifest["run_id"],
        "execution_run_id": execution_run_id,
        "run_attempt": run_attempt,
        "deadline_exceeded": True,
        "runtime_budget_seconds": seconds,
        "timeout": {"kind": "LOCAL_REPAIR_WALL", "seconds": seconds,
                    "execution_run_id": execution_run_id, "process_exit": process_exit,
                    "at": observed_at},
        "repair_target_stages": previous.get("repair_target_stages", []),
        "repair_history": previous.get("repair_history", []),
        "previous_report_state": previous.get("state"),
        "completion_report_interrupted": True,
        "full_pipeline_restarted": False,
        "quality_gates_weakened": False,
    }
    # A previously completed audit or voice report cannot turn this interrupted
    # process into SUCCESS. The orchestrator separately verifies checkpoint files.
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    temporary.replace(target)
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", required=True)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--process-exit", type=int, required=True)
    parser.add_argument("--seconds", type=int, required=True)
    args = parser.parse_args()
    result = record_timeout(args.report, args.manifest, process_exit=args.process_exit,
                            seconds=args.seconds, execution_run_id=int(os.environ["GITHUB_RUN_ID"]),
                            run_attempt=int(os.environ["GITHUB_RUN_ATTEMPT"]))
    print(json.dumps({"state": result["state"], "timeout": result["timeout"]}))


if __name__ == "__main__":
    main()
