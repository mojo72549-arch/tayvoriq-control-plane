"""Re-record the checked closing sentence on the existing Contabo voice stack."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen
import wave
from zipfile import ZipFile

from tayvoriq_calibrated_native_delivery_v1 import LOCAL_CTA_MODEL_HASHES, LOCAL_CTA_MODEL_REVISION, VOICE_PROFILE
from tayvoriq_native_voice_diagnostic_job import client, digest, require
from tayvoriq_segmented_voice import surface
from tayvoriq_tiktok_cta_repair import CALIBRATED, PLAIN, PLAIN_CTA, QUEUE, RECEIPTS, REJECTED_CTA, RESULT, validate

STUDIO = "mojo72549-arch/shorts-agent-studio"
CONTROL = "https://raw.githubusercontent.com/mojo72549-arch/tayvoriq-control-plane/main/"
CACHE = Path("/var/cache/tayvoriq")
PYTHON_LIBRARY = CACHE / "github-tools/Python/3.11.18/x64/lib"
REFERENCE_URL = ("https://raw.githubusercontent.com/mojo72549-arch/mind-reset-daily/"
                 "08e2dada47d4e823ae139d1151a07fea1ff5d92c/tayvoriq/voice-samples/30580946038/voice-sample.mp4")
REFERENCE_SHA = "8e808b1748d68c2fbf879382453fc43b1e7427b90856a31f3ca21b002567452e"


class ArtifactRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urlparse(newurl)
        require(url.scheme == "https" and url.hostname
                and url.hostname.endswith((".blob.core.windows.net", ".actions.githubusercontent.com")),
                "CTA_REPAIR_ARTIFACT_HOST_INVALID")
        return Request(newurl, headers={"User-Agent": "tayvoriq-cta-repair"})


def read_url(url, *, token=None, limit=1024 * 1024):
    request = Request(url, headers={"User-Agent": "tayvoriq-cta-repair",
                                    **({"Authorization": "Bearer " + token} if token else {})})
    opener = build_opener(ArtifactRedirect()) if token else build_opener()
    with opener.open(request, timeout=30) as response:
        payload = response.read(limit + 1)
    require(len(payload) <= limit, "CTA_REPAIR_INPUT_TOO_LARGE")
    return payload


def queue_key():
    if os.environ.get("REPAIR_KEY"):
        key = os.environ["REPAIR_KEY"]
        require(re.fullmatch(r"[a-f0-9]{64}", key), "CTA_REPAIR_QUEUE_KEY_INVALID")
        return key
    files = json.loads(os.environ.get("EVENT_ADDED_FILES") or "[]") or []
    if not files:
        commit = os.environ.get("GITHUB_SHA", "")
        require(re.fullmatch(r"[a-f0-9]{40}", commit), "CTA_REPAIR_QUEUE_COMMIT_INVALID")
        endpoint = f"https://api.github.com/repos/{STUDIO}/commits/{commit}"
        evidence = json.loads(read_url(endpoint, token=os.environ["GH_TOKEN"]))
        require(evidence.get("sha") == commit, "CTA_REPAIR_QUEUE_COMMIT_INVALID")
        files = [entry["filename"] for entry in evidence["files"] if entry.get("status") == "added"]
    keys = [match[1] for file in files if (match := re.fullmatch(re.escape(QUEUE) + r"([a-f0-9]{64})\.json", file))]
    require(len(keys) == 1, "CTA_REPAIR_QUEUE_KEY_INVALID")
    return keys[0]


def active(job):
    pointer = json.loads(read_url(CONTROL + ".github/state/tayvoriq-active-production-request.json"))
    require(pointer.get("state") == "ACTIVE" and pointer.get("request_id") == job["request_id"]
            and pointer.get("golden_path_run_id") == job["controller_run_id"]
            and pointer.get("execution_run_id") == job["worker_run_id"]
            and pointer.get("source_context_sha256") == job["source_context_sha256"], "CTA_REPAIR_REQUEST_SUPERSEDED")


def extract_sentence(job, raw):
    require("sha256:" + hashlib.sha256(raw).hexdigest() == job["artifact_digest"], "CTA_REPAIR_ARTIFACT_CHANGED")
    with ZipFile(io.BytesIO(raw)) as archive:
        name = "self-heal/pre-voice-tiktok-" + job["input_checkpoint_sha256"] + ".json"
        require(len([entry for entry in archive.infolist() if entry.filename == name]) == 1
                and archive.getinfo(name).file_size <= 1024 * 1024, "CTA_REPAIR_CHECKPOINT_MISSING")
        checkpoint = json.loads(archive.read(name))
        require(checkpoint.pop("checkpoint_sha256") == job["input_checkpoint_sha256"]
                and digest(checkpoint) == job["input_checkpoint_sha256"], "CTA_REPAIR_CHECKPOINT_CHANGED")
        for field in ("implementation_sha", "source_context_sha256", "controller_run_id", "worker_run_id"):
            require(str(checkpoint[field]) == str(job[field]), "CTA_REPAIR_CHECKPOINT_UNBOUND")
        require(checkpoint["source_request_id"] == job["request_id"] and checkpoint["platform"] == "tiktok"
                and checkpoint["quality_gates_weakened"] is False and checkpoint["editorial_quality"]["passed"] is True,
                "CTA_REPAIR_CHECKPOINT_UNBOUND")
        approved_cta = checkpoint["text_package"]["cta"]
        sentence, adapted = re.subn(r"^Folge diesem Kanal\b", "Folge dem Kanal", approved_cta)
        require(adapted == 1 and checkpoint["speech_text"].strip().endswith(approved_cta)
                and 4 <= len(sentence.split()) <= 18, "CTA_REPAIR_SENTENCE_OUTSIDE_SCOPE")
        console = archive.read("self-heal/controller-console.log").decode()
        failures = [json.loads(line)["pre_render_voice_attempt"] for line in console.splitlines()
                    if line.startswith('{"pre_render_voice_attempt":')]
        require(any(row.get("stage") == "pre-render-transcript" and row.get("cta_morphology_passed") is False
                    and row.get("required_cta") == "folge dem kanal"
                    and str(row.get("expected_spoken_contract", "")).strip().endswith(sentence) for row in failures),
                "CTA_REPAIR_SENTENCE_NOT_IN_DIAGNOSIS")
    if job.get("runtime_profile") == PLAIN:
        require(sentence == REJECTED_CTA, "CTA_REPAIR_PLAIN_REWRITE_OUTSIDE_SCOPE")
        return PLAIN_CTA
    return sentence


def run_speech(sentence, output, *, profile):
    model = CACHE / "huggingface/hub/models--Systran--faster-whisper-small/snapshots" / LOCAL_CTA_MODEL_REVISION
    for name, expected in LOCAL_CTA_MODEL_HASHES.items():
        with (model / name).open("rb") as stream:
            require(hashlib.file_digest(stream, "sha256").hexdigest() == expected, "CTA_REPAIR_ASR_MODEL_CHANGED")
    reference = output / "reference.mp4"
    payload = read_url(REFERENCE_URL, limit=32 * 1024 * 1024)
    require(hashlib.sha256(payload).hexdigest() == REFERENCE_SHA, "CTA_REPAIR_REFERENCE_CHANGED")
    reference.write_bytes(payload)
    reference_wav = output / "reference.wav"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(reference), "-vn", "-ac", "1",
                    "-ar", "24000", "-c:a", "pcm_s16le", str(reference_wav)], check=True, timeout=30)
    phrase = output / "sentence.txt"
    require((PYTHON_LIBRARY / "libpython3.11.so.1.0").is_file(), "CTA_REPAIR_PYTHON_RUNTIME_UNAVAILABLE")
    safe_env = {key: os.environ[key] for key in ("PATH", "LANG") if key in os.environ}
    safe_env["LD_LIBRARY_PATH"] = str(PYTHON_LIBRARY)
    safe_env.update(HF_HOME=str(CACHE / "huggingface"), TORCH_HOME=str(CACHE / "torch"), HOME=os.environ["HOME"],
                    HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
    synthesis = str(CACHE / "venv/bin/python")
    recognition = str(CACHE / "native-asr-1.2.1/bin/python")
    for executable in (synthesis, recognition):
        require(subprocess.run([executable, "--version"], env=safe_env, timeout=10).returncode == 0,
                "CTA_REPAIR_PYTHON_RUNTIME_UNAVAILABLE")
    implementation = Path(os.environ["IMPLEMENTATION_PATH"])
    asr_entry = Path(__file__).with_name("tayvoriq_segmented_voice.py")
    recognized_audio = False
    calibrated = profile in {CALIBRATED, PLAIN}
    seed = {CALIBRATED: 422, PLAIN: 424}.get(profile, 420)
    for take in (1, 2):
        folder = output / f"take-{take}"
        folder.mkdir()
        wav, report = folder / "0.wav", folder / "worker.json"
        synthesis_text = sentence.replace("Kanal für", "Kanal, für", 1) if calibrated and take == 2 else sentence
        phrase.write_text(synthesis_text + "\n", encoding="utf-8")
        command = [synthesis, "-c",
                   "import runpy,sys,torch; seed=sys.argv.pop(1); script=sys.argv.pop(1); sys.argv[0]=script;"
                   "torch.manual_seed(int(seed)); runpy.run_path(script,run_name='__main__')",
                   str(seed + take), str(implementation / "tools/tayvoriq_chatterbox_worker.py"),
                   "--text-file", str(phrase), "--output", str(wav), "--report", str(report), "--language", "de",
                   "--model-version", "v3", "--exaggeration", "0.50", "--cfg-weight",
                   str(VOICE_PROFILE["cfg_weight"]) if calibrated else "0.47", "--pause-ms", "120",
                   "--reference-audio", str(reference_wav)]
        try:
            subprocess.run(command, env=safe_env, check=True, timeout=185 if calibrated else 130)
        except (subprocess.TimeoutExpired, subprocess.CalledProcessError):
            continue
        meta = json.loads(report.read_text())
        require(meta.get("passed") is True and meta.get("language_id") == "de"
                and meta.get("model_version") == "v3" and meta.get("reference_audio_used") is True
                and meta.get("chunks") == [synthesis_text], "CTA_REPAIR_GENERATION_UNVERIFIED")
        with wave.open(str(wav), "rb") as clip:
            require(1 <= clip.getnframes() / clip.getframerate() <= 14, "CTA_REPAIR_AUDIO_DURATION_INVALID")
        transcript = folder / "audit.jsonl"
        subprocess.run([recognition, str(asr_entry), str(folder), str(model),
                        str(transcript), "false", "true"], env=safe_env, check=True, timeout=65)
        recognized = " ".join(row["text"] for row in json.loads(transcript.read_text())["items"])
        if surface(recognized) == surface(sentence):
            return wav, recognized, take
        recognized_audio = True
        print(f"CTA repair take {take} transcript: {recognized}", flush=True)
    raise ValueError("CTA_REPAIR_WORDING_NOT_VERIFIED" if recognized_audio else "CTA_REPAIR_SYNTHESIS_UNAVAILABLE")


def load_job(key):
    read, create = client(os.environ["GH_TOKEN"])
    job = read(QUEUE + key + ".json")["document"]
    validate(job)
    require(job["decision_key"] == key, "CTA_REPAIR_QUEUE_CHANGED")
    return job, read, create


def receipt(job, status, **data):
    return {"schema": RESULT, "decision_key": job["decision_key"], "job": job, "status": status,
            "executor_run_id": int(os.environ["GITHUB_RUN_ID"]), **data}


def main(operation):
    output = Path(os.environ["RUNNER_TEMP"]) / ("tayvoriq-cta-" + os.environ["GITHUB_RUN_ID"])
    if operation == "resolve":
        key = queue_key()
        job, _, _ = load_job(key)
        with Path(os.environ["GITHUB_OUTPUT"]).open("a") as sink:
            sink.write("key=" + key + "\nimplementation=" + job["implementation_sha"] + "\n")
        return
    job, read, create = load_job(os.environ["REPAIR_KEY"])
    key = job["decision_key"]
    claim = RECEIPTS + key + "-claim.json"
    if operation == "run":
        active(job)
        if read(claim) or read(RECEIPTS + key + ".json"):
            return
        create(claim, receipt(job, "RUNNING"))
        output.mkdir(exist_ok=True)
        artifact = f"https://api.github.com/repos/{STUDIO}/actions/artifacts/{job['artifact_id']}/zip"
        sentence = extract_sentence(job, read_url(artifact, token=os.environ["GH_TOKEN"], limit=5 * 1024 * 1024))
        try:
            wavefile, recognized, take = run_speech(sentence, output, profile=job.get("runtime_profile"))
        except ValueError as error:
            if str(error) in {"CTA_REPAIR_WORDING_NOT_VERIFIED", "CTA_REPAIR_SYNTHESIS_UNAVAILABLE",
                              "CTA_REPAIR_PYTHON_RUNTIME_UNAVAILABLE"}:
                (output / "error.txt").write_text(str(error))
            raise
        active(job)
        deliverable = output / "verified"
        deliverable.mkdir()
        target = deliverable / "tik-tok-closing-sentence.wav"
        target.write_bytes(wavefile.read_bytes())
        evidence = receipt(job, "SUCCEEDED", audio_sha256=hashlib.sha256(target.read_bytes()).hexdigest(),
                           text_sha256=hashlib.sha256(sentence.encode()).hexdigest(), take=take,
                           independently_verified=True)
        (deliverable / "proof.json").write_text(json.dumps({**evidence, "recognized": recognized}, ensure_ascii=False))
    elif operation == "finalize":
        current = read(claim)
        if not current or current["document"] != receipt(job, "RUNNING"):
            return
        path = RECEIPTS + key + ".json"
        if read(path):
            return
        evidence = output / "verified/proof.json"
        artifact_id = os.environ.get("RESULT_ARTIFACT_ID", "")
        if evidence.is_file() and artifact_id.isdecimal() and int(artifact_id) > 0:
            proof = json.loads(evidence.read_text())
            proof.pop("recognized")
            create(path, {**proof, "result_artifact_id": int(artifact_id)})
        else:
            error = output / "error.txt"
            create(path, receipt(job, "FAILED", error=error.read_text() if error.is_file() else "CTA_REPAIR_AUDIO_NOT_VERIFIED"))
    else:
        raise ValueError("CTA_REPAIR_OPERATION_INVALID")


if __name__ == "__main__":
    import sys
    main(sys.argv[1])
