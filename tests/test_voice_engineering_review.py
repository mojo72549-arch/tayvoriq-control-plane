"""Regression coverage for a terminal diagnosis that previously had no successor."""
import io
import json
from pathlib import Path
import sys
import wave
import zipfile
from datetime import datetime, timezone

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import tayvoriq_voice_engineering_review as review
from tayvoriq_contabo_operator_event import build_event


def archive():
    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        out.writeframes(b"\0\0" * 8000)
    audio, script = buf.getvalue(), b"Beispieltext.\n"
    core = dict(request_id="another-approved-trend", source_context_sha256="a" * 64,
                controller_run_id=21, worker_run_id=22, raw_audio_sha256=review.sha(audio),
                input_sha256=review.sha(script))
    first = dict(**core, raw_audio={"frames": 8000, "sample_rate": 8000, "channels": 1},
                 utterance_completeness={"evidence": {"segments": [dict(start=0, end=1, text="erste Lesart")]}})
    second = dict(**core, transcript_evidence={"transcript": "zweite Lesart"})
    job = dict(**core, decision_key="d" * 64, parent_diagnostic_result_sha256=review.digest(first),
               parent_corroboration_result_sha256=review.digest(second))
    result = dict(**core, executor_run_id=25, status="BLOCKED", error_code="ADJUDICATION_EXECUTION_FAILED")
    obs = dict(status="BLOCKED", executor_run_id=25, result_content_sha256=review.digest(result))
    fail = dict(source_context_sha256=core["source_context_sha256"], execution_controller_run_id=21,
                execution_worker_run_id=22, duration_contract={"minimum_duration_seconds": .7, "maximum_duration_seconds": .9})
    files = {"adjudication-job.json": job, "adjudication-result.json": result,
             "parent-diagnostic-result.json": first, "parent-corroboration-result.json": second,
             "native_voice_failure_receipt.json": fail, review.WAV: audio, review.SCRIPT: script}
    return files, job, obs


