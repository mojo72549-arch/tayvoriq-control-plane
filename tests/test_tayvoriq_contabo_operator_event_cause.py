"""A consumed CPU continuation cannot inherit its parent's failure cause."""
import copy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from tayvoriq_contabo_operator_event import build_event


def test_actual_duration_stop_has_neutral_new_failure_cause_without_authenticating_a_reason():
    # This controller failed on raw_voice=26.4s, not its parent's CPU timeout.
    # Its lifecycle decision carries no authenticated new failure reason yet.
    repair = {
        "schema": "tayvoriq-contabo-quality-decision-v1",
        "request_id": "telegram-3888-trend-2",
        "source_context_sha256": "7011313a93db6bdb4eb62561eb6f0b6090b330ad11722aa6c120b0d86c49dbf4",
        "controller_run_id": 46170925621, "worker_run_id": 46170953648,
        "state": "RECOVERY_EXHAUSTED", "controller_ended_at": "2026-11-28T17:39:22Z",
        "failed_step": "Assert publishable production output", "attempt_used": True,
        "repair_kind": "EDITORIAL_CPU_TECHNICAL_CONTINUATION",
        "decision_required": "REVIEW_FAILED_EDITORIAL_CPU_CONTINUATION",
        "quality_gates_weakened": False, "user_action_required": False,
    }
    before = copy.deepcopy(repair)
    event = build_event({"contabo_repair": repair})
    assert event["controller_run_id"] == 46170925621 and event["worker_run_id"] == 46170953648
    assert "Fortsetzung ist fehlgeschlagen" in event["cause"]
    assert "neuen Versuchs" in event["cause"]
    assert "Rechenzeitlimit" not in event["text"] and "26.4" not in event["text"]
    assert "kein neuer fertiger Film" in event["done"]
    assert "kein Reparaturjob eingeplant" in event["next"]
    assert "executor_run_id" not in event and event["user_action_required"] is False
    assert repair == before


@pytest.mark.parametrize("state", ["AWAITING_VERIFIED_EDITORIAL_CPU_FIX", "RETRY_ELIGIBLE"])
def test_verified_original_cpu_stop_keeps_its_specific_cause(state):
    event = build_event({"contabo_repair": {
        "request_id": "telegram-3888-trend-2", "source_context_sha256": "a" * 64,
        "controller_run_id": 46167029464, "worker_run_id": 46167059868,
        "state": state, "repair_kind": "EDITORIAL_CPU_TECHNICAL_CONTINUATION",
    }})
    assert event["cause"] == "Die neue Sprecheraufnahme wurde durch ihr Rechenzeitlimit gestoppt."
