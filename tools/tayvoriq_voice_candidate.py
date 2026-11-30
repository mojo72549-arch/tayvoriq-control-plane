"""One request-bound local synthesis alternative after retained speech evidence fails."""
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from array import array
import io
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
import wave
import zipfile

from tayvoriq_native_voice_diagnostic_job import client, digest, require
import tayvoriq_calibrated_native_delivery_v1 as native
import tayvoriq_segmented_voice as segments
import tayvoriq_voice_engineering_review as review

ROUTE = "contabo-native-two-block-voice-v1"
TIMEOUT_ROUTE = "contabo-native-two-block-voice-after-cpu-timeout-v1"
PAUSE_ROUTE = "contabo-native-reuse-audio-remove-proven-silence-v1"
WHOLE_AUDIO_ROUTE = "contabo-retained-contiguous-blind-speech-check-v1"
SENTENCE_ROUTE = "contabo-retained-scoped-sentence-repair-v1"
DURATION_ROUTE = "contabo-retained-sentence-repair-pause-fit-v1"
VERIFIED_REPAIR_ROUTE = "contabo-retained-verified-wording-repair-v1"
INDEPENDENT_ROUTE = "contabo-retained-independent-wording-check-v1"
RESTORE_YEAR_ROUTE = "contabo-retained-restore-conflicting-year-v2"
THIRD_RECOGNIZER_ROUTE = "contabo-retained-third-recognizer-v1"
DURATION_FAILURES = {"VOICE_CANDIDATE_QUIET_TRIM_LIMIT", "VOICE_CANDIDATE_NOT_ENOUGH_PROVEN_SILENCE",
                     "VOICE_CANDIDATE_DURATION_OUTSIDE_TARGET"}
WORKFLOW = "tayvoriq-voice-candidate.yml"
PLATFORMS = ("youtube_shorts", "tiktok")
SYNTHESIS_SECONDS = 480
ASR_SECONDS = 180
WORDING_ASR_SECONDS = 110
RESTORED_SENTENCE_SYNTHESIS_SECONDS = 420
RUN_MINUTES = 25
TIMEOUT_CONTINUATION_SECONDS = 660
TIMEOUT_CONTINUATION_MINUTES = 30


def path(plan, leaf):
    return f".automation/voice-candidates/{plan['decision_key']}.json" if leaf == "queue" else (
        f"run-status/voice-candidates/{plan['decision_key']}/{leaf}.json")


def plan_for(job, case, request, *, route=ROUTE):
    claim = request.get("native_speech_completeness_repair") or {}
    if (claim.get("repair_kind") != "NATIVE_SPEECH_COMPLETENESS_REPAIR" or claim.get("state") != "DISPATCHED"
            or any(job[k] != claim.get(k) for k in ("request_id", "source_context_sha256", "controller_run_id", "worker_run_id"))):
        return None
    original = request["calibrated_native_delivery"]
    implementation = claim["next_implementation_sha"]
    require(request.get("source") == "telegram_trend_approval" and request.get("telegram_message_id")
            and request.get("status") == "DISPATCHED" and not request.get("production_completion")
            and request["golden_path_run_id"] == job["controller_run_id"]
            and request["contract_sha256"] == claim["contract_sha256"]
            and digest(request["source_context"]) == job["source_context_sha256"]
            and claim.get("quality_gates_weakened") is False and re.fullmatch(r"[0-9a-f]{40}", implementation),
            "VOICE_CANDIDATE_APPROVAL_CHANGED")
    plans = claim["block_plan_by_platform"]
    require(set(plans) == set(PLATFORMS) and job["input_sha256"] in {p["input_file_sha256"] for p in plans.values()},
            "VOICE_CANDIDATE_ORIGINAL_INPUT_UNBOUND")
    slots = {}
    for platform in PLATFORMS:
        package = original["calibrated_compiled_plan"]["variants"][platform]["text_package"]
        source = plans[platform]
        timing = package["editorial_duration_contract"]
        require(digest(package) == source["package_content_sha256"]
                and review.sha(source["input_text"].encode()) == source["input_file_sha256"]
                and timing["minimum_duration_seconds"] == case["minimum_seconds"]
                and timing["maximum_duration_seconds"] == case["maximum_seconds"], "VOICE_CANDIDATE_PACKAGE_CHANGED")
        slots[platform] = {"input_sha256": source["input_file_sha256"],
                           "package_sha256": source["package_content_sha256"]}
    fields = {k: job[k] for k in review.IDENTITY if k != "decision_key"}
    fields.update(route=route, parent_decision_key=job["decision_key"], implementation=implementation,
                  contract_sha256=claim["contract_sha256"], platforms=slots, quality_gates_weakened=False,
                  minimum_seconds=case["minimum_seconds"], maximum_seconds=case["maximum_seconds"])
    return {**fields, "decision_key": digest([route, job["request_id"], job["source_context_sha256"], fields["contract_sha256"]])}


def bound_rejection(parent, result):
    return (result.get("status") == "CANDIDATE_REJECTED" and result.get("quality_approved") is False
            and result.get("variants") == {} and type(result.get("run_id")) is int
            and all(result.get(key) == parent[key] for key in ("decision_key", "request_id", "source_context_sha256")))