def packed(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, value in files.items():
            z.writestr(name, value if isinstance(value, bytes) else review.json_bytes(value))
    return buf.getvalue()


def test_inspection_retains_audio_without_inventing_transport_evidence_or_authorizing_voice():
    files, job, obs = archive()
    case, media = review.inspect_archive(packed(files), job, obs)
    assert media["aufnahme.wav"] == files[review.WAV]
    assert not case["final_transcript_present"] and case["observed_provider_status"] is None
    assert case["duration_seconds"] == 1 and not case["new_provider_calls"] and not case["quality_approved"]
    assert review.followup_plan(case, json.loads(media["hoerbefund.json"])) is None


@pytest.mark.parametrize("name", [review.WAV, review.SCRIPT, "parent-corroboration-result.json", "adjudication-result.json"])
def test_inspection_rejects_mixed_or_changed_evidence(name):
    files, job, obs = archive()
    files[name] = files[name] + b"x" if isinstance(files[name], bytes) else {**files[name], "extra": 1}
    with pytest.raises(ValueError):
        review.inspect_archive(packed(files), job, obs)


@pytest.mark.parametrize("verdict,kind", [("ABWEICHUNG", "LOCAL_SPEECH_REPAIR_ENGINEERING"),
                                         ("UNKLAR", "LOCAL_SPEECH_REPAIR_ENGINEERING"),
                                         ("VOLLSTAENDIG", "NATIVE_DURATION_ENGINEERING")])
def test_listener_decision_routes_one_scoped_plan(verdict, kind):
    files, job, obs = archive()
    case, media = review.inspect_archive(packed(files), job, obs)
    form = json.loads(media["hoerbefund.json"])
    form.update(entscheidung=verdict, gehoerter_wortlaut="Beispieltext.", vollstaendig_angehoert=True,
                stellen=[] if verdict == "VOLLSTAENDIG" else [{"sekunde": 0.2, "beobachtung": "unklare Silbe"}])
    plan = review.followup_plan(case, form)
    assert plan["kind"] == kind and not plan["production_dispatch_authorized"]
    assert ("target_window_seconds" in plan) == (verdict == "VOLLSTAENDIG")
    form["raw_audio_sha256"] = "f" * 64
    with pytest.raises(ValueError):
        review.followup_plan(case, form)


def test_lifecycle_reuses_private_case_and_confirms_receipt_before_reporting(monkeypatch):
    files, job, obs = archive()
    state = {"native_voice_adjudication": obs}
    docs, writes = {}, []
    case, media = review.inspect_archive(packed(files), job, obs)
    folder = review.ROOT + "/" + job["decision_key"]
    monkeypatch.setenv("GITHUB_RUN_ID", "97")
    monkeypatch.setattr(review, "bound_job", lambda s: job)
    monkeypatch.setattr(review, "active", lambda j: True)
    monkeypatch.setattr(review, "collect", lambda j, o: (case.copy(), media.copy()))
    monkeypatch.setattr(review, "document", lambda repo, path, ref="main": docs.get(path))
    monkeypatch.setattr(review, "engineering_ticket", lambda *a: "https://github.com/" + review.STUDIO + "/issues/1")
    monkeypatch.setattr(review, "deliver_followup", lambda t, *a: t + "#issuecomment-2")
    def save(folder, files, msg, job, sentinel):
        writes.append(sentinel)
        for k, v in files.items():
            if k.endswith(".json"):
                docs[folder + "/" + k] = json.loads(v)
    monkeypatch.setattr(review, "save_new_files", save)
    def api(repo, path):
        if path == "git/ref/heads/main":
            return {"object": {"sha": "c" * 40}}
        if path.startswith("contents/"):
            return [{"name": n, "type": "file", "sha": review.git_blob(media[n])}
                    for n in ("aufnahme.wav", "sprechertext.txt")]
        if path.startswith("commits?"):
            return [{"sha": "d" * 40, "author": {"type": "User", "login": "reviewer"},
                     "commit": {"committer": {"date": "2026-01-01T12:04:00Z"}}}]
        raise AssertionError(path)
    monkeypatch.setattr(review, "api", api)
    now = datetime(2026, 1, 1, 12, 1, tzinfo=timezone.utc)
    for _ in range(2):
        review.process(state, now=now)
    assert writes == ["case.json"] and state["state"] == "AWAITING_SPEECH_REVIEW"
    assert state["next_check_at"].endswith("12:05:00+00:00")
    docs[folder + "/hoerbefund.json"].update(entscheidung="VOLLSTAENDIG", vollstaendig_angehoert=True,
                                             gehoerter_wortlaut="Beispieltext.")
    for _ in range(2):
        review.process(state, now=now)
    assert len(writes) == 2 and state["state"] == "VOICE_ENGINEERING_FOLLOWUP_READY"
    assert state["voice_engineering"]["hearing"] == "VOLLSTAENDIG"


def test_operator_sees_engineering_decision_and_no_spurious_delivery():
    repair = dict(state="RECOVERY_EXHAUSTED", request_id="x", source_context_sha256="f" * 64,
                  controller_run_id=21, worker_run_id=22)
    case = {"case_url": "private-case", "ticket_url": "private-issue", "engineering_run_id": 97,
            "opened_at": "2026-01-01T12:01:00Z", "final_transcript_present": False}
    event = build_event(dict(contabo_repair=repair, voice_engineering=case, state="AWAITING_SPEECH_REVIEW",
                             next_check_at="2026-01-01T12:05:00Z"))
    assert event["state"] == "AWAITING_SPEECH_REVIEW" and event["ticket_url"] in event["next"]
    assert event["engineering_run_id"] == 97 and "keine Aktion nötig" not in event["text"]


def test_listening_windows_only_locate_disagreements_and_preserve_the_pcm_samples():
    files, _, _ = archive()
    segments = [dict(start=0, end=.3, text="6,1 Prozent."), dict(start=.4, end=.8, text="für Mieter")]
    windows, clips = review.listening_windows(files[review.WAV], segments, "6,1% Vermieter")
    assert len(windows) == 1 and windows[0]["differences"] == [{"local": "für mieter", "independent": "vermieter"}]
    w = windows[0]
    with wave.open(io.BytesIO(files[review.WAV])) as src, wave.open(io.BytesIO(clips[w["file"]])) as clip:
        src.setpos(round(w["start"] * src.getframerate()))
        assert clip.readframes(clip.getnframes()) == src.readframes(clip.getnframes())
    assert review.listening_windows(files[review.WAV], segments, "6,1% für Mieter") == ([], {})


def test_public_controller_queues_evidence_and_only_mirrors_a_confirmed_private_case(monkeypatch):
    files, job, obs = archive()
    state = {"native_voice_adjudication": obs}
    now = datetime(2026, 1, 1, 12, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(review, "bound_job", lambda s: job)
    seen = {}
    monkeypatch.setattr(review, "document", lambda repo, path: seen.get(path))
    wakes = []
    monkeypatch.setattr(review, "queue_private_review", lambda j: wakes.append(j["decision_key"]))
    monkeypatch.setattr(review, "api", lambda *a, **kw: pytest.fail("unexpected network write"))
    review.observe(state, now)
    assert state["state"] == "VOICE_ENGINEERING_AWAITING_RECEIPT" and "voice_engineering" not in state
    packet = {key: job[key] for key in review.IDENTITY}
    case = {"decision_key": job["decision_key"], "provider_attempt_run_id": obs["executor_run_id"], "engineering_run_id": 99,
            "case_url": "https://github.com/" + review.STUDIO + "/tree/main/" + review.ROOT + "/" + job["decision_key"],
            "ticket_url": "https://github.com/" + review.STUDIO + "/issues/1"}
    packet.update(schema="tayvoriq-private-voice-engineering-observation-v1", state="AWAITING_SPEECH_REVIEW",
                  reason="VOICE_ENGINEERING_CASE_ACCEPTED", result_content_sha256=obs["result_content_sha256"], voice_engineering=case)
    seen[review.observation_path(job)] = packet
    review.observe(state, now)
    assert state["voice_engineering"] == case and wakes == [job["decision_key"]]
    packet["raw_audio_sha256"] = "a" * 64
    with pytest.raises(ValueError):
        review.observe(state, now)


def test_private_github_redirect_drops_auth_and_refuses_redirected_writes():
    from urllib.request import Request
    r = Request("https://api.github.com/repos/" + review.STUDIO + "/actions/artifacts/1/zip")
    r.add_unredirected_header("Authorization", "Bearer example")
    handler = review.GitHubRedirect()
    hop = handler.redirect_request(r, None, 302, "redirect", {}, "https://archive.example/file.zip")
    assert not hop.has_header("Authorization")
    with pytest.raises(ValueError):
        handler.redirect_request(Request(r.full_url, method="POST"), None, 302, "", {}, "https://archive.example/file.zip")


def test_verified_followup_is_delivered_once_to_existing_work_order(monkeypatch):
    comments = []
    def api(repo, path, method="GET", body=None):
        if method == "GET":
            return comments
        row = {"body": body["body"], "html_url": "https://github.com/" + review.STUDIO + "/issues/3#issuecomment-4"}
        comments.append(row)
        return row
    monkeypatch.setattr(review, "api", api)
    data = dict(review_commit="f" * 40, kind="LOCAL_SPEECH_REPAIR_ENGINEERING", affected_spans=[{}])
    args = ("https://github.com/" + review.STUDIO + "/issues/3", "https://github.com/x/y/tree/main/case", "order.json", data)
    assert review.deliver_followup(*args) == review.deliver_followup(*args)
    assert len(comments) == 1 and "Zeitmarken" in comments[0]["body"]


def test_private_consumers_wake_once_for_unchanged_exhausted_source(monkeypatch):
    files, job, obs = archive()
    queue, writes = {}, []
    def create(path, wake):
        queue[path] = {"document": wake}
        writes.append(path)
    monkeypatch.setattr(review, "active", lambda job: True)
    monkeypatch.setattr(review.adjudication.local, "client", lambda token: (queue.get, create))
    for _ in range(2):
        review.queue_private_review(job)
    assert len(writes) == 1 and queue[writes[0]]["document"]["additional_provider_calls"] == 0


def test_queue_push_waits_for_its_canonical_decision_before_processing(monkeypatch, tmp_path):
    _, job, _ = archive()
    key = job["decision_key"]
    event = tmp_path / "push.json"
    event.write_text(json.dumps({"commits": [{"added": [".automation/native-voice-engineering/" + key + ".json"]}]}))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    assert review.wake_key() == key
    states = iter([{}, {"job": job}])
    monkeypatch.setattr(review, "document", lambda repo, path: next(states) if repo == review.CONTROL else job)
    monkeypatch.setattr(review, "bound_job", lambda state: state.get("job"))
    monkeypatch.setattr(review, "active", lambda candidate: candidate == job)
    waits = []
    monkeypatch.setattr(review.time, "sleep", waits.append)
    class Recognized(Exception):
        pass
    def process(state, now):
        assert state["job"] == job
        raise Recognized()
    monkeypatch.setattr(review, "process", process)
    with pytest.raises(Recognized):
        review.worker()
    assert waits == [5]


def test_clock_event_checks_current_binding_and_deadline_again_on_arrival(monkeypatch):
    _, job, _ = archive()
    now = datetime(2026, 11, 29, 19, 30, 50, tzinfo=timezone.utc)
    payload = {k: job[k] for k in ("request_id", "controller_run_id", "worker_run_id", "decision_key")}
    payload["scheduled_epoch"] = int(now.timestamp()) - 50
    pointer = dict(state="ACTIVE", execution_backend="contabo_private_runner", request_id=job["request_id"],
                   source_context_sha256=job["source_context_sha256"], golden_path_run_id=job["controller_run_id"],
                   execution_run_id=job["worker_run_id"])
    state = dict(state="AWAITING_SPEECH_REVIEW", decision_owner="tayvoriq-agent-orchestrator-v2",
                 checked_at="2026-11-29T19:26:00Z", next_check_at="2026-11-29T19:30:00Z")
    monkeypatch.setattr(review, "bound_job", lambda s:job)
    assert review.due_wakeup(payload, pointer, state, now)
    assert not review.due_wakeup({**payload, "decision_key": "0" * 64}, pointer, state, now)
    assert not review.due_wakeup(payload, {**pointer, "execution_run_id": 1}, state, now)
    assert not review.due_wakeup(payload, pointer, {**state, "next_check_at": "2026-11-29T19:35:00Z"}, now)
    assert not review.due_wakeup({**payload, "scheduled_epoch": int(now.timestamp())-1201}, pointer, state, now)
