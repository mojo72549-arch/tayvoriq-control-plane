"""Recovery uses a saved audit even when TERM prevented a completion report."""
import base64
import hashlib
import io
import json
import sys
import subprocess
import zipfile
from copy import deepcopy
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from tayvoriq_contabo_recovery_decision import (
    DiagnosticEvidenceError, FILES, SCENE_RECOVERY, contabo_decision, private_diagnostics, unpack,
)
from tayvoriq_lifecycle_controller_v1 import decide

REQUEST = "telegram-3888-trend-2"
CONTROLLER = 46151125516
WORKER = 46151147285
ARTIFACT = 15267075228
STUDIO = "mojo72549-arch/shorts-agent-studio"
OLD_SHA, NEW_SHA = "a" * 40, "b" * 40


def bound_request():
    binding = {"request_id": REQUEST, "source_context_sha256": hashlib.sha256(b"{}").hexdigest(),
               "contract_sha256": "contract", "approval_key": "approved"}
    receipt = {**binding, "schema": "tayvoriq-contabo-worker-v1", "status": "FAILED",
               "controller_run_id": CONTROLLER, "worker_run_id": WORKER,
               "failed_step": "Assert publishable production output"}
    request = {**binding, "source": "telegram_trend_approval", "status": "DISPATCHED",
               "source_context": {}, "golden_path_run_id": CONTROLLER,
               "approved_at": "2026-11-28T11:26:00Z", "telegram_message_id": 3888,
               "contabo_handoff": {**receipt, "schema": "tayvoriq-contabo-handoff-v1",
                                   "execution_repository": STUDIO, "quality_gates_weakened": False}}
    pointer = {**binding, "schema": "tayvoriq-active-production-request-v1", "state": "ACTIVE",
               "execution_backend": "contabo_private_runner", "execution_repository": STUDIO,
               "golden_path_run_id": CONTROLLER, "execution_run_id": WORKER}
    run = {"id": CONTROLLER, "head_branch": "main", "status": "completed", "conclusion": "failure",
           "path": ".github/workflows/tayvoriq-contabo-controller.yml", "updated_at": "2026-11-28T14:12:10Z"}
    green = {"schema": "tayvoriq-production-green-v1", "implementation_repository": STUDIO,
             "implementation_sha": NEW_SHA, "full_preflight_passed": True, "quality_gates_weakened": False,
             "single_scene_checkpoint_repair_verified": True, "scoped_scene_plan_verified": True}
    return pointer, request, run, green, receipt


def evidence_files(request):
    binding = {"run_id": str(CONTROLLER), "source_request_id": REQUEST,
               "source_context_sha256": request["source_context_sha256"],
               "implementation_sha": OLD_SHA, "quality_gates_weakened": False}
    audio = {"quality_gates_weakened": False, "premium_voice_contract_passed": True,
             "natural_pacing_contract_passed": True,
             "provider": "chatterbox_multilingual_v3", "human_narrator_quality_profile": True,
             "continuous_narrator_take": True, "artificial_compound_splitting": False,
             "narrator_pitch_shift_applied": False, "internal_hyphen_preserved": True,
             "voice_settings": {"narrator_articulation_preserved": True},
             "worker_report": {"provider": "chatterbox_multilingual", "model_version": "v3", "passed": True,
                               "language_id": "de", "reference_audio_used": True, "chunk_count": 1,
                               "exaggeration": 0.50, "cfg_weight": 0.47},
             **{gate: {"passed": True} for gate in ("deep_voice_gate", "golden_voice_floor",
                                                   "pre_render_transcript_validation", "post_audio_quality_gate")}}
    audio["golden_voice_floor"].update(narrator_pitch_factor=1.0, quality_gates_weakened=False)
    audit = {"passed": False, "quality_gates_weakened": False,
             "audio_reports": {p: {"platform": p, "passed": True, "blockers": [], "similarity": 0.97}
                               for p in ("tiktok", "youtube_shorts")},
             "visual_review": {"passed": False,
                               "scene_export_sha256": {"tiktok": "1" * 64, "youtube_shorts": "2" * 64},
                               "scene_checks": [{"platform": p, "scene": 3, "relevant": False}
                                                for p in ("tiktok", "youtube_shorts")]},
             "blockers": ["score_below_threshold:visual:38<78", "visual_agent:scene_off_topic:tiktok:3",
                          "visual_agent:scene_off_topic:youtube_shorts:3", "visual_agent_recommendation_block"]}
    return {
        "control-plane/production-manifest.json": {**binding, "execution_run_id": str(WORKER)},
        "recovery-checkpoint-meta.json": {**binding, "controller_state": "PUBLISHABLE_OUTPUT_RETRY_REQUIRED"},
        "job/preapproval_ai_audit.json": audit,
        "job/tiktok/audio_report.json": deepcopy(audio),
        "job/youtube_shorts/audio_report.json": deepcopy(audio),
    }


