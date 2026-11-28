import json
import io
import sys
import textwrap
from contextlib import redirect_stdout
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from tayvoriq_checkpoint_stop_report import record_timeout
from tayvoriq_lifecycle_handoff_v1 import await_completion


@pytest.mark.parametrize("old", [None, {"state": "SUCCESS", "voice_platforms_passed": ["tiktok"]}])
def test_killed_child_always_leaves_bound_terminal_report(tmp_path, old):
    report = tmp_path / "self-heal/report.json"
    if old:
        report.parent.mkdir()
        report.write_text(json.dumps(old))
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"run_id": "91", "execution_run_id": 92,
        "source_request_id": "telegram-3888-trend-2", "source_context_sha256": "a" * 64,
        "implementation_sha": "b" * 40, "quality_gates_weakened": False}))
    result = record_timeout(report, manifest, process_exit=124, seconds=1500,
                            execution_run_id=92, run_attempt=1, at="2026-11-28T14:11:02Z")
    assert json.loads(report.read_text()) == result
    assert result["state"] == "PUBLISHABLE_OUTPUT_RETRY_REQUIRED"
    assert result["timeout"]["seconds"] == 1500
    assert result["timeout"]["execution_run_id"] == 92
    assert "voice_platforms_passed" not in result
    assert not list(report.parent.glob("*.tmp"))
    with pytest.raises(ValueError, match="MANIFEST_UNVERIFIED"):
        record_timeout(report, manifest, process_exit=124, seconds=1500,
                       execution_run_id=93, run_attempt=1)


def test_named_private_controller_is_a_valid_completed_signal():
    run = {"id": 46151125516, "run_attempt": 1, "status": "completed",
           "name": "TAYVORIQ lifecycle bound-decision",
           "path": ".github/workflows/tayvoriq-contabo-controller.yml"}
    assert await_completion(lambda _: run, run["id"], 1) == "COMPLETED"
    with pytest.raises(ValueError, match="WORKFLOW_INVALID"):
        await_completion(lambda _: {**run, "path": ".github/workflows/unrelated.yml"}, run["id"], 1)


def test_executable_hydration_transports_both_bound_scenes_and_rejects_scope_changes(monkeypatch):
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/tayvoriq-deliver-video-now.yml").read_text()
    block = workflow.split("scope=$(python - <<'SCENE'\n", 1)[1].split("          SCENE\n", 1)[0]
    code = compile(textwrap.dedent(block), "actual-workflow-scope", "exec")
    repair = {"repair_kind": "SINGLE_SCENE_CHECKPOINT_REPAIR", "request_id": "approved",
              "controller_run_id": 11, "source_context_sha256": "a" * 64,
              "next_implementation_sha": "b" * 40, "planned_attempts": 1,
              "voice_platforms_passed": True, "quality_gates_weakened": False,
              "scoped_scene_plan_verified": True, "parent_run_id": 10,
              "scenes": [{"platform": "tiktok", "scene": 3}, {"platform": "youtube_shorts", "scene": 3}]}
    request = {"request_id": "approved", "golden_path_run_id": 11,
               "source_context_sha256": "a" * 64, "quality_recovery": repair}
    monkeypatch.setenv("SOURCE_REQUEST_ID_PIN", "approved")
    monkeypatch.setenv("TAYVORIQ_PRODUCTION_RUN_ID", "11")
    monkeypatch.setenv("SOURCE_CONTEXT_SHA256", "a" * 64)
    monkeypatch.setattr("subprocess.check_output", lambda cmd, **_: "b" * 40 if cmd[1] == "rev-parse" else json.dumps(request))
    output = io.StringIO()
    with redirect_stdout(output):
        exec(code, {})
    assert output.getvalue().strip() == "tiktok:3,youtube_shorts:3 10"
    repair["scoped_scene_plan_verified"] = False
    with pytest.raises(AssertionError):
        exec(code, {})
    repair["scoped_scene_plan_verified"] = True
    repair["scenes"][1]["scene"] = 4
    with pytest.raises(AssertionError):
        exec(code, {})
