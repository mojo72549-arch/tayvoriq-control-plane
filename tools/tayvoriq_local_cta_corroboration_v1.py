"""Re-measure an immutable calibration recording offline; never approve media."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import time


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--audio", required=True, type=Path)
    parser.add_argument("--model-directory", required=True, type=Path)
    parser.add_argument("--pre-asr-proof", required=True, type=Path)
    parser.add_argument("--primary-report", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    # Direct local paths and offline mode prevent provider calls or downloads.
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    import tayvoriq_calibrated_native_delivery_v1 as policy
    from faster_whisper import WhisperModel
    import numpy as np

    sha = lambda raw: hashlib.sha256(raw).hexdigest()
    proof = json.loads(args.pre_asr_proof.read_bytes())
    primary_raw = args.primary_report.read_bytes()
    primary = json.loads(primary_raw)
    raw_hash = sha(args.audio.read_bytes())
    assert raw_hash == proof["measurement"]["raw_audio_sha256"]
    model_hashes = {name: sha((args.model_directory / name).read_bytes())
                    for name in policy.LOCAL_CTA_MODEL_HASHES}
    assert model_hashes == policy.LOCAL_CTA_MODEL_HASHES
    version = importlib.metadata.version("faster-whisper")
    assert version == policy.LOCAL_CTA_ASR_VERSION
    assert not args.output.exists()
    started = time.monotonic()
    model = WhisperModel(str(args.model_directory), device="cpu", compute_type="int8",
                         cpu_threads=4, num_workers=1, local_files_only=True)
    pcm = subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-i", str(args.audio),
        "-f", "f32le", "-ar", "16000", "-ac", "1", "pipe:1"], timeout=30)
    segments, info = model.transcribe(np.frombuffer(pcm, dtype=np.float32),
                                     **policy.LOCAL_CTA_DECODER)
    rows = [asdict(segment) for segment in segments]
    assert sha(args.audio.read_bytes()) == raw_hash
    document = {
        "schema": "tayvoriq-local-cta-corroboration-v1",
        "request_id": proof["request_id"], "source_context_sha256": proof["source_context_sha256"],
        "calibration_run_id": proof["calibration"]["run_id"], "raw_audio_sha256": raw_hash,
        "audio_duration_seconds": info.duration,
        "primary_report_content_sha256": policy.digest(primary),
        "primary_report_file_sha256": sha(primary_raw),
        "asr_model": policy.LOCAL_CTA_MODEL, "model_revision": policy.LOCAL_CTA_MODEL_REVISION,
        "model_hashes": model_hashes, "faster_whisper_version": version,
        "runner_sha256": sha(Path(__file__).read_bytes()), "decoder": policy.LOCAL_CTA_DECODER,
        "runtime": {"device": "cpu", "compute_type": "int8", "cpu_threads": 4, "num_workers": 1},
        "expected_script_prompt_used": False, "provider_calls": 0, "offline": True,
        "audio_mutated": False, "planning_only": True, "quality_approved": False,
        "transcript": " ".join(row["text"].strip() for row in rows), "segments": rows,
        "elapsed_seconds": time.monotonic() - started,
    }
    # Output includes actual observations. The expected script was never sent to ASR.
    with args.output.open("x") as output:
        json.dump(document, output, ensure_ascii=False, indent=2, allow_nan=False)
        output.write("\n")
    print(json.dumps({"raw_audio_sha256": raw_hash, "last_segment": rows[-1]["text"],
        "elapsed_seconds": document["elapsed_seconds"], "provider_calls": 0,
        "quality_approved": False}, ensure_ascii=False))


if __name__ == "__main__":
    main()