def archive_files(files):
    """Hash the saved inputs before transport, as the checkpoint producer does."""
    encoded = {name: (value if isinstance(value, bytes) else json.dumps(value).encode())
               for name, value in files.items()}
    checkpoint = deepcopy(files["recovery-checkpoint-meta.json"])
    checkpoint["files_sha256"] = {name[4:]: hashlib.sha256(raw).hexdigest()
                                  for name, raw in encoded.items() if name.startswith("job/")}
    checkpoint["files_sha256"].update({"short_tiktok.mp4": "1" * 64, "short_youtube.mp4": "2" * 64})
    encoded["recovery-checkpoint-meta.json"] = json.dumps(checkpoint).encode()
    return encoded


def packed(encoded):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, value in encoded.items():
            archive.writestr(name, value)
    payload = output.getvalue()
    return payload, "sha256:" + hashlib.sha256(payload).hexdigest()


def classify(args, encoded, *, ready=True):
    return contabo_decision(*args, scoped_worker_ready=lambda: ready,
                            diagnostics=lambda _: (ARTIFACT, "2026-11-28T14:11:48Z", unpack(*packed(encoded))))


def test_saved_mietspiegel_audit_routes_only_scene_three_in_both_platforms_without_inventing_timeout():
    args = bound_request()
    proof = classify(args, archive_files(evidence_files(args[1])))
    assert proof["state"] == "RETRY_ELIGIBLE"
    assert proof["repair_kind"] == SCENE_RECOVERY and proof["planned_attempts"] == 1
    assert proof["scoped_scene_plan_verified"] is True
    assert proof["scenes"] == [{"platform": "tiktok", "scene": 3}, {"platform": "youtube_shorts", "scene": 3}]
    assert proof["voice_platforms_passed"] is True and proof["completion_report_missing"] is True
    assert "timeout" not in proof and proof["budget_seconds"] is None and proof["deadline_exceeded"] is None
    assert "next_check_at" not in proof and proof["quality_gates_weakened"] is False
    lifecycle = decide(*args[:3], contabo=proof)
    assert lifecycle["action"] == "CONTABO_QUALITY_RECOVERY"
    assert lifecycle["request_id"] == REQUEST and lifecycle["run_id"] == str(CONTROLLER)


def test_direct_delivery_wrapper_reaches_recovery_only_with_bound_worker_receipt():
    pointer, request, run, green, receipt = bound_request()
    run["path"] = ".github/workflows/tayvoriq-deliver-video-now.yml"
    proof = contabo_decision(pointer, request, run, green, receipt, diagnostics=lambda _: None)
    assert proof["state"] == "DIAGNOSTICS_REQUIRED"
    wrong_worker = {**receipt, "worker_run_id": WORKER + 1}
    assert contabo_decision(pointer, request, run, green, wrong_worker, diagnostics=lambda _: None) is None


