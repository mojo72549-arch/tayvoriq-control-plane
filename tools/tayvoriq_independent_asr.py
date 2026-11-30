"""Prepare a pinned local speech model without sending any audio off the runner."""
import hashlib
import os
from pathlib import Path
import subprocess

from tayvoriq_native_voice_diagnostic_job import require

REPOSITORY = "Systran/faster-whisper-medium"
REVISION = "08e178d48790749d25932bbc082711ddcfdfbc4f"
WEIGHTS_SHA256 = "9b45e1009dcc4ab601eff815b61d80e60ce3fd8c74c1a14f4a282258286b51ae"
FILES = ("config.json", "model.bin", "tokenizer.json", "vocabulary.txt")


def prepare(cache=Path("/var/cache/tayvoriq")):
    python = cache / "native-asr-1.2.1/bin/python"
    hub = cache / "huggingface/hub"
    model = hub / "models--Systran--faster-whisper-medium/snapshots" / REVISION
    require(python.is_file(), "REVIEW_OFFLINE_ENGINE_UNAVAILABLE")
    if not all((model / name).is_file() for name in FILES):
        env = {key: os.environ[key] for key in ("PATH", "LANG", "LD_LIBRARY_PATH") if key in os.environ}
        env.update(HF_HUB_DISABLE_TELEMETRY="1", HF_HUB_DISABLE_XET="1", HF_HUB_DOWNLOAD_TIMEOUT="40")
        try:
            subprocess.run([str(python), "-c", (
                "import sys; from huggingface_hub import snapshot_download; "
                "snapshot_download(sys.argv[1], revision=sys.argv[2], cache_dir=sys.argv[3], "
                "allow_patterns=sys.argv[4:], token=False, max_workers=2)"),
                REPOSITORY, REVISION, str(hub), *FILES], env=env, timeout=300, check=True,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as error:
            raise RuntimeError("REVIEW_INDEPENDENT_MODEL_UNAVAILABLE") from error
    require(all((model / name).is_file() for name in FILES), "REVIEW_INDEPENDENT_MODEL_UNAVAILABLE")
    with (model / "model.bin").open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    require(actual == WEIGHTS_SHA256, "REVIEW_INDEPENDENT_MODEL_CHANGED")
    return model