def select_plan(job, case, request, *, verify_worker=True):
    initial = plan_for(job, case, request)
    if not initial:
        return None
    failed = review.document(review.STUDIO, path(initial, "result")) or {}
    if (failed.get("status") != "CANDIDATE_REJECTED" or failed.get("error_type") != "TimeoutExpired"
            or failed.get("quality_approved") is not False or failed.get("variants") != {}
            or any(failed.get(k) != initial[k] for k in ("decision_key", "request_id", "source_context_sha256"))
            or type(failed.get("run_id")) is not int):
        return initial
    run_id = failed["run_id"]
    claim = review.document(review.STUDIO, path(initial, "claim")) or {}
    require(all(claim.get(k) == failed[k] for k in ("decision_key", "request_id", "source_context_sha256", "run_id"))
            and claim.get("status") == "RUNNING" and claim.get("quality_approved") is False,
            "VOICE_CANDIDATE_TIMEOUT_CLAIM_UNCONFIRMED")
    if verify_worker:
        remote = review.api(review.STUDIO, f"actions/runs/{run_id}/attempts/1")
        require(remote.get("id") == run_id and remote.get("run_attempt") == 1
                and remote.get("path") == ".github/workflows/" + WORKFLOW, "VOICE_CANDIDATE_TIMEOUT_PARENT_UNCONFIRMED")
        if remote.get("status") != "completed":
            return initial
    alternate = plan_for(job, case, request, route=TIMEOUT_ROUTE)
    alternate.update(timed_out_run_id=run_id, timed_out_result_sha256=digest(failed))
    long_take = review.document(review.STUDIO, path(alternate, "result")) or {}
    if (long_take.get("reason") != "VOICE_CANDIDATE_DURATION_OUTSIDE_TARGET"
            or long_take.get("status") != "CANDIDATE_REJECTED" or long_take.get("quality_approved") is not False
            or long_take.get("variants") != {} or type(long_take.get("run_id")) is not int
            or any(long_take.get(k) != alternate[k] for k in ("decision_key", "request_id", "source_context_sha256"))):
        return alternate
    pause = plan_for(job, case, request, route=PAUSE_ROUTE)
    pause.update(retained_run_id=long_take["run_id"], retained_result_sha256=digest(long_take))
    split_result = review.document(review.STUDIO, path(pause, "result")) or {}
    if (split_result.get("reason") != "VOICE_CANDIDATE_BLIND_TRANSCRIPT_CONFLICT"
            or split_result.get("status") != "CANDIDATE_REJECTED" or split_result.get("quality_approved") is not False
            or split_result.get("variants") != {} or type(split_result.get("run_id")) is not int
            or any(split_result.get(k) != pause[k] for k in ("decision_key", "request_id", "source_context_sha256"))):
        return pause
    whole = plan_for(job, case, request, route=WHOLE_AUDIO_ROUTE)
    whole.update(retained_run_id=split_result["run_id"], retained_result_sha256=digest(split_result))
    open_words = review.document(review.STUDIO, path(whole, "result")) or {}
    if (open_words.get("reason") != "VOICE_CANDIDATE_BLIND_TRANSCRIPT_CONFLICT"
            or open_words.get("status") != "CANDIDATE_REJECTED" or open_words.get("quality_approved") is not False
            or open_words.get("variants") != {} or type(open_words.get("run_id")) is not int
            or any(open_words.get(k) != whole[k] for k in ("decision_key", "request_id", "source_context_sha256"))):
        return whole
    retake = plan_for(job, case, request, route=SENTENCE_ROUTE)
    retake.update(retained_run_id=open_words["run_id"], retained_result_sha256=digest(open_words))
    parent = retake
    result = review.document(review.STUDIO, path(retake, "result")) or {}
    if bound_rejection(parent, result) and result.get("reason") in DURATION_FAILURES:
        parent = plan_for(job, case, request, route=DURATION_ROUTE)
        parent.update(retained_run_id=result["run_id"], retained_result_sha256=digest(result))
        result = review.document(review.STUDIO, path(parent, "result")) or {}
    if not bound_rejection(parent, result) or result.get("reason") != "VOICE_CANDIDATE_REPAIRED_TRANSCRIPT_CONFLICT":
        return parent
    verified = plan_for(job, case, request, route=VERIFIED_REPAIR_ROUTE)
    verified.update(retained_run_id=result["run_id"], retained_result_sha256=digest(result))
    conflict = review.document(review.STUDIO, path(verified, "result")) or {}
    proof = conflict.get("wording_repair") or {}
    if (not bound_rejection(verified, conflict)
            or conflict.get("reason") != "VOICE_CANDIDATE_WORDING_NEEDS_CORROBORATION"
            or proof.get("input_sha256") != verified["platforms"]["youtube_shorts"]["input_sha256"]
            or not re.fullmatch(r"[0-9a-f]{64}", str(proof.get("audio_sha256") or ""))):
        return verified
    independent = plan_for(job, case, request, route=INDEPENDENT_ROUTE)
    independent.update(retained_run_id=conflict["run_id"], retained_result_sha256=digest(conflict),
                       retained_audio_sha256=proof["audio_sha256"])
    result = review.document(review.STUDIO, path(independent, "result")) or {}
    proof = result.get("wording_repair") or {}
    first = proof.get("prior_year_check") or {}
    second = proof.get("rechecked_year") or {}
    year = first.get("expected_year")
    if (parent["route"] != DURATION_ROUTE or not bound_rejection(independent, result)
            or result.get("reason") != "VOICE_CANDIDATE_INDEPENDENT_WORDING_UNRESOLVED"
            or proof.get("input_sha256") != independent["platforms"]["youtube_shorts"]["input_sha256"]
            or proof.get("audio_sha256") != independent["retained_audio_sha256"]
            or not re.fullmatch(r"\d{4}", str(year)) or second != {"expected_year": year, "recognized_year": year}
            or not re.fullmatch(r"\d{4}", str(first.get("recognized_year"))) or first["recognized_year"] == year):
        return independent
    restored = plan_for(job, case, request, route=RESTORE_YEAR_ROUTE)
    restored.update(retained_run_id=result["run_id"], retained_result_sha256=digest(result),
                    retained_audio_sha256=proof["audio_sha256"], restore_year=year,
                    retake_run_id=parent["retained_run_id"], retake_result_sha256=parent["retained_result_sha256"])
    restore_result = review.document(review.STUDIO, path(restored, "result")) or {}
    restore_proof = restore_result.get("wording_repair") or {}
    reconstruction = restore_proof.get("protected_year_restoration") or {}
    from tayvoriq_independent_asr import REPOSITORY, REVISION
    if (not bound_rejection(restored, restore_result)
            or restore_result.get("reason") != "VOICE_CANDIDATE_INDEPENDENT_WORDING_UNRESOLVED"
            or restore_proof.get("remaining_issues") != [] or restore_proof.get("independent_asr") != REPOSITORY
            or restore_proof.get("independent_asr_revision") != REVISION
            or restore_proof.get("input_sha256") != restored["platforms"]["youtube_shorts"]["input_sha256"]
            or reconstruction.get("previous_audio_sha256") != restored["retained_audio_sha256"]
            or reconstruction.get("audio_sha256") != restore_proof.get("audio_sha256")
            or not re.fullmatch(r"[a-f0-9]{64}", str(reconstruction.get("audio_sha256")))):
        return restored
    third = plan_for(job, case, request, route=THIRD_RECOGNIZER_ROUTE)
    return {**third, "retained_run_id": restore_result["run_id"], "retained_result_sha256": digest(restore_result),
            "retained_audio_sha256": reconstruction["audio_sha256"]}