def test_present_incomplete_report_uses_the_same_independent_proof():
    args = bound_request()
    files = evidence_files(args[1])
    files["self-heal/report.json"] = {"state": "PUBLISHABLE_OUTPUT_RETRY_REQUIRED", "quality_gates_weakened": False,
                                      "deadline_exceeded": True, "runtime_budget_seconds": 1500,
                                      "timeout": {"kind": "LOCAL_REPAIR_WALL", "execution_run_id": WORKER,
                                                  "seconds": 1500, "process_exit": 124, "at": "2026-11-28T14:11:02Z"}}
    proof = classify(args, archive_files(files))
    assert proof["state"] == "RETRY_ELIGIBLE" and proof["completion_report_missing"] is False
    assert proof["deadline_exceeded"] is True
    assert proof["timeout"] == files["self-heal/report.json"]["timeout"]
    files["self-heal/report.json"]["timeout"]["execution_run_id"] += 1
    assert "timeout" not in classify(args, archive_files(files))


@pytest.mark.parametrize("path", ["job/preapproval_ai_audit.json", "job/tiktok/audio_report.json"])
def test_transport_changes_after_checkpoint_are_rejected_with_a_durable_cause(path):
    args = bound_request()
    encoded = archive_files(evidence_files(args[1]))
    encoded[path] = b'{"passed": true, "quality_gates_weakened": false}'
    proof = classify(args, encoded)
    assert proof["state"] == "DIAGNOSTICS_REQUIRED"
    assert proof["diagnostic_error_code"] == "DIAGNOSTIC_CHECKPOINT_HASH_MISMATCH"
    assert proof["diagnostic_error_files"] == [path]
    assert proof["owner"] == "TAYVORIQ-Produktionstechnik" and proof["decision_required"]
    assert "decision_key" not in proof and "next_check_at" not in proof


@pytest.mark.parametrize("body", [b"{broken", b"null", b"[]"])
def test_a_corrupt_present_report_cannot_impersonate_an_absent_report(body):
    args = bound_request()
    encoded = archive_files(evidence_files(args[1]))
    encoded["self-heal/report.json"] = body
    proof = classify(args, encoded)
    assert proof["state"] == "DIAGNOSTICS_REQUIRED"
    assert proof["diagnostic_error_code"] in {"DIAGNOSTIC_FILE_INVALID_JSON", "DIAGNOSTIC_FILE_INVALID_OBJECT"}
    assert "decision_key" not in proof


def test_missing_voice_evidence_never_becomes_a_visual_only_authorization():
    args = bound_request()
    encoded = archive_files(evidence_files(args[1]))
    del encoded["job/tiktok/audio_report.json"]
    proof = classify(args, encoded)
    assert proof["diagnostic_error_code"] == "DIAGNOSTIC_REQUIRED_FILE_MISSING"
    assert proof["diagnostic_error_files"] == ["job/tiktok/audio_report.json"]


@pytest.mark.parametrize("fault", ["voice", "second_scene", "export", "foreign_request", "extra_blocker"])
def test_an_authenticated_archive_alone_does_not_authorize_an_unsafe_scope(fault):
    args = bound_request()
    files = evidence_files(args[1])
    audit = files["job/preapproval_ai_audit.json"]
    if fault == "voice":
        files["job/tiktok/audio_report.json"]["post_audio_quality_gate"]["passed"] = False
    elif fault == "second_scene":
        audit["blockers"][2] = "visual_agent:scene_off_topic:youtube_shorts:4"
        audit["visual_review"]["scene_checks"][1]["scene"] = 4
    elif fault == "export":
        audit["visual_review"]["scene_export_sha256"]["tiktok"] = "3" * 64
    elif fault == "foreign_request":
        files["control-plane/production-manifest.json"]["source_request_id"] = "other-request"
    elif fault == "extra_blocker":
        audit["blockers"].append("factual_accuracy:unverified_claim")
    proof = classify(args, archive_files(files))
    assert proof["state"] != "RETRY_ELIGIBLE" and "decision_key" not in proof
    if fault == "export":
        assert proof["diagnostic_error_code"] == "DIAGNOSTIC_AUDIT_EXPORT_MISMATCH"
    if fault == "foreign_request":
        assert proof["diagnostic_error_code"] == "DIAGNOSTIC_BINDING_MISMATCH"


