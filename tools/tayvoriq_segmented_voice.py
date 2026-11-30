"""Offline speech evidence from uninterrupted PCM coverage. Recognition never receives a script."""
from __future__ import annotations

from array import array
from datetime import datetime, timedelta
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import wave

from tayvoriq_native_voice_diagnostic_job import require
from tayvoriq_spoken_claim_contract_v1 import spoken_text

ROUTE = "offline-pcm-segments-v1"
MAX_STARTS = 2  # one initial execution and one takeover after a confirmed lost worker
MAX_SECONDS = 240
TERMINAL = {"EVIDENCE_MATCH", "EVIDENCE_CONFLICT", "BLOCKED"}


def ledger_path(request_id):
    key = hashlib.sha256(request_id.encode()).hexdigest()
    return "run-status/recovery-budgets/" + key + ".json"


def process_budget(history):
    """Size a process window from the observed full-recording ASR time, capped at the job budget."""
    try:
        measured = (datetime.fromisoformat(history["completed_at"]) -
                    datetime.fromisoformat(history["started_at"])).total_seconds()
    except (KeyError, TypeError, ValueError):
        measured = 60
    return min(180, max(60, math.ceil(max(0, measured) * 2 + 30)))


def remaining(row):
    return MAX_SECONDS - sum(item["reserved_seconds"] for item in row.get("attempts", []))


def checkpoint_timeout(row):
    return (row.get("status") == "BLOCKED" and row.get("reason") == "REVIEW_OFFLINE_PROCESS_TIMEOUT"
            and bool(row.get("segments")))


def reserve(job, previous, *, run, attempt, now, historical, previous_finished):
    binding = {k: job[k] for k in ("request_id", "source_context_sha256", "decision_key",
                                    "raw_audio_sha256", "input_sha256")}
    row = previous or dict(schema="tayvoriq-offline-speech-ledger-v1", route=ROUTE, **binding,
                           attempts=[], segments=[], provider_calls=0, added_cost=0, quality_approved=False)
    require(row.get("schema") == "tayvoriq-offline-speech-ledger-v1" and row.get("route") == ROUTE
            and all(row.get(k) == v for k, v in binding.items()), "REVIEW_REQUEST_BUDGET_BOUND_TO_OTHER_AUDIO")
    repaired_decoder = (row.get("status") == "BLOCKED" and row.get("reason") == "REVIEW_OFFLINE_RECOGNIZER_FAILED"
                        and not row.get("segments") and row.get("attempts")
                        and all("decoder" not in item for item in row["attempts"]))
    timed_out_checkpoint = checkpoint_timeout(row)
    if row.get("status") in TERMINAL and not (repaired_decoder or timed_out_checkpoint):
        return row, False
    if row["attempts"]:
        last = row["attempts"][-1]
        if (last["run_id"], last["run_attempt"]) == (run, attempt) or not previous_finished(last):
            return row, False
    seconds = min(process_budget(historical), remaining(row))
    if seconds <= 0 or len(row["attempts"]) >= MAX_STARTS:
        return {**row, "status": "BLOCKED", "reason": "REQUEST_OFFLINE_BUDGET_SPENT",
                "completed_at": now.isoformat()}, False
    claim = dict(run_id=run, run_attempt=attempt, started_at=now.isoformat(), reserved_seconds=seconds,
                 deadline_at=(now + timedelta(seconds=seconds)).isoformat())
    claim["decoder"] = "ffmpeg-f32le-16khz-v1"
    if repaired_decoder or timed_out_checkpoint:
        claim["previous_error"] = row["reason"]
    next_row = {**row, "status": "RUNNING", "attempts": [*row["attempts"], claim],
                "worker_heartbeat_at": now.isoformat()}
    next_row.pop("completed_at", None)
    next_row.pop("reason", None)
    return next_row, True


def pcm_parts(raw):
    """Cut at the quietest nearby boundary. Every source frame belongs to exactly one part."""
    with wave.open(io.BytesIO(raw)) as src:
        rate, frames, channels = src.getframerate(), src.getnframes(), src.getnchannels()
        require(8000 <= rate <= 96000 and channels in (1, 2) and src.getsampwidth() == 2 and
                src.getcomptype() == "NONE" and 0 < frames <= rate * 300, "REVIEW_PCM_FORMAT_INVALID")
        pcm = src.readframes(frames)
    require(len(pcm) == frames * channels * 2, "REVIEW_PCM_TRUNCATED")
    samples = array("h")
    samples.frombytes(pcm)
    if sys.byteorder != "little":
        samples.byteswap()
    require(max(map(abs, samples), default=0) > 32, "REVIEW_AUDIO_NO_SIGNAL")
    start = 0
    while start < frames:
        end = frames
        if frames - start > 11 * rate:
            width = max(1, rate // 50)
            end = min(range(start + rate * 6, start + rate * 10, width),
                      key=lambda i: sum(abs(n) for n in samples[i*channels:(i+width)*channels:8]))
        buf = io.BytesIO()
        with wave.open(buf, "wb") as dest:
            dest.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
            dest.writeframes(pcm[start*channels*2:end*channels*2])
        yield start, end, rate, buf.getvalue()
        start = end


def surface(text):
    # Keep word order, negation, numbers, units and polarity. Unknown symbols fail closed.
    text = re.sub(r"(?<=\d)\s*%", " Prozent ", text).replace("€", " Euro ")
    text = re.sub(r"\bm[²2]\b", "Quadratmeter", text)
    try:
        text = spoken_text(text)
    except RuntimeError:
        pass
    return re.sub(r"[\s.,!?;:\"„“”]+", "", text.casefold())


def recognize_recording(audio_files, model_dir, output, timestamps="false", recheck="false"):
    """Child process entry point. Its inputs consist only of PCM files and a pinned offline model."""
    from importlib.metadata import version
    from faster_whisper import WhisperModel
    import numpy as np
    require(version("faster-whisper") == "1.2.1", "REVIEW_OFFLINE_ENGINE_VERSION")
    model = WhisperModel(str(model_dir), device="cpu", compute_type="int8", cpu_threads=4, local_files_only=True)
    for path in sorted(Path(audio_files).glob("*.wav")):
        # Feed verified samples directly. Opening a path through PyAV can fail before inference
        # when its installed version and faster-whisper disagree on metadata_errors.
        decoded = subprocess.run(["ffmpeg","-nostdin","-v","error","-i",str(path),"-ac","1","-ar","16000",
                                  "-f","f32le","pipe:1"], capture_output=True, check=True, timeout=12)
        samples = np.frombuffer(decoded.stdout, dtype="<f4")
        require(samples.size > 0 and bool(np.isfinite(samples).all()), "REVIEW_PCM_DECODE_FAILED")
        timed = timestamps == "true"
        segments, _ = model.transcribe(samples, language="de", beam_size=8 if recheck == "true" else 5,
                                       condition_on_previous_text=False, vad_filter=False, word_timestamps=timed)
        items = []
        for s in segments:
            row = {"start": s.start, "end": s.end, "text": s.text, "no_speech": s.no_speech_prob,
                   "avg_logprob": s.avg_logprob}
            if timed:
                row["words"] = [[w.word, w.start, w.end] for w in s.words or []]
            items.append(row)
        with Path(output).open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"index": int(path.stem), "items": items}, allow_nan=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())