def request_for(job):
    return review.document(review.CONTROL, "requests/" + job["request_id"] + ".json") or {}


def dispatch(plan, now, read=None, create=None):
    if read is None:
        read, create = client(os.environ.get("VOICE_ENGINEERING_WAKE_TOKEN", ""))
    queue = path(plan, "queue")
    if not read(queue):
        try:
            create(queue, plan)
        except OSError:
            if not read(queue):
                raise
    saved = read(queue)
    require(saved and saved["document"] == plan, "VOICE_CANDIDATE_QUEUE_UNCONFIRMED")
    claim = read(path(plan, "claim"))
    result = read(path(plan, "result"))
    if result or claim:
        evidence = (result or claim)["document"]
        require(claim and all(evidence.get(k) == plan[k] for k in ("decision_key", "request_id", "source_context_sha256"))
                and evidence["run_id"] == claim["document"]["run_id"]
                and evidence["quality_approved"] is False, "VOICE_CANDIDATE_RECEIPT_CHANGED")
        if result:
            require(evidence["status"] in {"CANDIDATE_READY", "CANDIDATE_REJECTED"}, "VOICE_CANDIDATE_RESULT_INVALID")
            return evidence
        if now >= datetime.fromisoformat(evidence["deadline_at"]):
            return {**evidence, "status": "WORKER_RECEIPT_OVERDUE"}
        return evidence
    require(saved["committed_at"], "VOICE_CANDIDATE_QUEUE_TIMESTAMP_UNCONFIRMED")
    queued = datetime.fromisoformat(saved["committed_at"])
    return dict(status="QUEUED" if now < queued + timedelta(minutes=5) else "WORKER_ACCEPTANCE_OVERDUE",
                queue_at=queued.isoformat(), deadline_at=(queued + timedelta(minutes=5)).isoformat())


def write_once(target, payload):
    import base64
    try:
        review.api(review.STUDIO, "contents/" + target, method="PUT", body={"branch": "main",
            "message": "Record bound local voice candidate state", "content": base64.b64encode(review.json_bytes(payload)).decode()})
    except review.RepositoryFailure as error:
        if error.status in (409, 422) and review.document(review.STUDIO, target):
            return False
        raise
    require(review.document(review.STUDIO, target) == payload, "VOICE_CANDIDATE_WRITE_UNCONFIRMED")
    return True


def worker_plan():
    state = review.document(review.CONTROL, ".github/state/tayvoriq-lifecycle-decision.json") or {}
    job = review.bound_job(state)
    if not job or not review.active(job):
        return None
    case = review.document(review.STUDIO, review.ROOT + "/" + job["decision_key"] + "/case.json")
    if not case:
        return None
    request = request_for(job)
    plan = select_plan(job, case, request)
    if not plan or review.document(review.STUDIO, path(plan, "queue")) != plan:
        return None
    return job, request, plan


def generator_proven(report, expected):
    chunks = report.get("chunks") or []
    require(report.get("passed") is True and report.get("model_version") == "v3"
            and report.get("model_version_fallback") is False and report.get("reference_audio_used") is True
            and len(chunks) == 2 and " ".join(chunks) == " ".join(expected.split()), "VOICE_CANDIDATE_GENERATOR_UNVERIFIED")


def candidate_audio(raw, report, expected, bounds):
    generator_proven(report, expected)
    with wave.open(io.BytesIO(raw)) as audio:
        duration = audio.getnframes() / audio.getframerate()
    require(bounds[0] <= duration <= bounds[1], "VOICE_CANDIDATE_DURATION_OUTSIDE_TARGET")
    return duration


def trim_quiet_pauses(raw, maximum, *, after_sentence_repair=False):
    """Keep all samples outside bounded quiet cuts and preserve the edge of each pause."""
    with wave.open(io.BytesIO(raw)) as audio:
        rate = audio.getframerate()
        require(audio.getnchannels() == 1 and audio.getsampwidth() == 2 and rate == 24000, "VOICE_CANDIDATE_PCM_UNSUPPORTED")
        frames = audio.readframes(audio.getnframes())
    count = len(frames) // 2
    needed = max(0, count - int((maximum - .075) * rate))
    if not needed:
        return raw, []
    max_cut = 1.60 if after_sentence_repair else 1.35
    threshold = 128 if after_sentence_repair else 32
    require(needed <= int(max_cut * rate), "VOICE_CANDIDATE_QUIET_TRIM_LIMIT")
    samples = array("h", frames)
    if sys.byteorder != "little":
        samples.byteswap()
    cuts, start = [], None
    for index, sample in enumerate(samples):
        if abs(sample) <= threshold:
            if start is None:
                start = index
        elif start is not None:
            if index - start >= int(.25 * rate):
                pad = int(.083 * rate)
                cuts.append((start + pad, index - pad))
            start = None
    if start is not None and count - start >= int(.12 * rate):
        cuts.append((start + int(.065 * rate), count))
    buffer, applied, previous = io.BytesIO(), [], 0
    with wave.open(buffer, "wb") as audio:
        audio.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        for first, last in cuts:
            if not needed:
                break
            removed = min(needed, last - first)
            audio.writeframesraw(frames[2 * previous:2 * first])
            previous = first + removed
            applied.append([first, previous])
            needed -= removed
        require(not needed, "VOICE_CANDIDATE_NOT_ENOUGH_PROVEN_SILENCE")
        audio.writeframesraw(frames[2 * previous:])
    return buffer.getvalue(), applied