def test_new_green_and_executable_scope_capability_are_both_required():
    args = bound_request()
    encoded = archive_files(evidence_files(args[1]))
    assert classify(args, encoded, ready=False)["state"] == "AWAITING_VERIFIED_SCENE_FIX"
    args[3]["scoped_scene_plan_verified"] = False
    assert classify(args, encoded)["state"] == "AWAITING_VERIFIED_SCENE_FIX"
    args[3]["scoped_scene_plan_verified"] = True
    args[3]["implementation_sha"] = OLD_SHA
    assert classify(args, encoded)["state"] == "AWAITING_VERIFIED_SCENE_FIX"


def test_used_scene_repair_is_exhausted_and_cannot_gain_a_second_attempt_from_a_new_sha():
    args = bound_request()
    args[1]["quality_recovery"] = {"controller_run_id": CONTROLLER, "repair_kind": SCENE_RECOVERY}
    proof = classify(args, archive_files(evidence_files(args[1])))
    assert proof["state"] == "RECOVERY_EXHAUSTED" and "decision_key" not in proof


def test_archive_digest_failure_is_distinct_from_missing_completion_report():
    args = bound_request()
    payload, _ = packed(archive_files(evidence_files(args[1])))
    with pytest.raises(DiagnosticEvidenceError) as failure:
        unpack(payload, "sha256:" + "f" * 64)
    assert failure.value.code == "DIAGNOSTIC_ARTIFACT_DIGEST_MISMATCH"


def test_compact_stop_proof_fetches_original_voices_and_keeps_its_observed_timeout(monkeypatch):
    args = bound_request()
    encoded = archive_files(evidence_files(args[1]))
    payload, digest = packed(encoded)
    timeout = {"kind": "LOCAL_REPAIR_WALL", "execution_run_id": WORKER, "process_exit": 124,
               "seconds": 1500, "at": "2026-11-28T14:11:02Z"}
    normalized_report = {"state": "PUBLISHABLE_OUTPUT_RETRY_REQUIRED", "quality_gates_weakened": False,
                         "deadline_exceeded": True, "runtime_budget_seconds": 1500, "timeout": timeout}
    proof = {"schema": "tayvoriq-contabo-stop-proof-v1", "controller_run_id": CONTROLLER,
             "worker_run_id": WORKER, "artifact_id": ARTIFACT, "artifact_digest": digest,
             "stopped_at": "2026-11-28T14:11:48Z", "evidence": [json.loads(encoded[FILES[0]]),
                json.loads(encoded[FILES[1]]), normalized_report, json.loads(encoded[FILES[3]])]}
    calls = []

    def api(command, **_):
        path = command[-1]
        calls.append(path)
        if "/stop-proof/" in path:
            return json.dumps({"content": base64.b64encode(json.dumps(proof).encode()).decode()}).encode()
        assert path.endswith(f"/actions/artifacts/{ARTIFACT}/zip")
        return payload

    monkeypatch.setattr(subprocess, "check_output", api)
    diagnostics = private_diagnostics(WORKER, "test-token", controller=CONTROLLER)
    assert len(calls) == 2 and diagnostics[2][2]["checkpoint_audit_evidence"]["completion_report_missing"] is True
    decision = contabo_decision(*args, diagnostics=lambda _: diagnostics, scoped_worker_ready=lambda: True)
    assert decision["state"] == "RETRY_ELIGIBLE" and decision["voice_platforms_passed"] is True
    assert decision["timeout"] == timeout and decision["deadline_exceeded"] is True
    # A compact JSON proof cannot disguise a changed diagnostic archive.
    proof["artifact_digest"] = "sha256:" + "f" * 64
    with pytest.raises(DiagnosticEvidenceError, match="DIAGNOSTIC_ARTIFACT_DIGEST_MISMATCH"):
        private_diagnostics(WORKER, "test-token", controller=CONTROLLER)


