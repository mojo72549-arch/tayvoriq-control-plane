"""Execute the actual promoter's final gate and emitted Green contract."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil

import pytest
import yaml

from test_tayvoriq_native_duration_admission import ROOT, policy


def promotion_code():
    document = yaml.safe_load((ROOT / ".github/workflows/tayvoriq-production-green-promoter.yml").read_text())
    step = next(row for row in document["jobs"]["verify-and-promote"]["steps"]
                if row.get("name") == "Promote exact fully verified SHA in control plane")
    match = re.search(r"python - <<'PY'\n(.*?)\nPY\n", step["run"], re.S)
    assert match
    return compile(match[1], "actual-duration-green-promotion", "exec")


@pytest.mark.parametrize("fault", [None, "changed_caller", "unverified_duration"])
def test_actual_promotion_requires_tested_caller_and_duration_runtime(tmp_path, monkeypatch, fault):
    path = tmp_path / ".github/workflows/tayvoriq-deliver-video-now.yml"
    path.parent.mkdir(parents=True)
    shutil.copyfile(ROOT / ".github/workflows/tayvoriq-deliver-video-now.yml", path)
    shutil.copytree(ROOT / "tools", tmp_path / "tools", ignore=shutil.ignore_patterns("__pycache__"))
    caller = hashlib.sha256(path.read_bytes()).hexdigest()
    environment = {"CANDIDATE_SHA": "b" * 40, "GITHUB_RUN_ID": "980001", "TAYVORIQ_GREEN_POLICY_VERSION": policy.POLICY_VERSION,
        "NATIVE_SPEECH_COMPLETENESS_VERIFIED": "true", "NATIVE_SPEECH_COMPLETENESS_CALLER_SHA256": caller,
        "NATIVE_DURATION_REVISION_VERIFIED": "true", "NATIVE_DURATION_REVISION_CALLER_SHA256": caller,
        "EDITORIAL_CHECKPOINT_REPAIR_VERIFIED": "true", "EDITORIAL_CPU_BUDGET_VERIFIED": "true",
        "CALIBRATED_NATIVE_DELIVERY_VERIFIED": "true", "CALIBRATED_NATIVE_BOOTSTRAP_CONTINUATION_VERIFIED": "true"}
    if fault == "changed_caller": environment["NATIVE_DURATION_REVISION_CALLER_SHA256"] = "0" * 64
    if fault == "unverified_duration": environment["NATIVE_DURATION_REVISION_VERIFIED"] = "false"
    for key, value in environment.items(): monkeypatch.setenv(key, value)
    monkeypatch.chdir(tmp_path)
    target = tmp_path / ".github/state/tayvoriq-production-green.json"
    if fault:
        with pytest.raises(AssertionError): exec(promotion_code(), {"__name__": "__main__"})
        assert not target.exists()
    else:
        exec(promotion_code(), {"__name__": "__main__"})
        green = json.loads(target.read_bytes())
        assert policy._green(green) is not None
        assert green["native_duration_revision_contract_hashes"] == policy.revision_contract_hashes()
        assert green["native_duration_revision_caller_file_sha256"] == caller
        assert green["native_duration_revision_budget"] == policy.RUNTIME_BUDGET_CONTRACT
        assert green["native_duration_revision_voice_profile"] == policy.VOICE_PROFILE
        assert green["quality_gates_weakened"] is False