def download_candidate_archive(run):
    response = review.api(review.STUDIO, f"actions/runs/{run}/artifacts")
    artifacts = [a for a in response["artifacts"] if not a["expired"] and a["name"] == f"tayvoriq-voice-candidate-{run}"]
    require(len(artifacts) == 1, "VOICE_CANDIDATE_RETAINED_ARTIFACT_MISSING")
    artifact = artifacts[0]
    payload = review.api(review.STUDIO, f"actions/artifacts/{artifact['id']}/zip", binary=True)
    require(artifact.get("digest") == "sha256:" + review.sha(payload), "VOICE_CANDIDATE_RETAINED_ARTIFACT_CHANGED")
    return payload


def retained_audio(plan):
    run = plan["retained_run_id"]
    payload = download_candidate_archive(run)
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        names = ("youtube_shorts/candidate.wav", "youtube_shorts/generator.json", "youtube_shorts/input.txt")
        require(all(archive.namelist().count(name) == 1 and archive.getinfo(name).file_size <= 8_000_000 for name in names),
                "VOICE_CANDIDATE_RETAINED_ARTIFACT_INVALID")
        raw, report, source = (archive.read(name) for name in names)
        if plan["route"] == WHOLE_AUDIO_ROUTE:
            original = "youtube_shorts/retained.wav"
            require(archive.namelist().count(original) == 1 and archive.getinfo(original).file_size <= 8_000_000,
                    "VOICE_CANDIDATE_RETAINED_ORIGINAL_INVALID")
            recomputed, _ = trim_quiet_pauses(archive.read(original), plan["maximum_seconds"])
            require(recomputed == raw, "VOICE_CANDIDATE_EDITED_WAVEFORM_CHANGED")
        if plan["route"] in {SENTENCE_ROUTE, VERIFIED_REPAIR_ROUTE}:
            proof = "youtube_shorts/blind-transcript.json"
            require(archive.namelist().count(proof) == 1 and archive.getinfo(proof).file_size <= 100_000,
                    "VOICE_CANDIDATE_REPAIR_SOURCE_PROOF_INVALID")
            evidence = json.loads(archive.read(proof))
            require(evidence.get("whole_recording") is True and evidence.get("audio_sha256") == review.sha(raw)
                    and evidence.get("input_sha256") == review.sha(source), "VOICE_CANDIDATE_REPAIR_SOURCE_HASH_CHANGED")
        if plan["route"] == VERIFIED_REPAIR_ROUTE:
            result = "pending-result.json"
            require(archive.namelist().count(result) == 1 and archive.getinfo(result).file_size <= 80_000
                    and digest(json.loads(archive.read(result))) == plan["retained_result_sha256"],
                    "VOICE_CANDIDATE_REPAIR_RESULT_CHANGED")
        if plan["route"] in {INDEPENDENT_ROUTE, RESTORE_YEAR_ROUTE, THIRD_RECOGNIZER_ROUTE}:
            def read_json(member):
                require(archive.namelist().count(member) == 1 and archive.getinfo(member).file_size <= 100_000,
                        "VOICE_CANDIDATE_REPAIR_SOURCE_PROOF_INVALID")
                return json.loads(archive.read(member))

            record = read_json("pending-result.json")
            evidence = read_json("youtube_shorts/wording-repair-decision.json")
            require(digest(record) == plan["retained_result_sha256"]
                    and record["run_id"] == run and record["status"] == "CANDIDATE_REJECTED"
                    and review.sha(raw) == plan["retained_audio_sha256"] == evidence["audio_sha256"]
                    and review.sha(source) == evidence["input_sha256"]
                    and all(evidence.get(k) == v for k, v in record["wording_repair"].items()),
                    "VOICE_CANDIDATE_REPAIR_RESULT_CHANGED")
        if plan["route"] == DURATION_ROUTE:
            verify_retained_sentence_repair(archive, plan["retained_result_sha256"], raw)
    require(review.sha(source) == plan["platforms"]["youtube_shorts"]["input_sha256"], "VOICE_CANDIDATE_RETAINED_INPUT_CHANGED")
    if plan["route"] == VERIFIED_REPAIR_ROUTE:
        return raw, json.loads(report), evidence["transcript"]
    if plan["route"] == INDEPENDENT_ROUTE:
        return raw, json.loads(report), evidence["rechecked_transcript"]
    if plan["route"] == RESTORE_YEAR_ROUTE:
        return raw, json.loads(report), evidence["additional_full_transcript"]
    return raw, json.loads(report)