def test_failed_scene_audit_can_close_the_attempt_without_a_skipped_publication_report():
    args = bound_request()
    args[1]["quality_recovery"] = {"controller_run_id": CONTROLLER, "repair_kind": SCENE_RECOVERY}
    encoded = archive_files(evidence_files(args[1]))
    files = (*FILES, "job/publication_quality_gate.json")
    records = unpack(*packed(encoded), files=files)
    assert records[-1] == {}
    decision = contabo_decision(*args, diagnostics=lambda _: (ARTIFACT, "2026-11-28T14:11:48Z", records))
    assert decision["state"] == "RECOVERY_EXHAUSTED" and "decision_key" not in decision


def test_passing_audit_still_requires_the_real_publication_report():
    args = bound_request()
    files = evidence_files(args[1])
    files["job/preapproval_ai_audit.json"]["passed"] = True
    with pytest.raises(DiagnosticEvidenceError) as failure:
        unpack(*packed(archive_files(files)), files=(*FILES, "job/publication_quality_gate.json"))
    assert failure.value.code == "DIAGNOSTIC_REQUIRED_FILE_MISSING"
    assert failure.value.files == ["job/publication_quality_gate.json"]


@pytest.mark.parametrize("similarity", [0.94, float("nan"), float("inf"), True, "invalid"])
def test_audit_pass_flag_cannot_lower_the_human_voice_similarity_floor(similarity):
    args = bound_request()
    files = evidence_files(args[1])
    files["job/preapproval_ai_audit.json"]["audio_reports"]["tiktok"]["similarity"] = similarity
    proof = classify(args, archive_files(files))
    assert proof["state"] == "QUALITY_REPAIR_REQUIRED" and proof["voice_platforms_passed"] is False
    assert "decision_key" not in proof


@pytest.mark.parametrize("fault", ["explicit_failure", "required_missing", "required_floor", "reference", "pitch", "provider"])
def test_passing_final_audit_does_not_override_stronger_or_failed_voice_evidence(fault):
    args = bound_request()
    files = evidence_files(args[1])
    audio = files["job/tiktok/audio_report.json"]
    if fault == "explicit_failure":
        audio["postmux_transcript_validation"] = {"postmux_checked": True, "passed": False, "similarity": 0.99}
    elif fault == "required_missing":
        audio["postmux_validation_required"] = True
    elif fault == "required_floor":
        audio.update(postmux_validation_required=True, postmux_min_similarity=0.99,
                     postmux_transcript_validation={"postmux_checked": True, "passed": True, "similarity": 0.97})
    elif fault == "reference":
        audio["worker_report"]["reference_audio_used"] = False
    elif fault == "pitch":
        audio["golden_voice_floor"]["narrator_pitch_factor"] = 0.9
    elif fault == "provider":
        audio["provider"] = "other-voice"
    # Even an older completion report claiming voice success must not win.
    files["self-heal/report.json"] = {"state": "PUBLISHABLE_OUTPUT_RETRY_REQUIRED", "quality_gates_weakened": False,
                                      "voice_platforms_passed": ["tiktok", "youtube_shorts"],
                                      "repair_target_stages": ["VISUALS"], "runtime_budget_seconds": 1500,
                                      "deadline_exceeded": True,
                                      "timeout": {"kind": "LOCAL_REPAIR_WALL", "seconds": 1500, "job_id": 123,
                                                  "at": "2026-11-28T14:11:02Z"}}
    proof = classify(args, archive_files(files))
    assert proof["state"] == "QUALITY_REPAIR_REQUIRED" and proof["voice_platforms_passed"] is False
    assert "decision_key" not in proof


def test_explicit_required_postmux_proof_can_pass_at_its_stricter_floor():
    args = bound_request()
    files = evidence_files(args[1])
    files["job/tiktok/audio_report.json"].update(
        postmux_validation_required=True, postmux_min_similarity=0.98,
        postmux_transcript_validation={"postmux_checked": True, "passed": True, "similarity": 0.985})
    assert classify(args, archive_files(files))["state"] == "RETRY_ELIGIBLE"


