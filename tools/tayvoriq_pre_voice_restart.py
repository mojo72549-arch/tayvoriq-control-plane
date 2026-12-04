"""Hydrate the checked pre-voice plans for one bound Contabo production retry."""

import hashlib
import io
import json
import os
from pathlib import Path
import re
from zipfile import ZipFile

from tayvoriq_native_voice_diagnostic_job import digest, require
from tayvoriq_tiktok_cta_repair import PLAIN_CTA, RESTART
from tayvoriq_tiktok_cta_worker import STUDIO, read_url


def checked_packets(plan, raw):
    require("sha256:" + hashlib.sha256(raw).hexdigest() == plan["artifact_digest"], "PRE_VOICE_RESTART_ARCHIVE_CHANGED")
    hashes = plan["pre_voice_checkpoints"]
    require(set(hashes) == {"youtube_shorts", "tiktok"}
            and all(re.fullmatch(r"[a-f0-9]{64}", value) for value in hashes.values()), "PRE_VOICE_RESTART_PLAN_SCOPE_INVALID")
    packets = {}
    with ZipFile(io.BytesIO(raw)) as archive:
        for platform, sha in hashes.items():
            name = f"self-heal/pre-voice-{platform}-{sha}.json"
            matches = [item for item in archive.infolist() if item.filename == name]
            require(len(matches) == 1 and matches[0].file_size < 500_000, "PRE_VOICE_RESTART_PACKET_MISSING")
            packet = json.loads(archive.read(matches[0]))
            unsealed = {key: value for key, value in packet.items() if key != "checkpoint_sha256"}
            require(packet["checkpoint_sha256"] == sha == digest(unsealed) and packet["platform"] == platform
                    and packet["source_request_id"] == plan["request_id"]
                    and packet["source_context_sha256"] == plan["source_context_sha256"]
                    and packet["implementation_sha"] == plan["implementation_sha"]
                    and packet["controller_run_id"] == str(plan["parent_run_id"])
                    and packet["worker_run_id"] == str(plan["worker_run_id"])
                    and packet["quality_gates_weakened"] is False and packet["editorial_quality"]["passed"] is True,
                    "PRE_VOICE_RESTART_PACKET_UNVERIFIED")
            packets[platform] = packet
    return packets


def materialize(request, token, output, env=os.environ):
    plan = request["quality_recovery"]
    handoff = request["contabo_handoff"]
    identity = {"source_request_id": env["SOURCE_REQUEST_ID_PIN"], "source_context_sha256": env["SOURCE_CONTEXT_SHA256"],
                "implementation_sha": env["TAYVORIQ_IMPLEMENTATION_SHA"], "controller_run_id": env["TAYVORIQ_PRODUCTION_RUN_ID"],
                "worker_run_id": env["GITHUB_RUN_ID"], "run_attempt": env["GITHUB_RUN_ATTEMPT"]}
    evidence = plan["plain_cta_evidence"]
    require(token and env["TAYVORIQ_EXECUTION_BACKEND"] == "contabo_private_runner" and identity["run_attempt"] == "1"
            and plan["repair_kind"] == RESTART and request["tiktok_cta_restart_used"] == plan["decision_key"]
            and request["request_id"] == plan["request_id"] == identity["source_request_id"]
            and request["source_context_sha256"] == plan["source_context_sha256"] == identity["source_context_sha256"]
            and request["platform"] == "youtube_tiktok" and plan["quality_gates_weakened"] is False
            and str(plan["controller_run_id"]) == str(handoff["controller_run_id"]) == identity["controller_run_id"]
            and str(handoff["worker_run_id"]) == identity["worker_run_id"]
            and plan["next_implementation_sha"] == identity["implementation_sha"] == request["codefix_recovery"]["replay_implementation_sha"]
            and evidence["text_sha256"] == hashlib.sha256(PLAIN_CTA.encode()).hexdigest()
            and type(plan["artifact_id"]) is int and plan["artifact_id"] > 0,
            "PRE_VOICE_RESTART_HANDOFF_UNVERIFIED")
    url = f"https://api.github.com/repos/{STUDIO}/actions/artifacts/{plan['artifact_id']}/zip"
    packets = checked_packets(plan, read_url(url, token=token, limit=5 * 1024 * 1024))
    raw = json.dumps({"schema": "tayvoriq-pre-voice-resume-v1", "identity": identity,
                      "topic": request["topic"], "target_duration_seconds": request["target_duration"],
                      "parent_implementation_sha": plan["implementation_sha"], "packets": packets,
                      "quality_gates_weakened": False}, ensure_ascii=False).encode()
    require(len(raw) < 1024 * 1024, "PRE_VOICE_RESTART_INPUT_TOO_LARGE")
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()
