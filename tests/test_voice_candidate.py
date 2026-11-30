from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import sys
from struct import iter_unpack
import wave

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import tayvoriq_voice_candidate as candidate
import tayvoriq_voice_repair_decision as decision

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


def test_wording_repair_is_one_bound_followup_to_the_failed_duration_fit(monkeypatch):
    job, request = approved_request()
    results = {}
    routes = [(candidate.ROUTE, "VOICE_CANDIDATE_SYNTHESIS_TIMEOUT"),
              (candidate.TIMEOUT_ROUTE, "VOICE_CANDIDATE_DURATION_OUTSIDE_TARGET"),
              (candidate.PAUSE_ROUTE, "VOICE_CANDIDATE_BLIND_TRANSCRIPT_CONFLICT"),
              (candidate.WHOLE_AUDIO_ROUTE, "VOICE_CANDIDATE_BLIND_TRANSCRIPT_CONFLICT"),
              (candidate.SENTENCE_ROUTE, "VOICE_CANDIDATE_DURATION_OUTSIDE_TARGET"),
              (candidate.DURATION_ROUTE, "VOICE_CANDIDATE_REPAIRED_TRANSCRIPT_CONFLICT")]
    for run, (route, reason) in enumerate(routes, 123):
        parent = candidate.plan_for(job, CASE, request, route=route)
        key = {k: parent[k] for k in ("decision_key", "request_id", "source_context_sha256")}
        claim = dict(key, run_id=run, status="RUNNING", quality_approved=False)
        result = dict(claim, status="CANDIDATE_REJECTED", reason=reason, variants={})
        if route == candidate.ROUTE:
            result["error_type"] = "TimeoutExpired"
        results[candidate.path(parent, "claim")] = claim
        results[candidate.path(parent, "result")] = result
    monkeypatch.setattr(candidate.review, "document", lambda repo, path: results.get(path))
    plan = candidate.select_plan(job, CASE, request, verify_worker=False)
    assert plan["route"] == candidate.VERIFIED_REPAIR_ROUTE
    assert plan["retained_run_id"] == result["run_id"]
    assert plan["retained_result_sha256"] == candidate.digest(result)
    rejected = dict({key: plan[key] for key in ("decision_key", "request_id", "source_context_sha256")},
        run_id=130, status="CANDIDATE_REJECTED", quality_approved=False, variants={},
        reason="VOICE_CANDIDATE_WORDING_NEEDS_CORROBORATION", wording_repair={
            "input_sha256": plan["platforms"]["youtube_shorts"]["input_sha256"], "audio_sha256": "a" * 64})
    results[candidate.path(plan, "result")] = rejected
    independent = candidate.select_plan(job, CASE, request, verify_worker=False)
    assert independent["route"] == candidate.INDEPENDENT_ROUTE
    assert independent["retained_run_id"] == 130 and independent["retained_result_sha256"] == candidate.digest(rejected)
    conflicting = dict(rejected, decision_key=independent["decision_key"], run_id=131,
        reason="VOICE_CANDIDATE_INDEPENDENT_WORDING_UNRESOLVED", wording_repair={**rejected["wording_repair"],
            "prior_year_check": {"expected_year": "2027", "recognized_year": "2020"},
            "rechecked_year": {"expected_year": "2027", "recognized_year": "2027"}})
    results[candidate.path(independent, "result")] = conflicting
    restore = candidate.select_plan(job, CASE, request, verify_worker=False)
    assert restore["route"] == candidate.RESTORE_YEAR_ROUTE and restore["restore_year"] == "2027"
    assert restore["retake_run_id"] == 127 and restore["retained_run_id"] == 131
    from tayvoriq_independent_asr import REPOSITORY, REVISION
    validated = dict(conflicting, decision_key=restore["decision_key"], run_id=132, wording_repair={
        "input_sha256": restore["platforms"]["youtube_shorts"]["input_sha256"], "independent_asr": REPOSITORY,
        "independent_asr_revision": REVISION, "remaining_issues": [], "audio_sha256": "f" * 64,
        "protected_year_restoration": {"previous_audio_sha256": restore["retained_audio_sha256"], "audio_sha256": "f" * 64}})
    results[candidate.path(restore, "result")] = validated
    third = candidate.select_plan(job, CASE, request, verify_worker=False)
    assert third["route"] == candidate.THIRD_RECOGNIZER_ROUTE and third["retained_run_id"] == 132
    validated["wording_repair"]["remaining_issues"] = ["full_utterance_mismatch"]
    assert candidate.select_plan(job, CASE, request, verify_worker=False) == restore
    rejected["wording_repair"]["input_sha256"] = "0" * 64
    assert candidate.select_plan(job, CASE, request, verify_worker=False) == plan
    result["source_context_sha256"] = "0" * 64
    assert candidate.select_plan(job, CASE, request, verify_worker=False)["route"] == candidate.DURATION_ROUTE
    scoped = candidate.plan_for(job, CASE, request, route=candidate.SENTENCE_ROUTE)
    earlier = results[candidate.path(scoped, "result")]
    earlier["reason"] = "VOICE_CANDIDATE_REPAIRED_TRANSCRIPT_CONFLICT"
    plan = candidate.select_plan(job, CASE, request, verify_worker=False)
    assert plan["route"] == candidate.VERIFIED_REPAIR_ROUTE and plan["retained_run_id"] == earlier["run_id"]


