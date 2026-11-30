"""Run the pinned native worker with a verified model and reference in the production venv."""
import json
from pathlib import Path
import subprocess
import sys


def main(implementation, text, audio, report, profile):
    tools = Path(implementation) / "tools"
    sys.path.insert(0, str(tools))
    from tayvoriq_native_profile_runtime_v1 import reference_identity, runtime_identity
    from tayvoriq_tts_router_v28 import _materialize_golden_reference

    authority = json.loads(Path(profile).read_text())
    tuning = authority["profile"]
    before = runtime_identity(authority["model"])
    reference = _materialize_golden_reference()
    reference_before = reference_identity(reference, tuning)
    subprocess.run([sys.executable, str(tools / "tayvoriq_chatterbox_worker.py"), "--text-file", text,
                    "--output", audio, "--report", report, "--language", "de", "--model-version", "v3",
                    "--reference-audio", str(reference), "--pause-ms", "0", "--cfg-weight", str(tuning["cfg_weight"]),
                    "--exaggeration", str(tuning["exaggeration"])], check=True)
    if runtime_identity(authority["model"]) != before or reference_identity(reference, tuning) != reference_before:
        raise SystemExit("VOICE_CANDIDATE_RUNTIME_IDENTITY_CHANGED")


if __name__ == "__main__":
    main(*sys.argv[1:])
