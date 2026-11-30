from datetime import datetime, timedelta, timezone
import hashlib
import io
from pathlib import Path
import sys
from struct import iter_unpack
import wave

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import tayvoriq_voice_candidate as candidate

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
SOURCE = {"facts": ["Belegter Fakt."]}
SOURCES = candidate.digest(SOURCE)
CONTRACT = "a" * 64
JOB = dict(decision_key="b" * 64, request_id="approved-example", source_context_sha256=SOURCES,
           controller_run_id=10, worker_run_id=11, raw_audio_sha256="c" * 64)
CASE = dict(minimum_seconds=30.8, maximum_seconds=39.2)


def approved_request():
    package = dict(editorial_duration_contract=dict(minimum_duration_seconds=30.8, maximum_duration_seconds=39.2))
    text = "Der geprüfte Text. Die bestätigte Aussage.\n"
    plan = dict(package_content_sha256=candidate.digest(package), input_text=text,
                input_file_sha256=hashlib.sha256(text.encode()).hexdigest())
    job = dict(JOB, input_sha256=plan["input_file_sha256"])
    claim = dict(job, repair_kind="NATIVE_SPEECH_COMPLETENESS_REPAIR", state="DISPATCHED", contract_sha256=CONTRACT,
                 next_implementation_sha="d" * 40, quality_gates_weakened=False,
                 block_plan_by_platform={p: dict(plan) for p in candidate.PLATFORMS})
    delivery = dict(calibrated_compiled_plan=dict(variants={p: dict(text_package=package) for p in candidate.PLATFORMS}))
    return job, dict(source="telegram_trend_approval", telegram_message_id=12, status="DISPATCHED",
                     golden_path_run_id=10, contract_sha256=CONTRACT, source_context=SOURCE,
                     calibrated_native_delivery=delivery, native_speech_completeness_repair=claim)


def test_plan_uses_both_original_scripts_and_rejects_edited_audio_input():
    job, request = approved_request()
    plan = candidate.plan_for(job, CASE, request)
    assert set(plan["platforms"]) == set(candidate.PLATFORMS)
    assert candidate.plan_for(dict(job, worker_run_id=12), CASE, request) is None
    request["native_speech_completeness_repair"]["block_plan_by_platform"]["tiktok"]["input_text"] += "Geändert."
    with pytest.raises(ValueError, match="PACKAGE_CHANGED"):
        candidate.plan_for(job, CASE, request)


def test_queue_is_idempotent_and_reports_an_absent_worker():
    job, request = approved_request()
    plan = candidate.plan_for(job, CASE, request)
    queue, writes = {}, []

    def create(path, document):
        writes.append(path)
        queue[path] = dict(document=document, committed_at=NOW.isoformat())

    assert candidate.dispatch(plan, NOW, queue.get, create)["status"] == "QUEUED"
    assert candidate.dispatch(plan, NOW + timedelta(minutes=5), queue.get, create)["status"] == "WORKER_ACCEPTANCE_OVERDUE"
    assert len(writes) == 1


def test_only_a_completed_timeout_without_a_reusable_variant_admits_the_followup(monkeypatch):
    job, request = approved_request()
    plan = candidate.plan_for(job, CASE, request)
    identity = {k: plan[k] for k in ("decision_key", "request_id", "source_context_sha256")}
    claim = dict(identity, run_id=123, status="RUNNING", quality_approved=False)
    failure = dict(claim, status="CANDIDATE_REJECTED", error_type="TimeoutExpired", quality_approved=False, variants={})
    remote = dict(id=123, run_attempt=1, path=".github/workflows/" + candidate.WORKFLOW, status="in_progress")
    monkeypatch.setattr(candidate.review, "document", lambda repo, path: failure if path.endswith("result.json") else claim)
    monkeypatch.setattr(candidate.review, "api", lambda *args: remote)
    assert candidate.select_plan(job, CASE, request) == plan
    remote["status"] = "completed"
    alternate = candidate.select_plan(job, CASE, request)
    assert alternate["route"] == candidate.TIMEOUT_ROUTE
    assert alternate["decision_key"] != plan["decision_key"]
    assert alternate["timed_out_result_sha256"] == candidate.digest(failure)
    failure["variants"] = {"youtube_shorts": {"audio_sha256": "a" * 64}}
    assert candidate.select_plan(job, CASE, request) == plan
    failure.update(variants={}, error_type="ValueError")
    assert candidate.select_plan(job, CASE, request) == plan


def test_candidate_keeps_all_words_and_original_length_window():
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setparams((1, 2, 8000, 0, "NONE", ""))
        audio.writeframes(b"\x00\x10" * (35 * 8000))
    words = "Erster Satz. Zweiter Satz."
    report = dict(passed=True, model_version="v3", model_version_fallback=False, reference_audio_used=True,
                  chunks=["Erster Satz.", "Zweiter Satz."])
    assert candidate.candidate_audio(buffer.getvalue(), report, words, (30.8, 39.2)) == 35
    with pytest.raises(ValueError, match="DURATION_OUTSIDE_TARGET"):
        candidate.candidate_audio(buffer.getvalue(), report, words, (30.8, 34.9))
    with pytest.raises(ValueError, match="GENERATOR_UNVERIFIED"):
        candidate.candidate_audio(buffer.getvalue(), report, "Erster Satz. Anderer Satz.", (30.8, 39.2))


def test_quiet_repair_removes_only_near_silent_samples_and_caps_the_edit():
    speech = b"\x00\x10" * (7 * 24000)
    quiet = b"\x10\x00" * (24000 // 2)
    source = (speech + quiet) * 5 + speech
    original = io.BytesIO()
    with wave.open(original, "wb") as audio:
        audio.setparams((1, 2, 24000, 0, "NONE", ""))
        audio.writeframes(source)
    repaired, cuts = candidate.trim_quiet_pauses(original.getvalue(), 44.0)
    assert cuts
    with wave.open(io.BytesIO(repaired)) as audio:
        revised = audio.readframes(audio.getnframes())
        assert audio.getnframes() / 24000 <= 44.0
    assert sum(value == 4096 for (value,) in iter_unpack("<h", revised)) == 7 * 24000 * 6
    assert all(set(source[2 * a:2 * b]) <= {0, 16} for a, b in cuts)
    with pytest.raises(ValueError, match="QUIET_TRIM_LIMIT"):
        candidate.trim_quiet_pauses(original.getvalue(), 40.0)
    [(first, last, rate, actual)] = list(candidate.whole_recording(repaired))
    assert first == 0 and last * 2 == len(revised) and rate == 24000 and actual == repaired
