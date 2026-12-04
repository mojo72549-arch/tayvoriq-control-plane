import sys
from hashlib import sha256
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import tayvoriq_tiktok_cta_repair as cta
from tayvoriq_contabo_operator_event import build_event
import tayvoriq_contabo_recovery_decision as recovery
from tayvoriq_lifecycle_controller_v1 import decide
from tayvoriq_tiktok_cta_worker import receipt


def repair():
    return dict(repair_kind="PRE_VOICE_CTA_REPAIR", state="QUALITY_REPAIR_REQUIRED", failure_code="VOICE_CTA_MORPHOLOGY",
                request_id="telegram-4060-trend-1", source_context_sha256="b" * 64, controller_run_id=10, worker_run_id=11,
                implementation_sha="a" * 40, artifact_id=12, artifact_digest="sha256:" + "c" * 64,
                input_checkpoint_sha256="d" * 64, platform="tiktok", required_cta="Folge dem Kanal",
                recognized_cta="Folge den Kanal", quality_gates_weakened=False)


def test_owns_one_repair_and_reports_worker_claim_without_granting_review():
    data = repair()
    job = cta.build_job(data)
    state = {}
    created = []

    def create(path, document):
        created.append(path)
        state[path] = {"document": document}

    assert cta.enqueue(job, state.get, create)["status"] == "QUEUED"
    assert cta.enqueue(job, state.get, create)["status"] == "QUEUED"
    assert len(created) == 1
    binding = {key: data[key] for key in ("request_id", "source_context_sha256")}
    pointer = {**binding, "schema": "tayvoriq-active-production-request-v1", "state": "ACTIVE",
               "golden_path_run_id": 10, "contract_sha256": "contract", "approval_key": "approved",
               "execution_backend": "contabo_private_runner"}
    request = {**pointer, "source": "telegram_trend_approval", "status": "DISPATCHED"}
    action = decide(pointer, request, {}, contabo=data, tiktok_cta_repair={"status": "NOT_QUEUED"})
    assert action["action"] == cta.ACTION and action["tiktok_cta_repair_job"] == job
    claim = {"schema": cta.RESULT, "job": job, "status": "RUNNING", "executor_run_id": 13}
    state[cta.RECEIPTS + job["decision_key"] + "-claim.json"] = {"document": claim}
    decision = decide(pointer, request, {}, contabo=data, tiktok_cta_repair=cta.observe(job, state.get))
    assert decision["action"] == "NONE"
    event = build_event(decision)
    assert "Contabo nimmt den TikTok-Schlusssatz" in event["next"]
    assert event["executor_run_id"] == 13 and not event["user_action_required"]
    state[cta.RECEIPTS + job["decision_key"] + ".json"] = {"document": {**claim, "status": "SUCCEEDED"}}
    with pytest.raises(ValueError, match="AUDIO_PROOF_MISSING"):
        cta.observe(job, state.get)


def test_rejects_an_unbound_source_or_unrelated_platform():
    data = repair()
    with pytest.raises(ValueError, match="SCOPE_INVALID"):
        cta.build_job({**data, "platform": "youtube_shorts"})
    with pytest.raises(ValueError, match="BINDING_INVALID"):
        cta.build_job({**data, "input_checkpoint_sha256": ""})


def test_worker_claim_supplies_the_queue_key_to_the_receipt_writer(monkeypatch):
    monkeypatch.setenv("GITHUB_RUN_ID", "13")
    job = cta.build_job(repair())
    claim = receipt(job, "RUNNING")
    assert claim["decision_key"] == job["decision_key"] and claim["job"] == job


def test_rejected_narration_selects_one_bound_calibrated_repair(monkeypatch):
    monkeypatch.setenv("GITHUB_RUN_ID", "13")
    data = repair()
    primary = cta.build_job(data)
    alternate = cta.build_job(data, cta.CALIBRATED)
    state = {}
    for job in (primary, alternate):
        state[cta.QUEUE + job["decision_key"] + ".json"] = {"document": job}
    failure = receipt(primary, "FAILED", error="CTA_REPAIR_WORDING_NOT_VERIFIED")
    state[cta.RECEIPTS + primary["decision_key"] + ".json"] = {"document": failure}
    assert cta.observe_repair(data, state.get)["status"] == "QUEUED"
    assert cta.observe_repair(data, state.get)["profile"] == cta.CALIBRATED
    state[cta.RECEIPTS + alternate["decision_key"] + ".json"] = {"document": receipt(alternate, "FAILED")}
    assert cta.observe_repair(data, state.get)["status"] == "FAILED"
    state[cta.RECEIPTS + alternate["decision_key"] + ".json"]["document"]["error"] = "CTA_REPAIR_WORDING_NOT_VERIFIED"
    assert cta.observe_repair(data, state.get) == {"status": "NOT_QUEUED", "next_check_at": None, "profile": cta.PLAIN}
    failure["error"] = "CTA_REPAIR_PYTHON_RUNTIME_UNAVAILABLE"
    assert cta.observe_repair(data, state.get)["error"] == "CTA_REPAIR_PYTHON_RUNTIME_UNAVAILABLE"


def test_plain_cta_restarts_only_with_both_checked_plans_and_a_verified_implementation(monkeypatch):
    monkeypatch.setenv("STUDIO_READ_TOKEN", "test-local-fixture")
    monkeypatch.setattr(recovery, "private_pre_voice_cta_ready", lambda token, revision: True)
    data = repair()
    job = cta.build_job(data, cta.PLAIN)
    key = job["decision_key"]
    result = dict(schema=cta.RESULT, job=job, status="SUCCEEDED", executor_run_id=13, result_artifact_id=44,
                  independently_verified=True, audio_sha256="1" * 64, text_sha256=sha256(cta.PLAIN_CTA.encode()).hexdigest())
    state = {cta.QUEUE + key + ".json": {"document": job}, cta.RECEIPTS + key + ".json": {"document": result}}
    monkeypatch.setattr(cta, "client", lambda _: (state.get, None))
    green = dict(schema="tayvoriq-production-green-v1", implementation_repository=recovery.STUDIO,
                 full_preflight_passed=True, quality_gates_weakened=False, implementation_sha="f" * 40)
    inputs = [{"platform": "tiktok", "checkpoint_sha256": data["input_checkpoint_sha256"]},
              {"platform": "youtube_shorts", "checkpoint_sha256": "0" * 64}]
    failed = dict(data)
    recovery.cta_restart(failed, {}, {}, green, inputs[:1])
    assert failed == data
    recovery.cta_restart(failed, {}, {}, {**green, "full_preflight_passed": False}, inputs)
    assert failed == data
    recovery.cta_restart(failed, {}, {}, green, inputs)
    assert failed["state"] == "RETRY_ELIGIBLE" and failed["repair_kind"] == cta.RESTART
    assert failed["plain_cta_evidence"]["result_artifact_id"] == 44