def frame_timing_failure_args():
    args = bound_request()
    args[1]['quality_recovery'] = dict(controller_run_id=CONTROLLER, repair_kind=SCENE_RECOVERY,
                                       ev_two_scene_plan_verified=True)
    files = evidence_files(args[1])
    audit = files['job/preapproval_ai_audit.json']
    audit['blockers'] = ['visual_agent:scene_off_topic:tiktok:1', 'visual_agent:scene_off_topic:tiktok:3']
    files['self-heal/report.json'] = dict(state='PUBLISHABLE_OUTPUT_RETRY_REQUIRED', quality_gates_weakened=False,
        reason='Bound single-scene repair stopped: ValueError: ambiguous frame boundary in duration-only report')
    return args, archive_files(files)


def test_scene_repair_failure_exposes_current_cause_and_keeps_old_code_stopped():
    args, encoded = frame_timing_failure_args()
    proof = classify(args, encoded)
    assert proof['state'] == 'RECOVERY_EXHAUSTED'
    assert proof['failure_code'] == 'AMBIGUOUS_SCENE_FRAME_BOUNDARY'
    assert proof['diagnostic_state'] == 'VERIFIED'
    assert proof['voice_platforms_passed'] is True
    assert 'decision_key' not in proof


def test_verified_new_frame_timing_fix_resumes_same_checkpoint_and_only_two_scenes():
    args, encoded = frame_timing_failure_args()
    args[3]['scene_timing_reconstruction_verified'] = True
    proof = classify(args, encoded)
    assert proof['state'] == 'RETRY_ELIGIBLE'
    assert proof['frame_timing_recovery_verified'] is True
    assert proof['scenes'] == [{'platform': 'tiktok', 'scene': 1}, {'platform': 'tiktok', 'scene': 3}]
    assert proof['planned_attempts'] == 1 and proof['repair_kind'] == SCENE_RECOVERY
    assert proof['quality_gates_weakened'] is False
    assert decide(*args[:3], contabo=proof)['action'] == 'CONTABO_QUALITY_RECOVERY'
    args[1]['quality_recovery_history'] = [{'frame_timing_recovery_verified': True}]
    assert classify(args, encoded)['state'] == 'RECOVERY_EXHAUSTED'


@pytest.mark.parametrize('change', ['same_code', 'unverified', 'wrong_repo', 'used', 'wrong_scope'])
def test_frame_timing_replay_requires_fresh_verified_bounded_fix(change):
    args, encoded = frame_timing_failure_args()
    args[3]['scene_timing_reconstruction_verified'] = True
    if change == 'same_code': args[3]['implementation_sha'] = OLD_SHA
    if change == 'unverified': args[3]['full_preflight_passed'] = False
    if change == 'wrong_repo': args[3]['implementation_repository'] = 'another/repo'
    if change == 'used': args[1]['quality_recovery']['frame_timing_recovery_verified'] = True
    if change == 'wrong_scope': args[1]['quality_recovery']['ev_two_scene_plan_verified'] = False
    assert classify(args, encoded)['state'] == 'RECOVERY_EXHAUSTED'


def repeated_scene_args():
    args, _ = frame_timing_failure_args()
    args[1]['quality_recovery']['frame_timing_recovery_verified'] = True
    files = evidence_files(args[1])
    audit = files['job/preapproval_ai_audit.json']
    audit['blockers'] = ['score_below_threshold:visual:42<78', 'visual_agent:scene_repeated_motif:tiktok:3',
                         'visual_agent_recommendation_block']
    audit['visual_review']['scene_checks'] = [dict(platform=p, scene=str(n), relevant=True,
        distinct=(p,n)!=('tiktok',3)) for p in ('youtube_shorts','tiktok') for n in range(1,7)]
    files['self-heal/report.json'] = dict(state='PUBLISHABLE_OUTPUT_RETRY_REQUIRED',
        quality_gates_weakened=False, reason='Strict visual gate reports retained scene reuse')
    return args, archive_files(files)