def verify_retained_sentence_repair(archive, result_digest, raw):
    from tayvoriq_voice_sentence_repair import splice

    def read_member(path, limit):
        require(archive.namelist().count(path) == 1 and archive.getinfo(path).file_size <= limit,
                "VOICE_CANDIDATE_DURATION_ARCHIVE_INVALID")
        return archive.read(path)

    previous_result = json.loads(read_member("pending-result.json", 80_000))
    require(result_digest == digest(previous_result), "VOICE_CANDIDATE_DURATION_RESULT_CHANGED")
    prefix = "youtube_shorts/"
    original = read_member(prefix + "original-before-sentences.wav", 8_000_000)
    edit_record = json.loads(read_member(prefix + "sentence-plan.json", 100_000))
    edits = edit_record["edits"]
    require(edit_record["audio_sha256"] == review.sha(original) and 0 < len(edits) <= 3,
            "VOICE_CANDIDATE_DURATION_EDIT_CHANGED")
    clips = [read_member(prefix + f"replacement-{i}.wav", 8_000_000) for i in range(1, len(edits) + 1)]
    require(splice(original, edits, clips) == raw, "VOICE_CANDIDATE_DURATION_WAVEFORM_CHANGED")
    return original, edit_record, clips


def restore_previous_year(raw, package, plan):
    from tayvoriq_voice_repair_decision import year_check
    from tayvoriq_voice_sentence_repair import splice

    with zipfile.ZipFile(io.BytesIO(download_candidate_archive(plan["retake_run_id"]))) as archive:
        member = "youtube_shorts/candidate.wav"
        require(archive.namelist().count(member) == 1 and archive.getinfo(member).file_size <= 8_000_000,
                "VOICE_CANDIDATE_DURATION_ARCHIVE_INVALID")
        retaken = archive.read(member)
        original, record, clips = verify_retained_sentence_repair(archive, plan["retake_result_sha256"], retaken)
    fit, _ = trim_quiet_pauses(retaken, plan["maximum_seconds"], after_sentence_repair=True)
    require(fit == raw, "VOICE_CANDIDATE_RETAINED_RESTORE_CHAIN_CHANGED")
    year = plan["restore_year"]
    correct = {"expected_year": year, "recognized_year": year}
    require(year_check(package, record["observed_transcript"]) == correct,
            "VOICE_CANDIDATE_PREVIOUS_YEAR_UNCONFIRMED")
    edits = record["edits"]
    rollback = [i for i, edit in enumerate(edits) if year_check(package, edit["text"]) == correct]
    require(len(rollback) == 1, "VOICE_CANDIDATE_PREVIOUS_YEAR_SCOPE_UNCONFIRMED")
    keep = [i for i in range(len(edits)) if i != rollback[0]]
    combined = splice(original, [edits[i] for i in keep], [clips[i] for i in keep])
    try:
        candidate, cuts = trim_quiet_pauses(combined, plan["maximum_seconds"], after_sentence_repair=True)
        tempo = 1.0
    except ValueError as error:
        if str(error) not in DURATION_FAILURES:
            raise
        candidate, tempo = fit_restored_duration(combined, plan["maximum_seconds"])
        cuts = []
    return candidate, {"year": year, "reverted_edit": rollback[0], "previous_audio_sha256": review.sha(raw),
                       "audio_sha256": review.sha(candidate), "quiet_pcm_cuts": cuts, "tempo_factor": tempo,
                       "retake_run_id": plan["retake_run_id"]}


def fit_restored_duration(raw, maximum):
    with wave.open(io.BytesIO(raw)) as source:
        factor = source.getnframes() / source.getframerate() / (maximum - .15)
    require(1 < factor <= 1.05, "VOICE_CANDIDATE_DURATION_OUTSIDE_TARGET")
    with tempfile.TemporaryDirectory(prefix="voice-restore-") as folder:
        output = Path(folder) / "voice.wav"
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "wav", "-i", "pipe:0", "-af",
                        f"atempo={factor:.7f}", "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", str(output)],
                       input=raw, capture_output=True, check=True, timeout=20)
        return output.read_bytes(), factor