def test_local_model_cannot_order_an_unverified_retake_or_supply_a_new_year(monkeypatch):
    claim = {"effective_month": "januar", "effective_year": "2027"}
    monkeypatch.setattr(decision, "derive_contract", lambda *_: {"claims": [claim], "issues": []})
    compare = decision.year_check({"source_context": {}}, "Ab Januar 2020 liegt die Vergleichsmiete bei 11,83 Euro.")
    assert compare == {"expected_year": "2027", "recognized_year": "2020"}
    spoken = decision.year_check({"source_context": {}}, "Ab Januar zweitausendsiebenundzwanzig gilt der Mietspiegel.")
    assert spoken["recognized_year"] == "2027"

    def reply(request, *, timeout):
        assert request.full_url == "http://127.0.0.1:11434/api/chat" and timeout == 45
        return io.BytesIO(json.dumps({"message": {"content": json.dumps({"action": decision.RETAKE})}}).encode())

    assert decision.choose_action(compare, can_retake=False, open_request=reply)["action"] == decision.RECHECK
    admitted = decision.choose_action(compare, can_retake=True, open_request=reply)
    assert admitted["action"] == decision.RETAKE and admitted["decided_by"] == "OLLAMA"

    def unavailable(*_, **kwargs):
        raise TimeoutError

    fallback = decision.choose_action(compare, can_retake=True, open_request=unavailable)
    assert fallback["action"] == decision.RETAKE and fallback["decided_by"] == "RULES"
    assert fallback["decision_fallback_reason"] == "OLLAMA_TIMEOUT"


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


def test_repair_evidence_aligns_the_same_missing_word_without_identical_transcriptions():
    approved = "Die Stadt hat den Mietspiegel fortgeschrieben und die Daten veröffentlicht."
    assert candidate.corroborates_deviation(approved, approved.replace("Mietspiegel", "Mietspiel"),
                                             approved.replace("Mietspiegel", "Mietspiele"))
    assert not candidate.corroborates_deviation(approved, approved.replace("Mietspiegel", "Mietspiel"),
                                                 approved.replace("veröffentlicht", "geprüft"))


def test_worker_loads_the_checkpoint_before_restoring_and_audits_both_platforms(tmp_path, monkeypatch):
    import tayvoriq_independent_asr

    job, request = approved_request()
    plan = candidate.plan_for(job, CASE, request, route=candidate.RESTORE_YEAR_ROUTE)
    monkeypatch.setenv("GITHUB_REPOSITORY", candidate.review.STUDIO)
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv("GITHUB_RUN_ID", "132")
    monkeypatch.setattr(candidate.review, "active", lambda _: True)
    monkeypatch.setattr(candidate.subprocess, "check_output", lambda *args, **kwargs: plan["implementation"])
    monkeypatch.setattr(candidate.native, "verified_model_identity", lambda _: {})
    monkeypatch.setattr(candidate, "write_once", lambda *args: True)
    monkeypatch.setattr(candidate, "retained_audio", lambda _: (b"original", {}, "prior"))
    monkeypatch.setattr(tayvoriq_independent_asr, "prepare", lambda: tmp_path / "medium")

    def restore(raw, package, scope):
        assert raw == b"original" and scope == plan
        return b"restored", {"year": "2027"}

    calls = []

    def audit(folder, *args, **kwargs):
        calls.append(folder.name)
        assert kwargs["whole"] is True and kwargs["allow_trim"] is True
        assert kwargs["independent_model"] == tmp_path / "medium" and kwargs["fit_package"]
        assert kwargs["retained"] == ((b"restored", {}, "prior") if folder.name == "youtube_shorts" else None)
        return {"checked": True}

    monkeypatch.setattr(candidate, "restore_previous_year", restore)
    monkeypatch.setattr(candidate, "run_variant", audit)
    candidate.run(job, request, plan, tmp_path, tmp_path)
    result = json.loads((tmp_path / "pending-result.json").read_text())
    assert calls == list(candidate.PLATFORMS)
    assert result["status"] == "CANDIDATE_READY" and result["quality_approved"] is False


def test_finalize_records_an_owned_worker_that_ended_without_a_result(tmp_path, monkeypatch):
    job, request = approved_request()
    plan = candidate.plan_for(job, CASE, request, route=candidate.RESTORE_YEAR_ROUTE)
    claim = {k: plan[k] for k in ("request_id", "source_context_sha256", "decision_key")}
    claim.update(run_id=133, status="RUNNING", quality_approved=False)
    records = []
    monkeypatch.setenv("GITHUB_RUN_ID", "133")
    monkeypatch.setattr(candidate.review, "document", lambda *args: claim)
    monkeypatch.setattr(candidate, "write_once", lambda path, payload: records.append((path, payload)))
    candidate.finalize(plan, tmp_path, "")
    assert records[0][0] == candidate.path(plan, "result")
    assert records[0][1]["reason"] == "VOICE_CANDIDATE_WORKER_ENDED_WITHOUT_RESULT"
    records.clear()
    claim["run_id"] = 134
    candidate.finalize(plan, tmp_path, "")
    assert not records


def test_third_recognizer_runs_two_distinct_complete_voice_checks(tmp_path, monkeypatch):
    import tayvoriq_native_completeness_repair_v1 as gate

    package = {"platform": "youtube_shorts"}
    source = "Der geprüfte Text. Die bestätigte Aussage."
    called = []
    monkeypatch.setattr(candidate, "candidate_audio", lambda *args: 34.0)
    monkeypatch.setattr(candidate, "audit_recording", lambda _, text, **kwargs:
                        called.append(kwargs["independent_model"]) or {"transcript": text})
    monkeypatch.setattr(gate, "evaluate_completeness_transcript", lambda p, text: {"passed": p == package and text == source})
    result = candidate.run_variant(tmp_path / "youtube", tmp_path, source, tmp_path, (30.8, 39.2), 120,
        retained=(b"audio", {}), whole=True, fit_package=package, primary_model=Path("medium"),
        independent_model=Path("turbo"))
    assert called == [Path("medium"), Path("turbo")]
    assert result["independent_transcript_sha256"] == result["blind_transcript_sha256"]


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