def run_segments(raw, script, independent, row, *, deadline, clock, checkpoint, cache=Path("/var/cache/tayvoriq"),
                 partition=pcm_parts, word_times=False, recheck=False, independent_model=None):
    from tayvoriq_calibrated_native_delivery_v1 import LOCAL_CTA_MODEL_REVISION, LOCAL_CTA_MODEL_HASHES
    python = cache / "native-asr-1.2.1/bin/python"
    model = independent_model or (cache / "huggingface/hub/models--Systran--faster-whisper-small/snapshots" / LOCAL_CTA_MODEL_REVISION)
    require(python.is_file() and model.is_dir(), "REVIEW_OFFLINE_ENGINE_UNAVAILABLE")
    if independent_model is None:
        for name, expected in LOCAL_CTA_MODEL_HASHES.items():
            with (model / name).open("rb") as stream:
                actual = hashlib.file_digest(stream, "sha256").hexdigest()
            require(actual == expected, "REVIEW_OFFLINE_MODEL_CHANGED")
    parts = list(partition(raw))
    with tempfile.TemporaryDirectory(prefix="voice-audit-") as tmp:
        folder = Path(tmp)
        metadata = []
        for i, (start, end, rate, packet) in enumerate(parts):
            entry = dict(index=i, start_frame=start, end_frame=end, sample_rate=rate,
                         audio_sha256=hashlib.sha256(packet).hexdigest())
            metadata.append(entry)
            if i < len(row["segments"]):
                require(all(row["segments"][i].get(k) == v for k, v in entry.items()), "REVIEW_CHECKPOINT_CHANGED")
            else:
                (folder / ("%04d.wav" % i)).write_bytes(packet)
        output = folder / "transcript.jsonl"
        if len(row["segments"]) < len(parts):
            # Keep ambient production credentials outside the recognizer process.
            env = {k: os.environ[k] for k in ("PATH","LANG","LD_LIBRARY_PATH") if k in os.environ}
            env.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
            proc = subprocess.Popen([str(python), str(Path(__file__).resolve()), str(folder), str(model), str(output),
                                     "true" if word_times else "false", "true" if recheck else "false"],
                                    env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                while True:
                    seconds = (deadline - clock()).total_seconds()
                    if seconds <= 0:
                        raise TimeoutError("REVIEW_OFFLINE_PROCESS_TIMEOUT")
                    try:
                        code = proc.wait(timeout=min(4, seconds))
                    except subprocess.TimeoutExpired:
                        code = None
                    if output.is_file():
                        for line in output.read_bytes().splitlines(keepends=True):
                            if not line.endswith(b"\n"):
                                break
                            result = json.loads(line)
                            i = result["index"]
                            if i < len(row["segments"]):
                                continue
                            require(i == len(row["segments"]) and i < len(metadata), "REVIEW_SEGMENT_ORDER_INVALID")
                            row["segments"].append({**metadata[i], "items": result["items"]})
                            row["last_progress_at"] = clock().isoformat()
                            checkpoint(row)
                    if code is not None:
                        require(code == 0, "REVIEW_OFFLINE_RECOGNIZER_FAILED")
                        break
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
    require(len(row["segments"]) == len(parts), "REVIEW_SEGMENT_EVIDENCE_MISSING")
    items = [item for segment in row["segments"] for item in segment["items"]]
    transcript = " ".join(item["text"].strip() for item in items).strip()
    exact = (bool(transcript) and bool(independent.strip()) and
             all(s["items"] for s in row["segments"]) and
             all(item["no_speech"] < .6 and item["avg_logprob"] >= -1 for item in items) and
             surface(script) == surface(transcript) == surface(independent))
    return dict(status="EVIDENCE_MATCH" if exact else "EVIDENCE_CONFLICT",
                reason="ORDERED_RECORDING_MATCH" if exact else "INDEPENDENT_WORDING_UNRESOLVED",
                transcript=transcript, complete_frames=parts[-1][1], quality_approved=False,
                **({"words": [word for item in items for word in item["words"]]} if word_times else {}))


if __name__ == "__main__":
    recognize_recording(*sys.argv[1:])