def test_repeated_scene_needs_a_verified_clip_guard_and_repairs_only_tiktok_three():
    args, encoded = repeated_scene_args()
    assert classify(args, encoded)['failure_code'] == 'REPEATED_SCENE_MOTIF'
    assert classify(args, encoded)['state'] == 'RECOVERY_EXHAUSTED'
    args[3]['retained_clip_exclusion_verified'] = True
    proof = classify(args, encoded)
    assert proof['state'] == 'RETRY_ELIGIBLE'
    assert proof['scenes'] == [{'platform':'tiktok','scene':3}]
    assert proof['retained_clip_recovery_verified'] is True
    assert proof['quality_failed'] is True and proof['planned_attempts'] == 1
    assert 'ev_two_scene_plan_verified' not in proof
    args[1]['quality_recovery_history'] = [{'retained_clip_recovery_verified':True}]
    assert classify(args, encoded)['state'] == 'RECOVERY_EXHAUSTED'


def test_repeated_scene_cannot_replay_old_code_or_aweakened_gate():
    args, encoded = repeated_scene_args()
    args[3].update(retained_clip_exclusion_verified=True, implementation_sha=OLD_SHA)
    assert classify(args, encoded)['state'] == 'RECOVERY_EXHAUSTED'
    args[3].update(implementation_sha=NEW_SHA, quality_gates_weakened=True)
    assert classify(args, encoded)['state'] == 'RECOVERY_EXHAUSTED'


def unexplained_score_args():
    args, _ = repeated_scene_args()
    args[1]['quality_recovery']['retained_clip_recovery_verified'] = True
    files = evidence_files(args[1])
    audit = files['job/preapproval_ai_audit.json']
    audit.update(blockers=['score_below_threshold:visual:62<78'], thresholds={'visual':78})
    audit['visual_review'].update(score=62, passed=True, blockers=[], scene_checks=[
        dict(platform=p,scene=n,relevant=True,distinct=True)
        for p in ('youtube_shorts','tiktok') for n in range(1,7)])
    return args, files


def test_unexplained_low_visual_pass_requires_verified_audit_contract_once():
    args, files = unexplained_score_args()
    encoded = archive_files(files)
    proof = classify(args, encoded)
    assert proof['failure_code'] == 'VISUAL_SCORE_EXPLANATION_MISSING'
    assert proof['state'] == 'RECOVERY_EXHAUSTED'
    args[3]['visual_score_contract_verified'] = True
    proof = classify(args, encoded)
    assert proof['state'] == 'RETRY_ELIGIBLE'
    assert proof['decision_required'] == 'AUDIT_IDENTICAL_EXPORTS_WITH_EXPLAINED_SCORES'
    assert proof['visual_score_contract_recovery_verified'] and proof['planned_attempts'] == 1
    args[1]['quality_recovery_history'] = [{'visual_score_contract_recovery_verified':True}]
    assert classify(args, encoded)['state'] == 'RECOVERY_EXHAUSTED'


@pytest.mark.parametrize('fault', ['real_scene_defect','low_recommendation','same_code','weak_gate'])
def test_audit_contract_continuation_never_bypasses_real_failure_or_repeats_old_code(fault):
    args, files = unexplained_score_args()
    args[3]['visual_score_contract_verified'] = True
    if fault == 'real_scene_defect': files['job/preapproval_ai_audit.json']['visual_review']['scene_checks'][0]['relevant'] = False
    if fault == 'low_recommendation': files['job/preapproval_ai_audit.json']['visual_review']['passed'] = False
    if fault == 'same_code': args[3]['implementation_sha'] = OLD_SHA
    if fault == 'weak_gate': args[3]['quality_gates_weakened'] = True
    assert classify(args, archive_files(files))['state'] == 'RECOVERY_EXHAUSTED'