def synthesize(command, env, timeout):
    with subprocess.Popen(command, env=env, start_new_session=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        try:
            _, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.communicate()
            raise
        if process.returncode:
            failure = re.findall(rb"\b(?:NATIVE_PROFILE|VOICE_CANDIDATE)_[A-Z_]+\b", stderr)
            raise RuntimeError(failure[-1].decode() if failure else "VOICE_CANDIDATE_SYNTHESIS_FAILED")


def whole_recording(raw):
    with wave.open(io.BytesIO(raw)) as recording:
        yield 0, recording.getnframes(), recording.getframerate(), raw


def audit_recording(raw, source, *, whole, timings=False, recheck=False, seconds=ASR_SECONDS, independent_model=None):
    return segments.run_segments(raw, source, "", {"segments": []},
        deadline=datetime.now(timezone.utc) + timedelta(seconds=seconds), clock=lambda: datetime.now(timezone.utc),
        checkpoint=lambda _: None, partition=whole_recording if whole else segments.pcm_parts,
        word_times=timings, recheck=recheck, independent_model=independent_model)


def repair_sentences(raw, source, folder, driver, implementation, profile, env, timeout, *, scoped=None):
    from tayvoriq_voice_sentence_repair import replacement_ranges, splice

    if scoped is None:
        timing = audit_recording(raw, source, whole=True, timings=True)
        edits = replacement_ranges(raw, source, timing["words"])
    else:
        timing, edits = scoped
    (folder / "sentence-plan.json").write_bytes(review.json_bytes({"audio_sha256": review.sha(raw), "edits": edits,
        "observed_transcript": timing["transcript"]}))
    expires = time.monotonic() + timeout
    replacements = []
    for i, edit in enumerate(edits, 1):
        clip, record, words = (folder / f"replacement-{i}.{ext}" for ext in ("wav", "json", "txt"))
        text = edit["text"]
        words.write_text(text + "\n", encoding="utf-8")
        remaining = expires - time.monotonic()
        require(remaining > 0, "VOICE_CANDIDATE_REPAIR_BUDGET_SPENT")
        synthesize(["/var/cache/tayvoriq/venv/bin/python", str(driver), str(implementation), str(words), str(clip),
                    str(record), str(profile)], {**env, "TAYVORIQ_CHATTERBOX_MAX_CHUNKS": "1"}, remaining)
        proof = json.loads(record.read_text())
        require(proof.get("passed") is True and proof.get("reference_audio_used") is True
                and proof.get("model_version") == "v3" and proof.get("model_version_fallback") is False
                and proof.get("chunks") == [text], "VOICE_CANDIDATE_REPAIR_GENERATOR_UNVERIFIED")
        replacements.append(clip.read_bytes())
    if scoped is not None:
        observed = audit_clips(replacements)
        require(all(wording_matches(edit["text"], text) for edit, text in zip(edits, observed, strict=True)),
                "VOICE_CANDIDATE_RETAKE_WORDING_UNCONFIRMED")
    return splice(raw, edits, replacements), edits


def wording_matches(expected, observed):
    from tayvoriq_voice_sentence_repair import spoken_surface
    return bool(observed.strip()) and spoken_surface(expected) == spoken_surface(observed)


def corroborates_deviation(expected, first, second):
    """Confirm that both aligned readings independently miss the same part of the approved text."""
    from tayvoriq_voice_sentence_repair import spoken_surface

    key = spoken_surface(expected)
    def missing_from(observed):
        match = SequenceMatcher(None, key, spoken_surface(observed), autojunk=False)
        if match.ratio() < .90:
            return set()
        return {position for tag, start, end, _, _ in match.get_opcodes() if tag in {"replace", "delete"}
                for position in range(start, end)}

    return bool(missing_from(first) & missing_from(second))


def sentence_clip(raw, edit):
    from tayvoriq_voice_sentence_repair import pcm
    rate, frames = pcm(raw)
    output = io.BytesIO()
    with wave.open(output, "wb") as clip:
        clip.setparams((1, 2, rate, 0, "NONE", ""))
        clip.writeframes(frames[2 * edit["start_frame"]:2 * edit["end_frame"]])
    return output.getvalue()


def audit_clips(clips):
    def partition(_):
        for clip in clips:
            yield from whole_recording(clip)

    row = {"segments": []}
    clock = lambda: datetime.now(timezone.utc)
    segments.run_segments(b"", "", "", row, deadline=clock() + timedelta(seconds=WORDING_ASR_SECONDS),
                          clock=clock, checkpoint=lambda _: None, partition=partition, recheck=True)
    return [" ".join(item["text"].strip() for item in segment["items"]) for segment in row["segments"]]


def select_wording_repair(raw, source, package, observed, folder, decision_receipt, *, independent_model=None):
    from tayvoriq_native_completeness_repair_v1 import evaluate_completeness_transcript
    from tayvoriq_voice_sentence_repair import replacement_ranges
    from tayvoriq_voice_repair_decision import RETAKE, choose_action, year_check

    timing = audit_recording(raw, source, whole=True, timings=True, recheck=True,
                             seconds=ASR_SECONDS if independent_model else WORDING_ASR_SECONDS,
                             independent_model=independent_model)
    strict = evaluate_completeness_transcript(package, timing["transcript"])
    year = year_check(package, observed)
    usable_edits, cropped = [], []
    if not strict["passed"]:
        try:
            edits = replacement_ranges(raw, source, timing["words"])
        except ValueError:
            edits = []  # Uncertain frame boundaries prohibit splicing.
        if edits:
            cropped = audit_clips([sentence_clip(raw, edit) for edit in edits])
            for edit, text in zip(edits, cropped, strict=True):
                first, last = edit["start_frame"] / 24000, edit["end_frame"] / 24000
                full_window = " ".join(word for word, start, end in timing["words"] if first <= (start + end) / 2 < last)
                if ((wording_matches(text, full_window) and not wording_matches(edit["text"], text))
                        or (independent_model and corroborates_deviation(edit["text"], full_window, text))):
                    usable_edits.append(edit)
    evidence = {"audio_sha256": review.sha(raw), "input_sha256": review.sha(source.encode()),
                "prior_year_check": year, "rechecked_year": year_check(package, timing["transcript"]),
                "remaining_issues": strict["issues"], "confirmed_sentences": len(usable_edits)}
    if independent_model:
        from tayvoriq_independent_asr import REPOSITORY, REVISION
        evidence.update(independent_asr=REPOSITORY, independent_asr_revision=REVISION)
    decision = choose_action(evidence, can_retake=bool(usable_edits))
    decision_receipt.update(decision, **evidence)
    primary, primary_ok = None, False
    if decision["action"] != RETAKE:
        primary = audit_recording(raw, source, whole=True, seconds=WORDING_ASR_SECONDS)
        primary_ok = evaluate_completeness_transcript(package, primary["transcript"])["passed"]
        if (not primary_ok or not strict["passed"]) and usable_edits:
            decision_receipt["applied_fallback"] = RETAKE
    (folder / "wording-repair-decision.json").write_bytes(review.json_bytes({**decision_receipt,
        "prior_transcript": observed, "rechecked_transcript": timing["transcript"], "scoped_transcripts": cropped,
        "additional_full_transcript": primary["transcript"] if primary else None}))
    if decision["action"] == RETAKE or decision_receipt.get("applied_fallback") == RETAKE:
        return (timing, usable_edits), None
    require(strict["passed"] is True and primary_ok is True,
            "VOICE_CANDIDATE_INDEPENDENT_WORDING_UNRESOLVED" if independent_model else
            "VOICE_CANDIDATE_WORDING_NEEDS_CORROBORATION")
    return None, primary


def run_variant(folder, implementation, source, profile, bounds, timeout, *, retained=None, allow_trim=False, whole=False,
                retake_package=None, fit_package=None, decision_receipt=None, independent_model=None, primary_model=None):
    folder.mkdir()
    text = folder / "input.txt"
    text.write_bytes(source.encode())
    audio, record = folder / "candidate.wav", folder / "generator.json"
    env = {k: os.environ[k] for k in ("PATH", "LANG", "RUNNER_TEMP", "LD_LIBRARY_PATH") if k in os.environ}
    env.update(HF_HOME="/var/cache/tayvoriq/huggingface", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
               TAYVORIQ_CHATTERBOX_MAX_CHUNKS="2", TAYVORIQ_CHATTERBOX_MAX_CHARS="430", PYTHONNOUSERSITE="1")
    driver = Path(__file__).with_name("tayvoriq_voice_candidate_driver.py").resolve()
    if retained is not None:
        audio.write_bytes(retained[0])
        record.write_bytes(review.json_bytes(retained[1]))
    else:
        synthesize(["/var/cache/tayvoriq/venv/bin/python", str(driver), str(implementation),
                    str(text), str(audio), str(record), str(profile)], env, timeout)
    raw = audio.read_bytes()
    report = json.loads(record.read_text())
    original_sha = review.sha(raw)
    cuts = []
    edits = []
    scoped, verified_transcript = None, None
    if decision_receipt is not None:
        generator_proven(report, source)
        (folder / "audit-source.wav").write_bytes(raw)
        scoped, verified_transcript = select_wording_repair(raw, source, fit_package, retained[2], folder, decision_receipt,
                                                            independent_model=independent_model)
    if retake_package is not None or scoped is not None:
        generator_proven(report, source)
        (folder / "original-before-sentences.wav").write_bytes(raw)
        raw, edits = repair_sentences(raw, source, folder, driver, implementation, profile, env, timeout, scoped=scoped)
        audio.write_bytes(raw)
    if allow_trim:
        generator_proven(report, source)
        with wave.open(io.BytesIO(raw)) as recording:
            original_duration = recording.getnframes() / recording.getframerate()
        if original_duration > bounds[1]:
            raw, cuts = trim_quiet_pauses(raw, bounds[1], after_sentence_repair=fit_package is not None)
            (folder / "retained.wav").write_bytes(audio.read_bytes())
            audio.write_bytes(raw)
    duration = candidate_audio(raw, report, source, bounds)
    result = verified_transcript or audit_recording(raw, source, whole=whole,
        seconds=WORDING_ASR_SECONDS if scoped is not None else ASR_SECONDS, independent_model=primary_model)
    independent_transcript = None
    (folder / "blind-transcript.json").write_bytes(review.json_bytes({"transcript": result["transcript"],
        "audio_sha256": review.sha(raw), "input_sha256": review.sha(source.encode()), "whole_recording": whole}))
    if retake_package is not None or fit_package is not None:
        from tayvoriq_native_completeness_repair_v1 import evaluate_completeness_transcript
        strict = evaluate_completeness_transcript(retake_package or fit_package, result["transcript"])
        (folder / "canonical-wording-gate.json").write_bytes(review.json_bytes(strict))
        require(strict["passed"] is True, "VOICE_CANDIDATE_REPAIRED_TRANSCRIPT_CONFLICT")
        if scoped is not None or (independent_model and verified_transcript is None):
            rechecked = audit_recording(raw, source, whole=True, recheck=True,
                seconds=ASR_SECONDS if independent_model else WORDING_ASR_SECONDS, independent_model=independent_model)
            checked = evaluate_completeness_transcript(fit_package, rechecked["transcript"])
            (folder / "rechecked-wording-gate.json").write_bytes(review.json_bytes(checked))
            require(checked["passed"] is True, "VOICE_CANDIDATE_INDEPENDENT_WORDING_UNRESOLVED" if independent_model else
                    "VOICE_CANDIDATE_WORDING_NEEDS_CORROBORATION")
            independent_transcript = rechecked["transcript"]
    else:
        require(segments.surface(source) == segments.surface(result["transcript"]), "VOICE_CANDIDATE_BLIND_TRANSCRIPT_CONFLICT")
    return dict(audio_sha256=review.sha(raw), original_audio_sha256=original_sha, quiet_pcm_cuts=cuts,
                duration_seconds=duration, input_sha256=review.sha(source.encode()),
                resequenced_sentences=len(edits), blind_transcript_sha256=review.sha(result["transcript"].encode()),
                **({"independent_transcript_sha256": review.sha(independent_transcript.encode())}
                   if independent_transcript is not None else {}))


def run(job, request, plan, implementation, folder):
    require(os.environ.get("GITHUB_REPOSITORY") == review.STUDIO and os.environ.get("GITHUB_RUN_ATTEMPT") == "1"
            and review.active(job), "VOICE_CANDIDATE_EXECUTOR_UNBOUND")
    verified = subprocess.check_output(["git", "-C", str(implementation), "rev-parse", "HEAD"], text=True).strip()
    require(verified == plan["implementation"], "VOICE_CANDIDATE_IMPLEMENTATION_CHANGED")
    now = datetime.now(timezone.utc)
    continuation = plan["route"] != ROUTE
    retake = plan["route"] == SENTENCE_ROUTE
    restore_year = plan["route"] == RESTORE_YEAR_ROUTE
    third_recognizer = plan["route"] == THIRD_RECOGNIZER_ROUTE
    independent_repair = plan["route"] == INDEPENDENT_ROUTE or restore_year or third_recognizer
    verified_repair = plan["route"] == VERIFIED_REPAIR_ROUTE or independent_repair
    fit = plan["route"] == DURATION_ROUTE or verified_repair
    whole = plan["route"] in {WHOLE_AUDIO_ROUTE, SENTENCE_ROUTE} or fit
    with_pauses = whole or plan["route"] == PAUSE_ROUTE
    seconds = 240 if plan["route"] == INDEPENDENT_ROUTE else (
        TIMEOUT_CONTINUATION_SECONDS if continuation else SYNTHESIS_SECONDS)
    minutes = TIMEOUT_CONTINUATION_MINUTES if continuation else RUN_MINUTES
    claim = {k: plan[k] for k in ("request_id", "source_context_sha256", "decision_key")}
    claim.update(status="RUNNING", run_id=int(os.environ["GITHUB_RUN_ID"]), started_at=now.isoformat(),
                 deadline_at=(now + timedelta(minutes=minutes)).isoformat(), quality_approved=False, synthesis_limit_seconds=seconds)
    if not write_once(path(plan, "claim"), claim):
        return
    evidence, decision_receipt = {}, {}
    try:
        delivery = request["calibrated_native_delivery"]
        profile = folder / "profile.json"
        profile.write_bytes(review.json_bytes(dict(model=native.verified_model_identity(delivery), profile=native.VOICE_PROFILE)))
        retained = retained_audio(plan) if with_pauses else None
        independent_model, primary_model = None, None
        if independent_repair:
            from tayvoriq_independent_asr import prepare, REPOSITORY, REVISION, TURBO_REPOSITORY, TURBO_REVISION
            independent_model = prepare(turbo=True) if third_recognizer else prepare()
            if third_recognizer:
                primary_model = prepare()
                decision_receipt["recognizers"] = {REPOSITORY: REVISION, TURBO_REPOSITORY: TURBO_REVISION}
        for platform in PLATFORMS:
            require(review.active(job), "VOICE_CANDIDATE_SUPERSEDED")
            text = request["native_speech_completeness_repair"]["block_plan_by_platform"][platform]["input_text"]
            package = delivery["calibrated_compiled_plan"]["variants"][platform]["text_package"]
            if restore_year and platform == "youtube_shorts":
                restored, proof = restore_previous_year(retained[0], package, plan)
                (folder / "protected-year-restoration.json").write_bytes(review.json_bytes(proof))
                decision_receipt["protected_year_restoration"] = proof
                retained = (restored, retained[1], retained[2])
            platform_seconds = seconds
            if verified_repair and platform == "youtube_shorts":
                platform_seconds = min(seconds, RESTORED_SENTENCE_SYNTHESIS_SECONDS if restore_year else 300)
            evidence[platform] = run_variant(folder / platform, implementation, text, profile,
                (plan["minimum_seconds"], plan["maximum_seconds"]), platform_seconds,
                retained=retained if platform == "youtube_shorts" else None, allow_trim=with_pauses, whole=whole,
                retake_package=package if retake and platform == "youtube_shorts" else None,
                fit_package=package if fit else None,
                decision_receipt=decision_receipt if verified_repair and not third_recognizer and platform == "youtube_shorts" else None,
                independent_model=independent_model, primary_model=primary_model)
        result = dict(status="CANDIDATE_READY", reason="REQUIRES_FINAL_PRODUCTION_GATES")
    except subprocess.TimeoutExpired as error:
        result = dict(status="CANDIDATE_REJECTED", reason="VOICE_CANDIDATE_SYNTHESIS_TIMEOUT", error_type=type(error).__name__)
    except (KeyError, ValueError, TypeError, OSError, RuntimeError, subprocess.SubprocessError, wave.Error, zipfile.BadZipFile) as error:
        code = str(error)
        result = dict(status="CANDIDATE_REJECTED", reason=code if re.fullmatch(r"(?:VOICE_CANDIDATE|REVIEW)_[A-Z_]+", code)
                      else "VOICE_CANDIDATE_RUNTIME_FAILED", error_type=type(error).__name__)
    (folder / "pending-result.json").write_bytes(review.json_bytes({**claim, **result,
        "completed_at": datetime.now(timezone.utc).isoformat(), "variants": evidence,
        **({"wording_repair": decision_receipt} if decision_receipt else {})}))


def finalize(plan, folder, artifact_id):
    pending = folder / "pending-result.json"
    run_id = int(os.environ["GITHUB_RUN_ID"])
    if pending.is_file():
        result = json.loads(pending.read_bytes())
    else:
        claim = review.document(review.STUDIO, path(plan, "claim")) or {}
        if (claim.get("run_id") != run_id or claim.get("status") != "RUNNING"
                or claim.get("quality_approved") is not False
                or any(claim.get(k) != plan[k] for k in ("decision_key", "request_id", "source_context_sha256"))):
            return
        result = {**claim, "status": "CANDIDATE_REJECTED", "reason": "VOICE_CANDIDATE_WORKER_ENDED_WITHOUT_RESULT",
                  "completed_at": datetime.now(timezone.utc).isoformat(), "variants": {}}
    require(result["decision_key"] == plan["decision_key"] and result["run_id"] == run_id,
            "VOICE_CANDIDATE_ARTIFACT_OWNER_CHANGED")
    if result["status"] == "CANDIDATE_READY":
        artifacts = review.api(review.STUDIO, f"actions/runs/{result['run_id']}/artifacts")["artifacts"]
        matches = [a for a in artifacts if str(a["id"]) == artifact_id and not a["expired"]
                   and a["name"] == "tayvoriq-voice-candidate-" + str(result["run_id"])
                   and re.fullmatch(r"sha256:[0-9a-f]{64}", a.get("digest") or "")]
        if not matches:
            result.update(status="CANDIDATE_REJECTED", reason="VOICE_CANDIDATE_ARTIFACT_UNCONFIRMED")
        else:
            result.update(artifact_id=matches[0]["id"], artifact_digest=matches[0]["digest"])
    write_once(path(plan, "result"), result)


if __name__ == "__main__":
    target = worker_plan()
    if target:
        if sys.argv[1] == "resolve" and not review.document(review.STUDIO, path(target[2], "claim")):
            with open(os.environ["GITHUB_OUTPUT"], "a") as output:
                output.write("implementation=" + target[2]["implementation"] + "\n")
        elif sys.argv[1] == "run":
            run(*target, Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve())
        elif sys.argv[1] == "finalize":
            finalize(target[2], Path(sys.argv[2]).resolve(), sys.argv[3])
