"""Operator timestamps come from bound events, never the old stop or next poll."""
import base64
from datetime import timedelta
import hashlib
import io
import json

import pytest

from test_tayvoriq_native_voice_corroboration_job import fixture, corroborated, jobs, local, NOW, decide, build_event

QUEUED = "2026-11-29T06:05:00+00:00"
STARTED = "2026-11-29T06:06:00+00:00"
FINISHED = "2026-11-29T06:07:00+00:00"


@pytest.mark.parametrize("status,expected", [("QUEUED", QUEUED), ("RUNNING", STARTED), ("COMPLETED", FINISHED), ("BLOCKED", FINISHED)])
def test_operator_uses_bound_transition_time_and_stable_event_identity(status, expected):
    args, repair, parent, _, job, package, documents, _, read, create = fixture()
    jobs.enqueue(job, read, create, request=args[1], now=NOW)
    documents[jobs.queue_path(job)]["committed_at"] = QUEUED
    if status != "QUEUED":
        value = corroborated(job, package, status=status)
        value.update(started_at=STARTED, completed_at=FINISHED, checked_at=FINISHED)
        documents[jobs.result_path(job)] = {"document": value, "sha": "f" * 40}
    events = []
    for poll in (NOW, NOW + timedelta(minutes=15)):
        observation = jobs.observe(job, read, request=args[1], now=poll)
        state = decide(*args[:3], contabo=repair, native_diagnostic=local.observe(parent, read, now=poll),
            native_corroboration_job=job, native_corroboration=observation)
        events.append(build_event(state))
    assert events[0]["happened_at"] == expected
    assert events[0]["stopped_at"] == repair.get("stopped_at")
    assert events[0]["id"] == events[1]["id"]
    assert events[0]["happened_at"] != repair["stopped_at"]


def test_missing_queue_creation_time_is_null_instead_of_old_failure_or_now():
    args, repair, parent, _, job, _, _, _, read, create = fixture()
    observed = jobs.enqueue(job, read, create, request=args[1], now=NOW)
    state = decide(*args[:3], contabo=repair, native_diagnostic=local.observe(parent, read, now=NOW),
        native_corroboration_job=job, native_corroboration=observed)
    event = build_event(state)
    assert event["happened_at"] is None and event["stopped_at"] == repair["stopped_at"]


@pytest.mark.parametrize("fault", [None, "changed_blob", "multiple_commits", "invalid_time", "unavailable"])
def test_queue_creation_time_requires_unique_commit_and_matching_git_blob(monkeypatch, fault):
    path = ".automation/native-voice-corroborations/" + "a" * 64 + ".json"
    raw = b'{"synthetic_queue":true}\n'
    blob = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
    stamp = "invalid" if fault == "invalid_time" else QUEUED
    commits = [{"sha": "b" * 40, "commit": {"committer": {"date": stamp}}}]
    if fault == "multiple_commits": commits *= 2
    record = {"encoding": "base64", "sha": blob, "content": base64.b64encode(raw).decode()}
    calls = []
    def remote(request, timeout):
        assert request.get_header("Authorization") == "Bearer test-private"
        assert timeout == 15 and request.get_method() == "GET"
        calls.append(request.full_url)
        if fault == "unavailable": raise OSError("unavailable")
        value = commits if "/commits?" in request.full_url else record
        return io.BytesIO(json.dumps(value).encode())
    monkeypatch.setattr(local, "urlopen", remote)
    result = local.queue_commit_time(path, "0" * 40 if fault == "changed_blob" else blob, "test-private")
    assert result == (QUEUED if fault is None else None)
    assert len(calls) <= 2


def test_only_utc_and_chronological_result_timestamps_are_projected():
    assert local.evidence_times({"started_at": FINISHED, "completed_at": STARTED}) == {}
    assert local.evidence_times({"started_at": "2026-11-29T06:06:00", "completed_at": "invalid"}) == {}
    assert local.evidence_times({"completed_at": "2026-11-29T06:07:00Z"}) == {"completed_at": FINISHED}


def test_bound_queue_time_survives_metadata_outage_but_never_another_job_or_blob():
    previous = {"queue_verified": True, "decision_key": "a" * 64, "queue_blob_sha": "b" * 40, "queued_at": QUEUED}
    current = {**previous, "queued_at": None}
    assert local.retain_queue_time(current, previous)["queued_at"] == QUEUED
    for key, value in (("decision_key", "c" * 64), ("queue_blob_sha", "c" * 40), ("queue_verified", False)):
        changed = {**current, key: value, "queued_at": None}
        assert local.retain_queue_time(changed, previous)["queued_at"] is None
