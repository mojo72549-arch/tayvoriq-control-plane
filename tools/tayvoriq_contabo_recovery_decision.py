"""Read the private terminal evidence and admit one exact Contabo quality repair."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import os
import re
import subprocess
import zipfile
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from urllib.request import HTTPRedirectHandler, Request, build_opener

from tayvoriq_contabo_handoff import STUDIO, identity, verify
from tayvoriq_editorial_recovery_plan import EDITORIAL_RECOVERY
from tayvoriq_editorial_cpu_continuation import KIND as EDITORIAL_CPU_RECOVERY
from tayvoriq_calibrated_native_delivery_v1 import KIND as CALIBRATED_NATIVE_DELIVERY
import tayvoriq_tiktok_cta_repair as cta_repair

ARTIFACT_LIMIT = 5 * 1024 * 1024
FILES = ("control-plane/production-manifest.json", "recovery-checkpoint-meta.json",
         "self-heal/report.json", "job/preapproval_ai_audit.json")
REPORTLESS_SCHEMA = "tayvoriq-checkpoint-audit-evidence-v1"
PLATFORMS = ("tiktok", "youtube_shorts")
STUDIO_WORKFLOW = ".github/workflows/tayvoriq-contabo-produce.yml"
VOICE_RECOVERY = "VOICE_CHECKPOINT_ISOLATION"
SCENE_RECOVERY = "SINGLE_SCENE_CHECKPOINT_REPAIR"
EV_VISUAL_RECOVERY = "EV_VISUAL_CHECKPOINT_RECOVERY"
PADDING_RECOVERY = "TERMINAL_PADDING_CHECKPOINT_REPAIR"
VOICE_PLAN = "ISOLATE_PLATFORM_VOICE_CHECKPOINTS"
PRE_VOICE_TIMEOUT_SCHEMA = "tayvoriq-contabo-pre-voice-timeout-v1"
PRE_VOICE_CTA_SCHEMA = "tayvoriq-contabo-pre-voice-cta-v1"
PRE_VOICE_RESTART = "PRE_VOICE_RESTART"
EDITORIAL_CONTRACT_FILES = ("tayvoriq_spoken_claim_contract_v1.py", "tayvoriq_editorial_duration_v1.py",
                            "tayvoriq_editorial_retention_v1.py", "tayvoriq_editorial_cpu_continuation.py")
CONTROLLER_WORKFLOWS = {".github/workflows/tayvoriq-contabo-controller.yml",
                        ".github/workflows/tayvoriq-deliver-video-now.yml",
                        ".github/workflows/tayvoriq-golden-path.yml"}


class DiagnosticEvidenceError(ValueError):
    """A safe, durable reason why diagnostic evidence cannot authorize work."""

    def __init__(self, code, *, files=()):
        super().__init__(code)
        self.code = code
        self.files = list(files)


def content_digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode()).hexdigest()


def editorial_contract_hashes():
    return {name: hashlib.sha256((Path(__file__).parent / name).read_bytes()).hexdigest()
            for name in EDITORIAL_CONTRACT_FILES}


def diagnostic_failure(decision, code, *, files=()):
    decision.update(diagnostic_error_code=code, diagnostic_error_files=list(files),
                    owner="TAYVORIQ-Produktionstechnik",
                    decision_required="RESTORE_VERIFIED_DIAGNOSTIC_EVIDENCE")
    return decision


def exhausted_diagnostics(decision, request, receipt, lookup, *, claim_field):
    """A consumed production budget never prevents reading its exact new failure."""
    from tayvoriq_contabo_terminal_failure import TerminalFailureError, verify_terminal_failure
    decision.update(diagnostic_state="UNAVAILABLE", next_check_at=None)
    try:
        if not lookup:
            raise TerminalFailureError("TERMINAL_DIAGNOSTIC_LOOKUP_UNAVAILABLE")
        worker = decision["worker_run_id"]
        decision.update(verify_terminal_failure(request, lookup(worker),
            controller=decision["controller_run_id"], worker=worker,
            attempt=receipt.get("worker_run_attempt", 1), claim_field=claim_field))
        for key in ("diagnostic_error_code", "diagnostic_error_files"):
            decision.pop(key, None)
    except TerminalFailureError as error:
        diagnostic_failure(decision, str(error))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError, zipfile.BadZipFile):
        diagnostic_failure(decision, "TERMINAL_DIAGNOSTIC_FETCH_OR_FORMAT_FAILED")
    return decision


def private_diagnostics(worker, token, *, controller=None, include_mix=False, finished_ev_producer=False):
    def api(path, limit=ARTIFACT_LIMIT):
        content = subprocess.check_output(["gh", "api", "repos/" + STUDIO + path],
                                          env={**os.environ, "GH_TOKEN": token}, timeout=20, stderr=subprocess.DEVNULL)
        if len(content) > limit:
            raise DiagnosticEvidenceError("DIAGNOSTIC_RESPONSE_TOO_LARGE")
        return content

    evidence_count = 5 if include_mix else 4
    if type(controller) is int and controller > 0:
        try:
            file = json.loads(api(f"/contents/run-status/contabo/stop-proof/{controller}.json?ref=main"))
            proof = json.loads(base64.b64decode(file["content"]))
            if (proof.get("schema") == "tayvoriq-contabo-stop-proof-v1" and proof.get("controller_run_id") == controller
                    and proof.get("worker_run_id") == worker and type(proof.get("artifact_id")) is int
                    and re.fullmatch(r"sha256:[a-f0-9]{64}", proof.get("artifact_digest", ""))
                    and isinstance(proof.get("evidence"), list) and evidence_count <= len(proof["evidence"]) <= 5):
                evidence = proof["evidence"][:evidence_count]
                checkpoint, report = evidence[1:3]
                hashes = checkpoint.get("files_sha256") or {}
                supplemental = ("preapproval_ai_audit.json", *(f"{p}/audio_report.json" for p in PLATFORMS))
                if (all(hashes.get(path) for path in supplemental)
                        and report.get("schema") != REPORTLESS_SCHEMA and not report.get("checkpoint_audit_evidence")):
                    # Compact stop proofs can predate the scoped evidence
                    # contract. Their normalized timeout is useful, but cannot
                    # stand in for the original checkpoint-bound voice reports.
                    names = (*FILES, "job/publication_quality_gate.json") if include_mix else FILES
                    original = unpack(api(f"/actions/artifacts/{proof['artifact_id']}/zip"),
                                      proof["artifact_digest"], files=names)
                    if any(content_digest(evidence[i]) != content_digest(original[i]) for i in (0, 1, 3)):
                        raise DiagnosticEvidenceError("DIAGNOSTIC_STOP_PROOF_CONTENT_MISMATCH")
                    certificate = (original[2] if original[2].get("schema") == REPORTLESS_SCHEMA
                                   else original[2].get("checkpoint_audit_evidence"))
                    if not certificate:
                        raise DiagnosticEvidenceError("DIAGNOSTIC_VOICE_PROOF_INCOMPLETE")
                    evidence[2] = {**report, "checkpoint_audit_evidence": certificate}
                    if include_mix:
                        evidence[4] = original[4]
                return proof["artifact_id"], proof.get("stopped_at"), evidence
        except DiagnosticEvidenceError:
            raise
        except (ValueError, KeyError, TypeError, subprocess.SubprocessError):
            pass
        try:
            file = json.loads(api(f"/contents/run-status/contabo/pre-voice-timeout/{controller}.json?ref=main"))
            proof = json.loads(base64.b64decode(file["content"]))
        except (ValueError, KeyError, TypeError, subprocess.SubprocessError):
            pass
        else:
            if not isinstance(proof, dict) or proof.get("schema") not in (PRE_VOICE_TIMEOUT_SCHEMA, PRE_VOICE_CTA_SCHEMA):
                raise DiagnosticEvidenceError("PRE_VOICE_TIMEOUT_PROOF_INVALID")
            return proof

    try:
        run = json.loads(api(f"/actions/runs/{worker}"))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise DiagnosticEvidenceError("DIAGNOSTIC_WORKER_API_READ_FAILED") from error
    if (run.get("id") != worker or run.get("head_branch") != "main"
            or str(run.get("path", "")).split("@")[0] != STUDIO_WORKFLOW):
        raise DiagnosticEvidenceError("DIAGNOSTIC_WORKER_IDENTITY_UNVERIFIED")
    stopped_at = run.get("updated_at")
    if run.get("status") != "completed" or run.get("conclusion") != "failure":
        if not finished_ev_producer or run.get("status") != "in_progress":
            raise DiagnosticEvidenceError("DIAGNOSTIC_WORKER_IDENTITY_UNVERIFIED")
        try:
            jobs = json.loads(api(f"/actions/runs/{worker}/jobs?filter=latest&per_page=100"))["jobs"]
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            raise DiagnosticEvidenceError("DIAGNOSTIC_PRODUCTION_JOBS_UNAVAILABLE") from error
        candidates = [job for job in jobs if job.get("name") == "produce / orchestrate" and job.get("run_id") == worker]
        if len(candidates) != 1 or candidates[0].get("status") != "completed" or candidates[0].get("conclusion") != "failure":
            raise DiagnosticEvidenceError("DIAGNOSTIC_PRODUCTION_JOB_UNVERIFIED")
        producer = candidates[0]
        steps = {step.get("name"): step.get("conclusion") for step in producer.get("steps") or []}
        if steps.get("Assert publishable production output") != "failure" or steps.get("Upload lean diagnostics") != "success":
            raise DiagnosticEvidenceError("DIAGNOSTIC_ARTIFACT_UNCONFIRMED")
        stopped_at = producer.get("completed_at")
    expected = f"tayvoriq-x-diagnostics-{worker}-attempt-{int(run['run_attempt'])}"
    try:
        artifacts = json.loads(api(f"/actions/runs/{worker}/artifacts?name={expected}"))["artifacts"]
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        raise DiagnosticEvidenceError("DIAGNOSTIC_ARTIFACT_LIST_UNAVAILABLE") from error
    matches = [a for a in artifacts if a.get("name") == expected and a.get("expired") is False
               and (a.get("workflow_run") or {}).get("id") == worker and 0 < a.get("size_in_bytes", 0) <= ARTIFACT_LIMIT]
    if len(matches) != 1:
        raise DiagnosticEvidenceError("DIAGNOSTIC_ARTIFACT_UNAVAILABLE_OR_AMBIGUOUS")
    artifact = matches[0]
    if finished_ev_producer:
        from tayvoriq_tiktok_cta_worker import read_url
        try:
            payload = read_url(f"https://api.github.com/repos/{STUDIO}/actions/artifacts/{int(artifact['id'])}/zip",
                               token=token, limit=ARTIFACT_LIMIT)
        except (OSError, ValueError) as error:
            raise DiagnosticEvidenceError("DIAGNOSTIC_SIGNED_ARCHIVE_UNAVAILABLE") from error
    else:
        payload = api(f"/actions/artifacts/{int(artifact['id'])}/zip")
    names = (*FILES, "job/publication_quality_gate.json") if include_mix else FILES
    return int(artifact["id"]), stopped_at, unpack(payload, artifact.get("digest"), files=names)


def private_pre_voice_checkpoint_ready(token, implementation):
    """Verify that the immutable Green implementation saves the accepted input at the voice boundary."""
    def contents(path):
        response = subprocess.check_output(
            ["gh", "api", f"repos/{STUDIO}/contents/{path}?ref={implementation}"],
            env={**os.environ, "GH_TOKEN": token}, timeout=15, stderr=subprocess.DEVNULL)
        return base64.b64decode(json.loads(response)["content"]).decode()

    try:
        checkpoint = contents("tools/tayvoriq_pre_voice_checkpoint.py")
        renderer = contents("tools/tayvoriq_dual_platform_render_v20.py")
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return False
    return ('"tayvoriq-pre-voice-checkpoint-v1"' in checkpoint
            and "save_pre_voice_checkpoint(package, tts_text, quality, target_duration, variant_dir)" in renderer)


def private_pre_voice_cta_ready(token, implementation):
    def contents(path):
        response = subprocess.check_output(
            ["gh", "api", f"repos/{STUDIO}/contents/tools/{path}.py?ref={implementation}"],
            env={**os.environ, "GH_TOKEN": token}, timeout=15, stderr=subprocess.DEVNULL)
        return base64.b64decode(json.loads(response)["content"]).decode()

    try:
        return ("load_pre_voice_resume(args)" in contents("tayvoriq_dual_platform_render_v2")
                and cta_repair.PLAIN_CTA in contents("tayvoriq_pre_voice_checkpoint")
                and cta_repair.PLAIN_CTA.rstrip(".").casefold() in contents("tayvoriq_dual_platform_render_v7"))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return False


def cta_restart(decision, pointer, request, green, checked_inputs):
    previous = request.get("quality_recovery") or {}
    if previous.get("repair_kind") == cta_repair.RESTART or request.get("tiktok_cta_restart_used"):
        return
    checkpoints = {row["platform"]: row["checkpoint_sha256"] for row in checked_inputs}
    if len(checked_inputs) != 2 or set(checkpoints) != set(PLATFORMS):
        return
    token = os.environ.get("STUDIO_READ_TOKEN") or os.environ.get("GH_TOKEN")
    revision = green.get("implementation_sha") or ""
    if (not token or pointer.get("recovery_generation", 0) != 0
            or green.get("schema") != "tayvoriq-production-green-v1" or green.get("implementation_repository") != STUDIO
            or green.get("full_preflight_passed") is not True or green.get("quality_gates_weakened") is not False
            or not re.fullmatch(r"[a-f0-9]{40}", revision) or revision == decision["implementation_sha"]):
        return
    try:
        read, _ = cta_repair.client(token)
        job = cta_repair.build_job(decision, cta_repair.PLAIN)
        result = cta_repair.observe(job, read)
    except (OSError, ValueError, KeyError, TypeError):
        return
    if result["status"] != "SUCCEEDED" or not private_pre_voice_cta_ready(token, revision):
        return
    evidence = {key: result[key] for key in ("executor_run_id", "result_artifact_id", "audio_sha256", "text_sha256")}
    decision.update(state="RETRY_ELIGIBLE", repair_kind=cta_repair.RESTART, planned_attempts=1,
                    next_implementation_sha=revision, pre_voice_checkpoints=checkpoints, plain_cta_evidence=evidence,
                    decision_key=content_digest([job["decision_key"], checkpoints, evidence, revision, cta_repair.RESTART]),
                    decision_required="CONTINUE_CHECKED_PLANS_WITH_VERIFIED_TIKTOK_CTA")


def private_ev_visual_ready(token, implementation):
    try:
        response = subprocess.check_output(
            ["gh", "api", f"repos/{STUDIO}/contents/tools/tayvoriq_visual_only_repair_v1.py?ref={implementation}"],
            env={**os.environ, "GH_TOKEN": token}, timeout=15, stderr=subprocess.DEVNULL)
        source = base64.b64decode(json.loads(response)["content"]).decode()
        return ("v1-electric-car-registration-moving-assets" in source
                and "_is_ev_registration_comparison, EV_REGISTRATION_SCENE_QUERIES, EV_REGISTRATION_PROFILE" in source)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return False


def private_ev_scoped_scenes_ready(token, implementation):
    try:
        response = subprocess.check_output(
            ["gh", "api", f"repos/{STUDIO}/contents/tools/tayvoriq_visual_only_repair_v1.py?ref={implementation}"],
            env={**os.environ, "GH_TOKEN": token}, timeout=15, stderr=subprocess.DEVNULL)
        source = base64.b64decode(json.loads(response)["content"]).decode()
        return "EV_SCOPED_TIKTOK_REPLACEMENTS" in source and "ev-tiktok-two-audited-scenes-v1" in source
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return False


def ev_visual_retry(decision, request, green, checkpoint, report, audit, scenes):
    previous = request.get("quality_recovery") or {}
    topic = str(request.get("topic") or "").casefold()
    if (previous.get("repair_kind") != cta_repair.RESTART or request.get("ev_visual_recovery_used")
            or not all(term in topic for term in ("e-autos", "neuzulassungen", "hybrid"))
            or len(scenes) < 3 or {platform for platform, _ in scenes} != set(PLATFORMS)
            or report.get("state") != "PUBLISHABLE_OUTPUT_RETRY_REQUIRED"
            or report.get("repair_target_stages") != ["VISUALS"]
            or "CHECKPOINT_STAGE_TIMEOUT:VISUAL_REPAIR_TOPIC_AWARE_V3_R1:900s" not in str(report.get("reason") or "")
            or checkpoint.get("controller_state") != "PUBLISHABLE_OUTPUT_RETRY_REQUIRED"
            or audit.get("passed") is not False):
        return False
    audio = audit.get("audio_reports")
    hashes = checkpoint.get("files_sha256") or {}
    certificate = report.get("checkpoint_audit_evidence") or {}
    voices = certificate.get("voice_evidence") or {}
    if (certificate.get("audit_content_sha256") != content_digest(audit)
            or certificate.get("audit_file_sha256") != hashes.get("preapproval_ai_audit.json")
            or not isinstance(audio, dict) or set(audio) != set(PLATFORMS) or set(voices) != set(PLATFORMS)
            or not all(re.fullmatch(r"[a-f0-9]{64}", str(hashes.get(name) or "")) for name in
                       ("preapproval_ai_audit.json", "short_youtube.mp4", "short_tiktok.mp4",
                        "tiktok/voice.mp3", "youtube_shorts/voice.mp3"))):
        return False
    for platform, evidence in voices.items():
        voice, transcript = evidence.get("report") or {}, audio[platform]
        if (evidence.get("file_sha256") != hashes.get(f"{platform}/audio_report.json")
                or not re.fullmatch(r"[a-f0-9]{64}", str(evidence.get("file_sha256") or ""))
                or evidence.get("content_sha256") != content_digest(voice)
                or transcript.get("platform") != platform or transcript.get("passed") is not True
                or transcript.get("blockers") != [] or not human_voice_reusable(voice, transcript)):
            return False
    decision.update(state="AWAITING_VERIFIED_EV_VISUAL_FIX", repair_kind=EV_VISUAL_RECOVERY,
                    voice_export_reaudit_required=True, previous_visual_timeout_seconds=900,
                    decision_required="VERIFY_ELECTRIC_CAR_FOOTAGE_AND_CHECKPOINT_RUNTIME")
    candidate = str(green.get("implementation_sha") or "")
    token = os.environ.get("STUDIO_READ_TOKEN") or os.environ.get("GH_TOKEN")
    if (token and green.get("schema") == "tayvoriq-production-green-v1" and green.get("implementation_repository") == STUDIO
            and green.get("full_preflight_passed") is True and green.get("quality_gates_weakened") is False
            and re.fullmatch(r"[a-f0-9]{40}", candidate) and candidate != decision["implementation_sha"]
            and private_ev_visual_ready(token, candidate)):
        checkpoint_sha = content_digest(checkpoint)
        key = [EV_VISUAL_RECOVERY, decision["request_id"], decision["controller_run_id"], decision["worker_run_id"],
               decision["artifact_id"], checkpoint_sha, candidate, 1200]
        decision.update(state="RETRY_ELIGIBLE", next_implementation_sha=candidate, planned_attempts=1,
                        visual_timeout_seconds=1200, checkpoint_content_sha256=checkpoint_sha,
                        decision_key=content_digest(key), decision_required="CONTINUE_BOUND_VISUAL_CHECKPOINT")
    return True


def pre_voice_decision(decision, pointer, request, receipt, green, proof, checkpoint_ready):
    worker = proof.get("worker") or {}
    timeout = proof.get("voice_timeout_seconds")
    implementation = proof.get("implementation_sha", "")
    artifact = proof.get("artifact_id")
    checked_inputs = proof.get("checked_pre_voice_inputs", [])
    timeout_verified = (proof.get("schema") == PRE_VOICE_TIMEOUT_SCHEMA
                        and proof.get("failure_code") == "VOICE_SYNTHESIS_TIMEOUT"
                        and type(timeout) is int and 60 <= timeout <= 900 and proof.get("voice_timeout_attempts") == 3)
    cta_verified = (proof.get("schema") == PRE_VOICE_CTA_SCHEMA
                    and proof.get("failure_code") == "VOICE_CTA_MORPHOLOGY"
                    and proof.get("platform") == "tiktok"
                    and proof.get("required_cta") == "Folge dem Kanal"
                    and proof.get("recognized_cta") == "Folge den Kanal")
    if (not (timeout_verified or cta_verified)
            or proof.get("proof_source") != "verified-diagnostic-artifact"
            or any(proof.get(key) != decision[key] for key in
                   ("request_id", "source_context_sha256", "controller_run_id", "worker_run_id"))
            or proof.get("checkpoint_available") is not False or proof.get("publish_started") is not False
            or proof.get("quality_gates_weakened") is not False
            or not isinstance(checked_inputs, list)
            or any(not isinstance(item, dict) or item.get("platform") not in PLATFORMS
                   or not re.fullmatch(r"[a-f0-9]{64}", str(item.get("checkpoint_sha256") or ""))
                   for item in checked_inputs)
            or type(artifact) is not int or artifact <= 0
            or not re.fullmatch(r"sha256:[a-f0-9]{64}", str(proof.get("artifact_digest") or ""))
            or not re.fullmatch(r"[a-f0-9]{40}", str(implementation))
            or worker.get("id") != decision["worker_run_id"]
            or worker.get("run_attempt") != proof.get("run_attempt")
            or worker.get("run_attempt") != receipt.get("worker_run_attempt", 1)
            or worker.get("status") != "completed" or worker.get("conclusion") != "failure"
            or worker.get("head_branch") != "main"
            or str(worker.get("path", "")).split("@")[0] != STUDIO_WORKFLOW
            or (request.get("codefix_recovery") or {}).get("replay_implementation_sha") != implementation):
        return diagnostic_failure(decision, "PRE_VOICE_PROOF_INVALID")

    platforms = sorted({item["platform"] for item in checked_inputs})
    if cta_verified:
        tiktok_inputs = {item["checkpoint_sha256"] for item in checked_inputs if item["platform"] == "tiktok"}
        if len(tiktok_inputs) != 1:
            return diagnostic_failure(decision, "PRE_VOICE_CTA_INPUT_NOT_VERIFIED")
        decision.update(state="QUALITY_REPAIR_REQUIRED", artifact_id=artifact,
                        artifact_digest=proof["artifact_digest"], input_checkpoint_sha256=next(iter(tiktok_inputs)),
                        stopped_at=worker.get("updated_at"), implementation_sha=implementation,
                        repair_kind="PRE_VOICE_CTA_REPAIR", failure_code=proof["failure_code"],
                        platform="tiktok", required_cta=proof["required_cta"], recognized_cta=proof["recognized_cta"],
                        checked_pre_voice_platforms=platforms, checkpoint_available=False,
                        decision_required="VERIFY_TARGETED_TIKTOK_CTA_CORRECTION")
        cta_restart(decision, pointer, request, green, checked_inputs)
        return decision
    decision.update(state="AWAITING_VERIFIED_PRE_VOICE_RESTART", artifact_id=artifact,
                    stopped_at=worker.get("updated_at"), implementation_sha=implementation, repair_kind=PRE_VOICE_RESTART,
                    failure_code="VOICE_SYNTHESIS_TIMEOUT", voice_timeout_seconds=timeout,
                    voice_timeout_attempts=proof["voice_timeout_attempts"], checkpoint_available=False,
                    checked_pre_voice_platforms=platforms)
    if request.get("quality_recovery"):
        decision.update(state="RECOVERY_EXHAUSTED", attempt_used=True)
        return decision
    if checked_inputs:
        decision["decision_required"] = "RESUME_USING_CHECKED_PRE_VOICE_INPUT"
        return decision
    # The existing private worker permits fresh rendering only in generation zero.
    # Reuse the approved request, and keep the failed full-checkpoint absence explicit.
    if checkpoint_ready is None:
        token = os.environ.get("STUDIO_READ_TOKEN") or os.environ.get("GH_TOKEN")
        if token:
            checkpoint_ready = partial(private_pre_voice_checkpoint_ready, token)
    candidate = str(green.get("implementation_sha") or "")
    if (pointer.get("recovery_generation", 0) == 0
            and green.get("schema") == "tayvoriq-production-green-v1"
            and green.get("implementation_repository") == STUDIO
            and green.get("full_preflight_passed") is True
            and green.get("quality_gates_weakened") is False
            and re.fullmatch(r"[a-f0-9]{40}", candidate) and candidate != implementation
            and checkpoint_ready and checkpoint_ready(candidate)):
        key = [decision["request_id"], decision["controller_run_id"], decision["worker_run_id"],
               artifact, proof["artifact_digest"], candidate, PRE_VOICE_RESTART]
        decision.update(state="RETRY_ELIGIBLE", planned_attempts=1, next_implementation_sha=candidate,
                        decision_key=content_digest(key), decision_required="REBUILD_FROM_APPROVED_INPUT")
    return decision


def unpack(payload, digest, *, files=FILES):
    if digest != "sha256:" + hashlib.sha256(payload).hexdigest():
        raise DiagnosticEvidenceError("DIAGNOSTIC_ARTIFACT_DIGEST_MISMATCH")
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        def read(name):
            matches = [entry for entry in archive.infolist() if entry.filename == name]
            if not matches:
                raise DiagnosticEvidenceError("DIAGNOSTIC_REQUIRED_FILE_MISSING", files=[name])
            if len(matches) != 1:
                raise DiagnosticEvidenceError("DIAGNOSTIC_DUPLICATE_FILE", files=[name])
            if matches[0].file_size > ARTIFACT_LIMIT:
                raise DiagnosticEvidenceError("DIAGNOSTIC_FILE_TOO_LARGE", files=[name])
            raw = archive.read(matches[0])
            try:
                value = json.loads(raw)
            except (ValueError, UnicodeDecodeError) as error:
                raise DiagnosticEvidenceError("DIAGNOSTIC_FILE_INVALID_JSON", files=[name]) from error
            if not isinstance(value, dict):
                raise DiagnosticEvidenceError("DIAGNOSTIC_FILE_INVALID_OBJECT", files=[name])
            return value, hashlib.sha256(raw).hexdigest()

        # A process killed after checkpoint hydration may never have written a
        # completion report. Its absence is not permission to invent timeout
        # metadata, nor does it invalidate independently hashed audit evidence.
        # A corrupt report, in contrast, must fail closed rather than take this
        # alternative path.
        missing_report = "self-heal/report.json" not in archive.namelist()
        values = {}
        hashes = {}
        for name in files:
            if name == "self-heal/report.json" and missing_report:
                continue
            if name == "job/publication_quality_gate.json" and name not in archive.namelist():
                audit_path = "job/preapproval_ai_audit.json"
                expected_audit = (values["recovery-checkpoint-meta.json"].get("files_sha256") or {}).get("preapproval_ai_audit.json")
                if values[audit_path].get("passed") is False and hashes[audit_path] == expected_audit:
                    # The publication step legitimately did not execute after a
                    # failed final audit. An empty result cannot authorize the
                    # later padding repair, and the bounded attempt can close.
                    values[name] = {}
                    continue
            values[name], hashes[name] = read(name)
        checkpoint = values["recovery-checkpoint-meta.json"]
        expected = checkpoint.get("files_sha256") or {}
        supplemental_paths = ("preapproval_ai_audit.json", *(f"{p}/audio_report.json" for p in PLATFORMS))
        supplemental_available = all(expected.get(path) and "job/" + path in archive.namelist()
                                     for path in supplemental_paths)
        if missing_report or supplemental_available:
            checkpoint = values["recovery-checkpoint-meta.json"]
            audit_path = "job/preapproval_ai_audit.json"
            if expected.get("preapproval_ai_audit.json") != hashes[audit_path]:
                raise DiagnosticEvidenceError("DIAGNOSTIC_CHECKPOINT_HASH_MISMATCH", files=[audit_path])
            voices = {}
            for platform in PLATFORMS:
                relative = f"{platform}/audio_report.json"
                value, raw_hash = read("job/" + relative)
                if expected.get(relative) != raw_hash:
                    raise DiagnosticEvidenceError("DIAGNOSTIC_CHECKPOINT_HASH_MISMATCH", files=["job/" + relative])
                voices[platform] = {"report": value, "file_sha256": raw_hash,
                                    "content_sha256": content_digest(value)}
            certificate = {
                "schema": REPORTLESS_SCHEMA, "completion_report_missing": True,
                "proof_source": "verified-diagnostic-artifact", "quality_gates_weakened": False,
                "audit_file_sha256": hashes[audit_path],
                "audit_content_sha256": content_digest(values[audit_path]), "voice_evidence": voices,
            }
            certificate["completion_report_missing"] = missing_report
            if missing_report:
                values["self-heal/report.json"] = certificate
            else:
                values["self-heal/report.json"]["checkpoint_audit_evidence"] = certificate
        return [values[name] for name in files]


def authenticated_voice_evidence(checkpoint, audit, certificate):
    """Verify the archived audit/voice documents against the saved checkpoint."""
    expected = checkpoint.get("files_sha256") or {}
    if (certificate.get("schema") != REPORTLESS_SCHEMA
            or certificate.get("proof_source") != "verified-diagnostic-artifact"
            or certificate.get("quality_gates_weakened") is not False
            or certificate.get("audit_file_sha256") != expected.get("preapproval_ai_audit.json")
            or not re.fullmatch(r"[a-f0-9]{64}", str(certificate.get("audit_file_sha256") or ""))
            or certificate.get("audit_content_sha256") != content_digest(audit)):
        raise DiagnosticEvidenceError("DIAGNOSTIC_AUDIT_PROOF_INVALID", files=["job/preapproval_ai_audit.json"])
    voices = certificate.get("voice_evidence") or {}
    if set(voices) != set(PLATFORMS):
        raise DiagnosticEvidenceError("DIAGNOSTIC_VOICE_PROOF_INCOMPLETE")
    passed = True
    for platform in PLATFORMS:
        evidence = voices[platform]
        relative = f"{platform}/audio_report.json"
        voice = evidence.get("report") or {}
        if (evidence.get("file_sha256") != expected.get(relative)
                or not re.fullmatch(r"[a-f0-9]{64}", str(evidence.get("file_sha256") or ""))
                or evidence.get("content_sha256") != content_digest(voice)):
            raise DiagnosticEvidenceError("DIAGNOSTIC_VOICE_PROOF_INVALID", files=["job/" + relative])
        transcript = (audit.get("audio_reports") or {}).get(platform) or {}
        passed = passed and (
            voice.get("quality_gates_weakened") is False
            and voice.get("premium_voice_contract_passed") is True
            and voice.get("natural_pacing_contract_passed") is True
            and all((voice.get(gate) or {}).get("passed") is True for gate in
                    ("deep_voice_gate", "golden_voice_floor", "pre_render_transcript_validation", "post_audio_quality_gate"))
            and transcript.get("passed") is True and transcript.get("platform") == platform
            and transcript.get("blockers") == []
            and human_voice_reusable(voice, transcript)
        )
        export_name = "short_tiktok.mp4" if platform == "tiktok" else "short_youtube.mp4"
        export_hash = expected.get(export_name)
        if (not re.fullmatch(r"[a-f0-9]{64}", str(export_hash or ""))
                or (audit.get("visual_review") or {}).get("scene_export_sha256", {}).get(platform) != export_hash):
            raise DiagnosticEvidenceError("DIAGNOSTIC_AUDIT_EXPORT_MISMATCH", files=[export_name])
    return passed


def human_voice_reusable(voice, transcript):
    """Preserve the pinned native V3 voice contract when reusing a checkpoint.

    The ordinary audit's pass flag has a lower transcript floor than the human
    voice contract. A final-MP4 audit may substitute for absent post-mux evidence
    only at the same 0.95 floor, never over an explicit failed/required proof.
    """
    def finite(value):
        if isinstance(value, bool):
            return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None

    def close(value, target):
        number = finite(value)
        return number is not None and abs(number - target) <= 0.001

    worker = voice.get("worker_report") or {}
    floor = voice.get("golden_voice_floor") or {}
    settings = voice.get("voice_settings") or {}
    provider = str(voice.get("voice_provider_used") or voice.get("provider") or "").strip().casefold()
    pitch = voice.get("narrator_pitch_factor")
    if pitch is None:
        pitch = floor.get("narrator_pitch_factor")
    articulation = (voice.get("narrator_articulation_preserved") is True
                    or settings.get("narrator_articulation_preserved") is True
                    or voice.get("native_german_compounds_preserved") is True)
    if not (
        provider == "chatterbox_multilingual_v3"
        and str(worker.get("provider") or "").strip().casefold() in {"chatterbox_multilingual", provider}
        and str(worker.get("model_version") or worker.get("requested_model_version") or "").strip().casefold() == "v3"
        and worker.get("passed") is True
        and str(worker.get("language_id") or "").strip().casefold() == "de"
        and worker.get("reference_audio_used") is True and worker.get("chunk_count") == 1
        and voice.get("human_narrator_quality_profile") is True
        and voice.get("continuous_narrator_take") is True
        and voice.get("artificial_compound_splitting") is False
        and voice.get("narrator_pitch_shift_applied") is False
        and voice.get("internal_hyphen_preserved") is True and articulation
        and floor.get("quality_gates_weakened") is False
        and close(pitch, 1.0) and close(worker.get("exaggeration"), 0.50) and close(worker.get("cfg_weight"), 0.47)
    ):
        return False
    final_similarity = finite(transcript.get("similarity"))
    if final_similarity is None or not 0.95 <= final_similarity <= 1.0:
        return False
    postmux = voice.get("postmux_transcript_validation")
    if not isinstance(postmux, dict):
        return postmux is None and voice.get("postmux_validation_required") is not True
    configured = voice.get("postmux_min_similarity")
    if configured is None and voice.get("postmux_validation_required") is not True:
        configured = 0.95
    minimum, observed = finite(configured), finite(postmux.get("similarity"))
    return (postmux.get("postmux_checked") is True and postmux.get("passed") is True
            and not postmux.get("blockers") and minimum is not None and 0.95 <= minimum <= 1.0
            and observed is not None and minimum <= observed <= 1.0)


def one_story_scene(scenes, audit):
    """One actual story scene may be rendered into both platform variants."""
    if not 1 <= len(scenes) <= 2 or len({n for _, n in scenes}) != 1 or len({p for p, _ in scenes}) != len(scenes):
        return False
    visual = audit.get("visual_review") or {}
    failed_checks = {(row.get("platform"), str(row.get("scene"))) for row in visual.get("scene_checks") or []
                     if isinstance(row, dict) and row.get("relevant") is False}
    blockers = audit.get("blockers") or []
    return (audit.get("passed") is False and visual.get("passed") is False and failed_checks == set(scenes)
            and bool(blockers) and all(isinstance(value, str) and value.startswith(
                ("visual_agent:", "score_below_threshold:visual:", "visual_agent_recommendation_block")) for value in blockers))


def verified_timeout(report, worker, budget):
    """Keep an observed wall-time stop, never infer one from a missing report."""
    timeout = report.get("timeout")
    if not isinstance(timeout, dict):
        return None
    worker_bound = (type(timeout.get("execution_run_id")) is int and timeout["execution_run_id"] == worker
                    and timeout.get("process_exit") in {124, 137})
    legacy_job_bound = ("execution_run_id" not in timeout and type(timeout.get("job_id")) is int
                        and timeout["job_id"] > 0)
    if (timeout.get("kind") == "LOCAL_REPAIR_WALL" and type(budget) is int
            and timeout.get("seconds") == budget and report.get("deadline_exceeded") is True
            and (worker_bound or legacy_job_bound) and isinstance(timeout.get("at"), str)):
        try:
            occurred = datetime.fromisoformat(timeout["at"].replace("Z", "+00:00"))
        except ValueError:
            return None
        if occurred.tzinfo is not None:
            return timeout
    return None


def private_technical_case(controller, token):
    try:
        response = subprocess.check_output(
            ["gh", "api", f"repos/{STUDIO}/contents/run-status/contabo/technical-cases/{controller}.json?ref=main"],
            env={**os.environ, "GH_TOKEN": token}, timeout=12, stderr=subprocess.DEVNULL)
        return json.loads(base64.b64decode(json.loads(response)["content"]))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return {}


def private_editorial_cpu_stop(controller, token):
    """Read separately authenticated native failure and preserved-parent lineage."""
    try:
        response = subprocess.check_output(
            ["gh", "api", f"repos/{STUDIO}/contents/run-status/contabo/editorial-cpu-proof/{controller}.json?ref=main"],
            env={**os.environ, "GH_TOKEN": token}, timeout=12, stderr=subprocess.DEVNULL)
        return json.loads(base64.b64decode(json.loads(response)["content"]))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return {}


def private_native_rate_measurement(controller, token):
    if not token:
        return {}
    try:
        response = subprocess.check_output(
            ["gh", "api", f"repos/{STUDIO}/contents/run-status/contabo/native-rate-proof/{controller}-canonical-v1.json?ref=main"],
            env={**os.environ, "GH_TOKEN": token}, timeout=12, stderr=subprocess.DEVNULL)
        return json.loads(base64.b64decode(json.loads(response)["content"]))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return {}


def private_scene_worker_ready(token, control_repo, *, padding=False, editorial=False, editorial_cpu=False,
                               calibrated_native=False, explained_batch=False):
    """Check the executable private workflow's immutable reusable-workflow pin."""
    def content(repo, path, ref):
        payload = subprocess.check_output(
            ["gh", "api", f"repos/{repo}/contents/{path}?ref={ref}"],
            env={**os.environ, "GH_TOKEN": token}, timeout=15, stderr=subprocess.DEVNULL,
        )
        return base64.b64decode(json.loads(payload)["content"]).decode()

    reusable = ".github/workflows/tayvoriq-deliver-video-now.yml"
    try:
        worker = content(STUDIO, STUDIO_WORKFLOW, "main")
        pins = re.findall(r"^\s*uses:\s*" + re.escape(f"{control_repo}/{reusable}") + r"@([a-f0-9]{40})\s*$",
                          worker, re.MULTILINE)
        if len(pins) != 1:
            return False
        called = content(control_repo, reusable, pins[0])
        markers = ("SINGLE_SCENE_CHECKPOINT_REQUIRED", "--single-scene-parent-run", "--single-scene")
        if editorial or editorial_cpu or calibrated_native:
            markers += ("EDITORIAL_CHECKPOINT_REQUIRED", "tayvoriq_editorial_checkpoint_repair_v1.py", "--plan")
            if calibrated_native:
                markers += ("CALIBRATED_NATIVE_EDITORIAL_DELIVERY", "--calibrated-native-delivery",
                            "calibrated_native_delivery")
            elif editorial_cpu:
                markers += ("EDITORIAL_CPU_TECHNICAL_CONTINUATION", "--technical-continuation",
                            "editorial_cpu_recovery")
        elif padding:
            markers += ("--terminal-padding", "--keep-passing-audit")
        else:
            # This pin proves the executable workflow can transport the entire
            # authorized platform/scene list without dropping the second scope.
            markers += ("SCOPED_SCENE_CHECKPOINT_PLAN_V1",)
        if explained_batch:
            markers += ('EXPLAINED_SCENE_BATCH_V1', 'explained_scene_plan_verified')
        return all(marker in called for marker in markers)
    except (KeyError, OSError, ValueError, subprocess.SubprocessError):
        return False


class _BootstrapContentsNoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def private_native_completeness_failure(controller, token):
    """Read the exact reviewed private diagnostic; no Actions access is needed."""
    from tayvoriq_native_completeness_repair_v1 import FAILED_CONTROLLER, PROOF_PATH
    if type(controller) is not int or controller != FAILED_CONTROLLER or not token:
        return {}
    try:
        request = Request(f"https://api.github.com/repos/{STUDIO}/contents/{PROOF_PATH}?ref=main",
            headers={"Accept": "application/vnd.github+json", "User-Agent": "tayvoriq-native-completeness",
                     "Authorization": "Bearer " + token})
        with build_opener(_BootstrapContentsNoRedirect()).open(request, timeout=15) as response:
            payload = response.read(2 * 1024 * 1024 + 1)
        if len(payload) > 2 * 1024 * 1024:
            return {}
        record = json.loads(payload)
        raw = base64.b64decode("".join(record["content"].split()), validate=True)
        if len(raw) >= 1024 * 1024 or record.get("encoding") != "base64":
            return {}
        blob = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
        if record.get("sha") != blob:
            return {}
        value = json.loads(raw)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def private_native_completeness_worker_contract(token, public_repo, *, worker_ref="main",
                                                worker_id=None, worker_attempt=1):
    contract = private_bootstrap_worker_contract(token, public_repo, worker_ref=worker_ref, completeness=True)
    if not contract or worker_id is None:
        return contract
    # Admission inspects the pinned wrapper. Hydration additionally proves that
    # this actual fresh worker called that same immutable reusable workflow.
    if (type(worker_id) is not int or worker_id <= 0 or type(worker_attempt) is not int
            or worker_attempt != 1 or not re.fullmatch(r"[a-f0-9]{40}", str(worker_ref))):
        return {}
    try:
        request = Request(f"https://api.github.com/repos/{STUDIO}/actions/runs/{worker_id}",
            headers={"Accept": "application/vnd.github+json", "User-Agent": "tayvoriq-native-completeness",
                     "Authorization": "Bearer " + token})
        with build_opener(_BootstrapContentsNoRedirect()).open(request, timeout=15) as response:
            raw = response.read(1024 * 1024 + 1)
        if len(raw) >= 1024 * 1024:
            return {}
        run = json.loads(raw)
        expected = f"{public_repo}/.github/workflows/tayvoriq-deliver-video-now.yml@{contract['reusable_workflow_pin']}"
        references = [row for row in run.get("referenced_workflows", []) if row.get("path") == expected
                      and row.get("sha") == contract["reusable_workflow_pin"]]
        if (run.get("id") != worker_id or run.get("run_attempt") != 1 or run.get("head_sha") != worker_ref
                or run.get("head_branch") != "main" or str(run.get("path", "")).split("@")[0] != STUDIO_WORKFLOW
                or run.get("status") != "in_progress" or len(references) != 1):
            return {}
        return contract
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def private_bootstrap_worker_contract(token, public_repo, *, worker_ref="main", completeness=False):
    """Read the real private worker pin and prove its immutable bootstrap transport."""
    if (not token or public_repo != "mojo72549-arch/tayvoriq-control-plane"
            or (worker_ref != "main" and not re.fullmatch(r"[a-f0-9]{40}", str(worker_ref)))):
        return {}

    def content(repo, path, ref):
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "tayvoriq-bootstrap-contract"}
        if repo == STUDIO:
            headers["Authorization"] = "Bearer " + token
        request = Request(f"https://api.github.com/repos/{repo}/contents/{path}?ref={ref}", headers=headers)
        # Contents has no required redirect. Never forward the private token.
        with build_opener(_BootstrapContentsNoRedirect()).open(request, timeout=15) as response:
            payload = response.read(ARTIFACT_LIMIT + 1)
        if len(payload) > ARTIFACT_LIMIT:
            raise ValueError("BOOTSTRAP_WORKFLOW_RESPONSE_TOO_LARGE")
        record = json.loads(payload)
        raw = base64.b64decode("".join(record["content"].split()), validate=True)
        blob = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
        if record.get("sha") != blob:
            raise ValueError("BOOTSTRAP_WORKFLOW_CONTENTS_HASH_MISMATCH")
        return raw

    reusable = ".github/workflows/tayvoriq-deliver-video-now.yml"
    try:
        private = content(STUDIO, STUDIO_WORKFLOW, worker_ref).decode()
        production = re.search(r"(?ms)^  produce:\s*\n(.*?)(?=^  [A-Za-z_][\w-]*:|\Z)", private)
        if not production:
            return {}
        job = production[1]
        pins = re.findall(r"^    uses:\s*" + re.escape(f"{public_repo}/{reusable}")
                          + r"@([a-f0-9]{40})\s*$", job, re.MULTILINE)
        if len(pins) != 1 or not re.search(r"^      compute_only:\s*true\s*$", job, re.MULTILINE):
            return {}
        called_raw = content(public_repo, reusable, pins[0])
        called = called_raw.decode()
        verify = called.split("      - name: Verify immutable implementation checkout\n", 1)[1]
        verify = verify.split("\n      - name:", 1)[0]
        commands = [line.strip() for line in verify.split("        run: |\n", 1)[1].splitlines()
                    if line.strip() and not line.lstrip().startswith("#")]
        actual = 'actual=$(git -C implementation rev-parse HEAD)'
        expected = 'expected="${{ steps.production_green.outputs.implementation_sha }}"'
        export = 'echo "TAYVORIQ_IMPLEMENTATION_SHA=$actual" >> "$GITHUB_ENV"'
        comparison = [i for i, line in enumerate(commands)
                      if line.startswith('test "$actual" = "$expected" || {')
                      and 'IMMUTABLE_IMPLEMENTATION_CHECKOUT_FAILED:' in line and 'exit 1;' in line]
        implementation_verified = (commands[0] == "set -euo pipefail" and len(comparison) == 1
            and commands.count(actual) == commands.count(expected) == commands.count(export) == 1
            and commands.index(actual) < commands.index(expected) < comparison[0] < commands.index(export)
            and not any(re.match(r"(?:if|for|while|case|function)\b", line) for line in commands))
        executable = "\n".join(line for line in called.splitlines() if not line.lstrip().startswith("#"))
        cli_verified = (all(marker in executable for marker in
            ("CALIBRATED_NATIVE_BOOTSTRAP_CONTINUATION", "calibrated_native_bootstrap_continuation",
             "tayvoriq_editorial_checkpoint_repair_v1.py", '"${editorial_args[@]}"'))
            and bool(re.search(r"(?m)^\s*editorial_args\+=\(--calibrated-native-bootstrap-continuation\s+[^\n]+\)\s*$", executable)))
        if not implementation_verified or not cli_verified:
            return {}
        if completeness:
            from tayvoriq_native_completeness_repair_v1 import KIND, CLAIM_FIELD, WORKER_SCHEMA
            scoped_cli = (KIND in executable and CLAIM_FIELD in executable
                and bool(re.search(r"(?m)^\s*editorial_args\+=\(--native-speech-completeness-repair\s+[^\n]+\)\s*$", executable)))
            if not scoped_cli:
                return {}
            return {"schema": WORKER_SCHEMA, "reusable_workflow_pin": pins[0],
                "workflow_file_sha256": hashlib.sha256(called_raw).hexdigest(),
                "implementation_export_verified": True, "completeness_cli_verified": True}
        return {"schema": "tayvoriq-calibrated-bootstrap-worker-contract-v1",
                "reusable_workflow_pin": pins[0],
                "workflow_file_sha256": hashlib.sha256(called_raw).hexdigest(),
                "implementation_export_verified": True, "bootstrap_cli_verified": True}
    except (IndexError, KeyError, OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
        return {}


def contabo_decision(pointer, request, run, green, receipt, *, diagnostics, technical_lookup=None,
                     scoped_worker_ready=None, editorial_worker_ready=None,
                     editorial_cpu_lookup=None, editorial_cpu_worker_ready=None,
                     native_rate_lookup=None, calibrated_native_worker_ready=None,
                     terminal_failure_lookup=None, bootstrap_worker_contract=None,
                     completeness_lookup=None, completeness_worker_contract=None, pre_voice_checkpoint_ready=None,
                     explained_batch_worker_ready=None, now=None):
    if pointer.get("execution_backend") != "contabo_private_runner" or pointer.get("state") != "ACTIVE":
        return None
    if run.get("id") != pointer.get("golden_path_run_id") or run.get("status") != "completed" or run.get("conclusion") != "failure":
        return None
    if run.get("head_branch") != "main" or str(run.get("path", "")).split("@")[0] not in CONTROLLER_WORKFLOWS:
        return None
    controller, worker = run["id"], pointer.get("execution_run_id")
    identity(request, pointer)
    if type(worker) is not int or worker <= 0:
        return None
    verify(request, pointer, controller, worker)
    pending_ev_receipt = (receipt.get("status") == "RUNNING"
                          and (request.get("quality_recovery") or {}).get("repair_kind") == cta_repair.RESTART
                          and not request.get("ev_visual_recovery_used"))
    if (receipt.get("schema") != "tayvoriq-contabo-worker-v1" or (receipt.get("status") != "FAILED" and not pending_ev_receipt)
            or receipt.get("controller_run_id") != controller or receipt.get("worker_run_id") != worker
            or receipt.get("request_id") != request["request_id"]
            or receipt.get("source_context_sha256") != request["source_context_sha256"]):
        return None
    checked = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    decision = {
        "schema": "tayvoriq-contabo-quality-decision-v1", "request_id": request["request_id"],
        "source_context_sha256": request["source_context_sha256"], "controller_run_id": controller,
        "worker_run_id": worker, "state": "DIAGNOSTICS_REQUIRED", "checked_at": checked.isoformat(),
        "controller_ended_at": run.get("updated_at"), "failed_step": receipt.get("failed_step"),
        "user_action_required": False, "quality_gates_weakened": False,
    }
    voice_revision = request.get("contabo_voice_review_revision") or {}
    if (voice_revision.get("controller_run_id") == controller and voice_revision.get("scope") == "voice_only"
            and receipt.get("failure_code") == "VOICE_REVIEW_REVISION_FAILED"):
        decision.update(state="TECHNICAL_REPAIR_REQUIRED", repair_kind="VOICE_REVIEW_REVISION",
                        failure_code=receipt["failure_code"], failure_reason=receipt.get("failure_reason"))
        return decision
    completeness_claim = request.get("native_speech_completeness_repair") or {}
    if completeness_claim.get("controller_run_id") == controller:
        decision.update(state="RECOVERY_EXHAUSTED", repair_kind="NATIVE_SPEECH_COMPLETENESS_REPAIR",
                        attempt_used=True, owner="TAYVORIQ-Produktionstechnik",
                        decision_required="REVIEW_FAILED_NATIVE_SPEECH_COMPLETENESS_REPAIR")
        return exhausted_diagnostics(decision, request, receipt, terminal_failure_lookup,
                                     claim_field="native_speech_completeness_repair")
    bootstrap_claim = request.get("calibrated_native_bootstrap_continuation") or {}
    if bootstrap_claim.get("controller_run_id") == controller:
        decision.update(state="RECOVERY_EXHAUSTED", repair_kind="CALIBRATED_NATIVE_BOOTSTRAP_CONTINUATION",
                        attempt_used=True, owner="TAYVORIQ-Produktionstechnik",
                        decision_required="REVIEW_FAILED_CALIBRATED_BOOTSTRAP_CONTINUATION")
        exhausted_diagnostics(decision, request, receipt, terminal_failure_lookup,
                              claim_field="calibrated_native_bootstrap_continuation")
        # This spent native take cannot reopen the bootstrap or any older slot.
        # Only the separately authenticated content-loss diagnosis can support
        # an explicit additional one-use operation with a different native scope.
        if "native_speech_completeness_repair" in request or not completeness_lookup:
            return decision
        from tayvoriq_native_completeness_repair_v1 import (
            NativeCompletenessError, validate_completeness_failure, build_completeness_repair)
        proof = completeness_lookup(controller)
        if not proof:
            return decision
        try:
            facts = validate_completeness_failure(request, proof, controller=controller, worker=worker,
                worker_attempt=receipt.get("worker_run_attempt", 1))
            exhausted_diagnostics(decision, request, receipt, lambda _: proof["terminal_proof"],
                                  claim_field="calibrated_native_bootstrap_continuation")
            if decision.get("diagnostic_state") != "VERIFIED":
                return decision
            decision.update(state="AWAITING_VERIFIED_NATIVE_SPEECH_COMPLETENESS_FIX",
                repair_kind="NATIVE_SPEECH_COMPLETENESS_REPAIR", attempt_used=False,
                failure_code=facts["failure_code"], spent_parent_generation=facts["spent_parent_generation"],
                diagnostic_classification=facts["diagnostic_classification"],
                original_duration_passed=False, diagnostic_quality_approved=False,
                decision_required="VERIFY_NATIVE_SPEECH_COMPLETENESS_RUNTIME_AND_CALLER")
            contract = completeness_worker_contract() if completeness_worker_contract else {}
            plan = build_completeness_repair(request, proof, green, controller=controller, worker=worker,
                worker_attempt=receipt.get("worker_run_attempt", 1), worker_contract=contract)
            if plan:
                decision.update(state="RETRY_ELIGIBLE", native_completeness_plan=plan,
                    decision_key=plan["decision_key"], next_implementation_sha=plan["next_implementation_sha"],
                    decision_required="EXECUTE_BOUND_NATIVE_SPEECH_COMPLETENESS_REPAIR")
        except NativeCompletenessError as error:
            diagnostic_failure(decision, str(error))
        return decision
    if receipt.get("failed_step") != "Assert publishable production output" and not pending_ev_receipt:
        decision["state"] = "TECHNICAL_REPAIR_REQUIRED"
        return decision
    previous = request.get("quality_recovery") or {}
    cpu_claim = request.get("editorial_cpu_recovery") or {}
    calibrated_claim = request.get("calibrated_native_delivery") or {}
    if calibrated_claim.get("controller_run_id") == controller:
        decision.update(state="RECOVERY_EXHAUSTED", repair_kind=CALIBRATED_NATIVE_DELIVERY,
                        attempt_used=True, owner="TAYVORIQ-Produktionstechnik",
                        decision_required="REVIEW_FAILED_CALIBRATED_NATIVE_DELIVERY")
        observed = []
        def current_failure(bound_worker):
            evidence = terminal_failure_lookup(bound_worker)
            observed.append(evidence)
            return evidence
        exhausted_diagnostics(decision, request, receipt,
            current_failure if terminal_failure_lookup else None, claim_field="calibrated_native_delivery")
        # The historical delivery never reopens. Only the exact authenticated
        # pre-synthesis bootstrap incident can authorize a separate child.
        if bootstrap_claim or decision.get("diagnostic_state") != "VERIFIED" or not bootstrap_worker_contract:
            return decision
        from tayvoriq_calibrated_bootstrap_continuation_v1 import (
            BootstrapContinuationError, validate_bootstrap_failure, build_bootstrap_continuation,
        )
        try:
            facts = validate_bootstrap_failure(request, observed[0], controller=controller, worker=worker,
                                              worker_attempt=receipt.get("worker_run_attempt", 1))
            decision.update(state="AWAITING_VERIFIED_CALIBRATED_BOOTSTRAP_FIX",
                repair_kind="CALIBRATED_NATIVE_BOOTSTRAP_CONTINUATION", attempt_used=False,
                failure_code=facts["failure_code"], zero_generation_verified=True,
                parent_local_claim_consumed=True,
                decision_required="VERIFY_CALIBRATED_BOOTSTRAP_RUNTIME_AND_TRANSPORT")
            contract = bootstrap_worker_contract()
            plan = build_bootstrap_continuation(request, observed[0], green,
                controller=controller, worker=worker, worker_attempt=receipt.get("worker_run_attempt", 1),
                worker_contract=contract)
            if plan:
                decision.update(state="RETRY_ELIGIBLE", bootstrap_native_plan=plan,
                    decision_key=plan["decision_key"], next_implementation_sha=plan["next_implementation_sha"],
                    decision_required="EXECUTE_BOUND_CALIBRATED_BOOTSTRAP_CONTINUATION")
        except BootstrapContinuationError as error:
            diagnostic_failure(decision, str(error))
        return decision
    if cpu_claim.get("controller_run_id") == controller:
        decision.update(state="RECOVERY_EXHAUSTED", repair_kind=EDITORIAL_CPU_RECOVERY,
                        attempt_used=True, owner="TAYVORIQ-Produktionstechnik",
                        decision_required="REVIEW_FAILED_EDITORIAL_CPU_CONTINUATION")
        exhausted_diagnostics(decision, request, receipt, terminal_failure_lookup,
                              claim_field="editorial_cpu_recovery")
        if native_rate_lookup and not calibrated_claim:
            proof = native_rate_lookup(controller)
            if proof:
                decision.update(state="CALIBRATED_NATIVE_RATE_DIAGNOSTICS_REQUIRED",
                                repair_kind=CALIBRATED_NATIVE_DELIVERY,
                                decision_required="VERIFY_NATIVE_RATE_MEASUREMENT")
                from tayvoriq_calibrated_native_delivery_v1 import (
                    CalibratedNativeDeliveryError, build_calibrated_native_delivery, validate_rate_measurement,
                )
                try:
                    verified = validate_rate_measurement(proof, request, controller=controller, worker=worker)
                    # The independent rate proof contains these same current
                    # failure documents; it can supply diagnosis even while a
                    # separate artifact read is temporarily unavailable.
                    from tayvoriq_contabo_terminal_failure import terminal_evidence_from_rate_measurement
                    exhausted_diagnostics(decision, request, receipt,
                        lambda _: terminal_evidence_from_rate_measurement(proof),
                        claim_field="editorial_cpu_recovery")
                    if decision["diagnostic_state"] != "VERIFIED":
                        return decision
                    decision.update(state="AWAITING_VERIFIED_CALIBRATED_NATIVE_DELIVERY",
                        repair_kind=CALIBRATED_NATIVE_DELIVERY, attempt_used=False,
                        verified_rate=verified["verified_rate"], original_duration_passed=False,
                        decision_required="VERIFY_SOURCE_BOUND_CALIBRATED_NATIVE_IMPLEMENTATION")
                    plan = build_calibrated_native_delivery(request, proof, green, controller=controller, worker=worker)
                    if plan and calibrated_native_worker_ready and calibrated_native_worker_ready():
                        decision.update(state="RETRY_ELIGIBLE", calibrated_native_plan=plan,
                            decision_key=plan["decision_key"], next_implementation_sha=plan["next_implementation_sha"],
                            decision_required="EXECUTE_BOUND_CALIBRATED_NATIVE_DELIVERY")
                except CalibratedNativeDeliveryError as error:
                    return diagnostic_failure(decision, str(error))
        return decision
    attempt_used = previous.get("controller_run_id") == controller
    decision["attempt_used"] = attempt_used
    if attempt_used and previous.get("repair_kind") == EDITORIAL_RECOVERY and editorial_cpu_lookup:
        from tayvoriq_editorial_cpu_continuation import (
            CpuContinuationError, build_cpu_continuation, validate_cpu_stop_proof,
        )
        decision.update(state="EDITORIAL_CPU_DIAGNOSTICS_REQUIRED", repair_kind=EDITORIAL_CPU_RECOVERY,
                        owner="TAYVORIQ-Produktionstechnik", decision_required="VERIFY_NATIVE_VOICE_CPU_STOP")
        if cpu_claim:
            decision.update(state="RECOVERY_EXHAUSTED", decision_required="REVIEW_FAILED_EDITORIAL_CPU_CONTINUATION")
            return decision
        proof = editorial_cpu_lookup(controller)
        if not proof:
            return decision
        try:
            # Canonical queue executions are fresh attempt-one workers. A raw
            # GitHub rerun is not an authorization for this continuation.
            worker_attempt = receipt.get("worker_run_attempt", 1)
            validate_cpu_stop_proof(request, proof, controller=controller,
                                    worker=worker, worker_attempt=worker_attempt)
            decision.update(state="AWAITING_VERIFIED_EDITORIAL_CPU_FIX",
                            decision_required="VERIFY_NATIVE_CPU_BUDGET_IMPLEMENTATION")
            plan = build_cpu_continuation(request, proof, green, controller=controller,
                                          worker=worker, worker_attempt=worker_attempt)
            if plan and editorial_cpu_worker_ready and editorial_cpu_worker_ready():
                decision.update(state="RETRY_ELIGIBLE", editorial_cpu_plan=plan,
                                decision_key=plan["decision_key"], next_implementation_sha=plan["next_implementation_sha"],
                                decision_required="EXECUTE_BOUND_EDITORIAL_CPU_CONTINUATION")
            return decision
        except CpuContinuationError as error:
            return diagnostic_failure(decision, str(error))
    if attempt_used and previous.get("repair_kind") in {PADDING_RECOVERY, EDITORIAL_RECOVERY}:
        decision["state"] = "RECOVERY_EXHAUSTED"
        if previous.get("repair_kind") == EDITORIAL_RECOVERY:
            decision.update(repair_kind=EDITORIAL_RECOVERY, owner="TAYVORIQ-Produktionstechnik",
                            decision_required="REVIEW_FAILED_EDITORIAL_ATTEMPT")
        return decision
    try:
        evidence = diagnostics(worker)
        if isinstance(evidence, dict):
            if pending_ev_receipt:
                return None
            return pre_voice_decision(decision, pointer, request, receipt, green, evidence, pre_voice_checkpoint_ready)
        artifact, worker_ended_at, (manifest, checkpoint, report, audit, *publication) = evidence
        if not all(isinstance(value, dict) for value in (manifest, checkpoint, report, audit)):
            raise DiagnosticEvidenceError("DIAGNOSTIC_FILE_INVALID_OBJECT")
        implementation = manifest["implementation_sha"]
        if (not re.fullmatch(r"[a-f0-9]{40}", implementation)
                or str(manifest.get("run_id")) != str(controller)
                or str(manifest.get("execution_run_id")) != str(worker)
                or str(checkpoint.get("run_id")) != str(controller)
                or checkpoint.get("implementation_sha") != implementation
                or any(x.get("source_request_id") != request["request_id"]
                       or x.get("source_context_sha256") != request["source_context_sha256"]
                       for x in (manifest, checkpoint))
                or any(x.get("quality_gates_weakened") is not False for x in (manifest, checkpoint, report, audit))):
            return diagnostic_failure(decision, "DIAGNOSTIC_BINDING_MISMATCH")
    except DiagnosticEvidenceError as error:
        return diagnostic_failure(decision, error.code, files=error.files)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, zipfile.BadZipFile):
        return diagnostic_failure(decision, "DIAGNOSTIC_FETCH_OR_FORMAT_FAILED")
    certificate = report if report.get("schema") == REPORTLESS_SCHEMA else report.get("checkpoint_audit_evidence")
    # A timed-out picture repair can replace one MP4 before it finishes the
    # other. Its previous frame audit may therefore no longer match the
    # checkpoint. This route can only re-audit and repair, never approve it.
    blockers = [v for v in audit.get("blockers") or [] if isinstance(v, str)]
    scenes = sorted(set(re.findall(r"^visual_agent:scene_(?:off_topic|repeated_motif):(tiktok|youtube_shorts):([1-9][0-9]?)$",
                                    "\n".join(blockers), re.MULTILINE)))
    visual_retry = dict(decision, artifact_id=artifact, implementation_sha=implementation, stopped_at=worker_ended_at)
    if ev_visual_retry(visual_retry, request, green, checkpoint, report, audit, scenes):
        visual_retry["failed_step"] = "Assert publishable production output"
        visual_retry["scenes"] = [{"platform": p, "scene": int(n)} for p, n in scenes]
        return visual_retry
    if pending_ev_receipt:
        return None
    authenticated_voices_passed = None
    if certificate:
        try:
            authenticated_voices_passed = authenticated_voice_evidence(checkpoint, audit, certificate)
        except DiagnosticEvidenceError as error:
            return diagnostic_failure(decision, error.code, files=error.files)
        except (AttributeError, KeyError, TypeError, ValueError):
            return diagnostic_failure(decision, "DIAGNOSTIC_CHECKPOINT_PROOF_INVALID")
        hashes = checkpoint.get('files_sha256') or {}
        present = lambda paths: all(re.fullmatch(r'[a-f0-9]{64}', str(hashes.get(path) or '')) for path in paths)
        phases = []
        if manifest.get('lightweight_preflight_passed') is True:
            phases.append('preflight')
        if present([f'{platform}/text_package.json' for platform in PLATFORMS]):
            phases.extend(('script', 'scenes'))
        if authenticated_voices_passed is True:
            phases.append('voice')
        if present(['short_tiktok.mp4', 'short_youtube.mp4']):
            phases.append('render')
        decision.update(checkpoint_completed_phases=phases, checkpoint_confirmed_at=checkpoint.get('created_at'),
                        checkpoint_proof_sha256=content_digest(checkpoint), quality_failed=audit.get('passed') is False)
    if report.get("editorial_checkpoint_evidence") is not None:
        from tayvoriq_editorial_recovery_plan import (
            EditorialEvidenceError, editorial_defects, editorial_repair_plan,
        )
        try:
            editorial = editorial_defects(request, manifest, checkpoint, report,
                                         controller=controller, worker=worker)
            if editorial:
                decision.update(state="AWAITING_VERIFIED_EDITORIAL_FIX", artifact_id=artifact,
                                implementation_sha=implementation, stopped_at=worker_ended_at,
                                repair_kind=EDITORIAL_RECOVERY, source_defects=editorial["defects"],
                                voice_reuse_allowed=False, owner="TAYVORIQ-Produktionstechnik",
                                decision_required="VERIFY_SOURCE_BOUND_EDITORIAL_EXECUTOR")
                history = [previous, request.get("editorial_recovery") or {},
                           *(request.get("quality_recovery_history") or [])]
                if any(isinstance(item, dict) and item.get("repair_kind") == EDITORIAL_RECOVERY
                       for item in history):
                    decision.update(state="RECOVERY_EXHAUSTED", attempt_used=True,
                                    decision_required="REVIEW_FAILED_EDITORIAL_ATTEMPT")
                    return decision
                candidate = green.get("implementation_sha")
                if (green.get("schema") == "tayvoriq-production-green-v1"
                        and green.get("implementation_repository") == STUDIO
                        and green.get("full_preflight_passed") is True
                        and green.get("quality_gates_weakened") is False
                        and green.get("editorial_checkpoint_repair_verified") is True
                        and green.get("editorial_contract_hashes") == editorial_contract_hashes()
                        and isinstance(candidate, str) and re.fullmatch(r"[a-f0-9]{40}", candidate)
                        and editorial_worker_ready and editorial_worker_ready()):
                    plan = editorial_repair_plan(request, manifest, checkpoint, report,
                        controller=controller, worker=worker, artifact_id=artifact,
                        next_implementation_sha=candidate)
                    if plan:
                        decision.update(plan, state="RETRY_ELIGIBLE", editorial_checkpoint_repair_verified=True,
                                        decision_required="EXECUTE_BOUND_EDITORIAL_REPAIR")
                return decision
        except EditorialEvidenceError as error:
            return diagnostic_failure(decision, str(error))
        except (AttributeError, KeyError, TypeError, ValueError, RuntimeError):
            return diagnostic_failure(decision, "EDITORIAL_CHECKPOINT_PROOF_INVALID")
    if attempt_used and previous.get("repair_kind") == SCENE_RECOVERY:
        decision.update(state="RECOVERY_EXHAUSTED", artifact_id=artifact, implementation_sha=implementation,
                        repair_kind=SCENE_RECOVERY, stopped_at=worker_ended_at,
                        voice_platforms_passed=authenticated_voices_passed is True,
                        diagnostic_state="VERIFIED", failure_code="SCENE_REPAIR_FAILED",
                        failure_reason_sha256=content_digest(report.get("reason")),
                        scenes=[{"platform": p, "scene": int(n)} for p, n in scenes])
        repeated = [v for v in blockers if v.startswith('visual_agent:scene_repeated_motif:')]
        visual = audit.get('visual_review') or {}
        expected_batch = [('tiktok', '3'), ('youtube_shorts', '3'), ('youtube_shorts', '5')]
        if (previous.get('visual_score_contract_recovery_verified') is True
                and visual.get('score_contract_version') == 'visual-score-v1' and scenes == expected_batch):
            decision.update(state='AWAITING_VERIFIED_SCENE_FIX', failure_code='EXPLAINED_SCENE_DEFECTS',
                            decision_required='VERIFY_EXPLAINED_SCENE_BATCH')
            checks = visual.get('scene_checks') or []
            bad = {(p,int(n)) for p,n in scenes}
            try:
                defects = {(r['platform'],r['scene']) for r in visual['quality_defects']
                           if r.get('observation') and r.get('correction')}
                complete = (len(checks)==12 and len({(r['platform'],r['scene']) for r in checks})==12
                    and {(r['platform'],r['scene']) for r in checks} == {(p,n) for p in PLATFORMS for n in range(1,7)}
                    and defects == bad and all(r.get('distinct') is True and r.get('relevant') is ((r['platform'],r['scene']) not in bad) for r in checks))
            except (KeyError,TypeError):complete=False
            candidate = str(green.get('implementation_sha') or '')
            history = [previous, *(request.get('quality_recovery_history') or [])]
            only_visual = all(v.startswith(('score_below_threshold:visual:', 'visual_agent:'))
                              or v == 'visual_agent_recommendation_block' for v in blockers)
            if (complete and only_visual and authenticated_voices_passed is True
                    and not any(r.get('explained_scene_plan_verified') is True for r in history)
                    and green.get('schema') == 'tayvoriq-production-green-v1'
                    and green.get('implementation_repository') == STUDIO and green.get('full_preflight_passed') is True
                    and green.get('quality_gates_weakened') is False and green.get('explained_scene_batch_verified') is True
                    and re.fullmatch(r'[a-f0-9]{40}',candidate) and candidate != implementation
                    and explained_batch_worker_ready and explained_batch_worker_ready()):
                checkpoint_sha=content_digest(checkpoint)
                key=[request['request_id'],controller,worker,artifact,checkpoint_sha,candidate,'explained-scene-batch-v1']
                decision.update(state='RETRY_ELIGIBLE', next_implementation_sha=candidate, planned_attempts=1,
                    explained_scene_plan_verified=True, scoped_scene_plan_verified=True,
                    checkpoint_content_sha256=checkpoint_sha, decision_key=content_digest(key),
                    decision_required='REPLACE_ONLY_THREE_EXPLICITLY_REJECTED_SCENES')
        score = visual.get('score')
        checks = visual.get('scene_checks') or []
        try:
            unexplained_score = (type(score) in (int, float) and 0 <= score < 78
                and blockers == [f'score_below_threshold:visual:{score}<78']
                and audit.get('thresholds', {}).get('visual') == 78
                and visual.get('passed') is True and not visual.get('blockers')
                and not visual.get('score_contract_version') and len(checks) == 12
                and {(r['platform'], r['scene']) for r in checks} == {(p,n) for p in PLATFORMS for n in range(1,7)}
                and all(r.get('relevant') is True and r.get('distinct') is True for r in checks))
        except (KeyError, TypeError):
            unexplained_score = False
        if unexplained_score:
            decision.update(failure_code='VISUAL_SCORE_EXPLANATION_MISSING', visual_score=score,
                            decision_required='VERIFY_VISUAL_SCORE_CONTRACT')
            candidate = str(green.get('implementation_sha') or '')
            history = [previous, *(request.get('quality_recovery_history') or [])]
            if (authenticated_voices_passed is True and previous.get('retained_clip_recovery_verified') is True
                    and not any(row.get('visual_score_contract_recovery_verified') is True for row in history)
                    and green.get('schema') == 'tayvoriq-production-green-v1'
                    and green.get('implementation_repository') == STUDIO and green.get('full_preflight_passed') is True
                    and green.get('quality_gates_weakened') is False and green.get('visual_score_contract_verified') is True
                    and re.fullmatch(r'[a-f0-9]{40}', candidate) and candidate != implementation):
                checkpoint_sha = content_digest(checkpoint)
                key = [request['request_id'], controller, worker, artifact, checkpoint_sha, candidate, 'score-contract-v1']
                decision.update(state='RETRY_ELIGIBLE', next_implementation_sha=candidate, planned_attempts=1,
                                scenes=[{'platform':'tiktok','scene':3}], scoped_scene_plan_verified=True,
                                visual_score_contract_recovery_verified=True,
                                checkpoint_content_sha256=checkpoint_sha, decision_key=content_digest(key),
                                decision_required='AUDIT_IDENTICAL_EXPORTS_WITH_EXPLAINED_SCORES')
        if repeated == ['visual_agent:scene_repeated_motif:tiktok:3'] and scenes == [('tiktok', '3')]:
            decision.update(failure_code='REPEATED_SCENE_MOTIF', decision_required='VERIFY_RETAINED_CLIP_EXCLUSION')
            checks = (audit.get('visual_review') or {}).get('scene_checks') or []
            try:
                targets = {(row['platform'], int(row['scene'])): row for row in checks}
                complete = (len(checks) == len(targets) == 12
                    and set(targets) == {(p, n) for p in PLATFORMS for n in range(1, 7)}
                    and all(row.get('relevant') is True
                            and row.get('distinct') is (key != ('tiktok', 3)) for key, row in targets.items()))
            except (KeyError, TypeError, ValueError):
                complete = False
            candidate = str(green.get('implementation_sha') or '')
            history = [previous, *(request.get('quality_recovery_history') or [])]
            if (complete and authenticated_voices_passed is True and previous.get('frame_timing_recovery_verified') is True
                    and not any(row.get('retained_clip_recovery_verified') is True for row in history)
                    and green.get('schema') == 'tayvoriq-production-green-v1'
                    and green.get('implementation_repository') == STUDIO and green.get('full_preflight_passed') is True
                    and green.get('single_scene_checkpoint_repair_verified') is True
                    and green.get('scoped_scene_plan_verified') is True
                    and green.get('quality_gates_weakened') is False and green.get('retained_clip_exclusion_verified') is True
                    and re.fullmatch(r'[a-f0-9]{40}', candidate) and candidate != implementation):
                checkpoint_sha = content_digest(checkpoint)
                key = [request['request_id'], controller, worker, artifact, checkpoint_sha, candidate, 'retained-clip-v1']
                decision.update(state='RETRY_ELIGIBLE', next_implementation_sha=candidate, planned_attempts=1,
                                scoped_scene_plan_verified=True, retained_clip_recovery_verified=True,
                                checkpoint_content_sha256=checkpoint_sha, decision_key=content_digest(key),
                                decision_required='REPLACE_ONLY_REPEATED_TIKTOK_SCENE_3')
        if report.get("reason") == "Bound single-scene repair stopped: ValueError: ambiguous frame boundary in duration-only report":
            decision.update(failure_code="AMBIGUOUS_SCENE_FRAME_BOUNDARY",
                            decision_required="VERIFY_RENDERER_TIMING_RECONSTRUCTION")
            candidate = str(green.get('implementation_sha') or '')
            used = [previous, *(request.get('quality_recovery_history') or [])]
            if (authenticated_voices_passed is True and previous.get('ev_two_scene_plan_verified') is True
                    and scenes == [('tiktok', '1'), ('tiktok', '3')]
                    and not any(row.get('frame_timing_recovery_verified') is True for row in used)
                    and green.get('schema') == 'tayvoriq-production-green-v1'
                    and green.get('implementation_repository') == STUDIO
                    and green.get('full_preflight_passed') is True and green.get('quality_gates_weakened') is False
                    and green.get('scene_timing_reconstruction_verified') is True
                    and re.fullmatch(r'[a-f0-9]{40}', candidate) and candidate != implementation):
                checkpoint_sha = content_digest(checkpoint)
                key = [request['request_id'], controller, worker, artifact, checkpoint_sha, candidate, 'frame-timing-v1']
                decision.update(state='RETRY_ELIGIBLE', next_implementation_sha=candidate, planned_attempts=1,
                                ev_two_scene_plan_verified=True, scoped_scene_plan_verified=True,
                                frame_timing_recovery_verified=True, checkpoint_content_sha256=checkpoint_sha,
                                decision_key=content_digest(key), decision_required='REPLACE_ONLY_TIKTOK_SCENES_1_AND_3')
        gate = publication[0] if publication else {}
        mix = gate.get("production_mix") or {}
        variants = mix.get("variants") or {}
        issues = {name: variant.get("issues") for name, variant in variants.items() if variant.get("passed") is False}
        if (audit.get("passed") is True and not audit.get("blockers")
                and all((gate.get("variants") or {}).get(name, {}).get("passed") is True
                        for name in ("youtube_shorts", "tiktok"))
                and gate.get("top_level_issues") == ["final-production-mix-gate-not-passed"]
                and mix.get("passed") is False and mix.get("quality_gates_weakened") is False
                and mix.get("cross_variant_issues") == [] and gate.get("quality_gates_weakened") is False
                and len(issues) == 1 and set(issues) <= {"youtube_shorts", "tiktok"}
                and list(issues.values()) == [["production-mix-silent-interval"]]):
            platform, = issues
            decision.update(state="AWAITING_VERIFIED_PADDING_FIX", platform=platform,
                            stopped_at=worker_ended_at, voice_platforms_passed=True)
            candidate = green.get("implementation_sha") or ""
            if (green.get("schema") == "tayvoriq-production-green-v1" and green.get("implementation_repository") == STUDIO
                    and green.get("full_preflight_passed") is True and green.get("quality_gates_weakened") is False
                    and green.get("terminal_padding_checkpoint_verified") is True and candidate != implementation
                    and isinstance(candidate, str) and re.fullmatch(r"[a-f0-9]{40}", candidate)
                    and scoped_worker_ready and scoped_worker_ready()):
                key = [request["request_id"], controller, worker, artifact, PADDING_RECOVERY, platform]
                decision.update(state="RETRY_ELIGIBLE", next_implementation_sha=candidate, planned_attempts=1,
                                repair_kind=PADDING_RECOVERY, decision_key=hashlib.sha256(json.dumps(key).encode()).hexdigest())
        return decision
    voice = any(v.startswith("pronunciation_interpretation:") for v in blockers)
    budget = report.get("runtime_budget_seconds")
    decision.update(artifact_id=artifact, implementation_sha=implementation, stopped_at=worker_ended_at,
                    budget_seconds=budget if type(budget) is int and 60 <= budget <= 3600 else None,
                    deadline_exceeded=report.get("deadline_exceeded") is True,
                    voice_blocked=voice, scenes=[{"platform": p, "scene": int(n)} for p, n in scenes])
    timeout = verified_timeout(report, worker, decision["budget_seconds"])
    if timeout:
        decision["timeout"] = timeout
    if certificate:
        missing_report = certificate.get("completion_report_missing") is True
        decision.update(completion_report_missing=missing_report,
                        diagnostic_evidence="HASH_BOUND_CHECKPOINT_AUDIT_AND_VOICE",
                        voice_platforms_passed=authenticated_voices_passed is True,
                        voice_blocked=voice or authenticated_voices_passed is not True)
        if missing_report and not timeout:
            decision["deadline_exceeded"] = None
        if authenticated_voices_passed is not True:
            # A legacy report's broad voice-pass flag must not override richer
            # checkpoint-bound evidence that fails the human-voice contract.
            decision["state"] = "QUALITY_REPAIR_REQUIRED"
            return decision
        if (previous.get("repair_kind") == EV_VISUAL_RECOVERY
                and scenes == [("tiktok", "1"), ("tiktok", "3")]
                and report.get("state") == "PUBLISHABLE_OUTPUT_RETRY_REQUIRED"
                and report.get("deadline_exceeded") is True
                and checkpoint.get("controller_state") == "PUBLISHABLE_OUTPUT_RETRY_REQUIRED"
                and audit.get("passed") is False):
            decision.update(state="AWAITING_VERIFIED_SCENE_FIX", repair_kind=SCENE_RECOVERY,
                            ev_two_scene_plan_verified=False, voice_platforms_passed=True,
                            decision_required="VERIFY_TIKTOK_SCENES_1_AND_3")
            candidate = str(green.get("implementation_sha") or "")
            token = os.environ.get("STUDIO_READ_TOKEN") or os.environ.get("GH_TOKEN")
            if (token and green.get("schema") == "tayvoriq-production-green-v1" and green.get("implementation_repository") == STUDIO
                    and green.get("full_preflight_passed") is True and green.get("quality_gates_weakened") is False
                    and green.get("single_scene_checkpoint_repair_verified") is True
                    and re.fullmatch(r"[a-f0-9]{40}", candidate) and candidate != implementation
                    and private_ev_scoped_scenes_ready(token, candidate)):
                checkpoint_sha = content_digest(checkpoint)
                key = [request["request_id"], controller, worker, artifact, checkpoint_sha, SCENE_RECOVERY, scenes, candidate]
                decision.update(state="RETRY_ELIGIBLE", next_implementation_sha=candidate, planned_attempts=1,
                                ev_two_scene_plan_verified=True, scoped_scene_plan_verified=True,
                                checkpoint_content_sha256=checkpoint_sha, decision_key=content_digest(key),
                                decision_required="REPLACE_ONLY_TIKTOK_SCENES_1_AND_3")
            return decision
        if (not voice and authenticated_voices_passed is True and one_story_scene(scenes, audit)
                and checkpoint.get("controller_state") == "PUBLISHABLE_OUTPUT_RETRY_REQUIRED"):
            decision["state"] = "AWAITING_VERIFIED_SCENE_FIX"
            candidate = green.get("implementation_sha") or ""
            if (green.get("schema") == "tayvoriq-production-green-v1"
                    and green.get("implementation_repository") == STUDIO
                    and green.get("full_preflight_passed") is True and green.get("quality_gates_weakened") is False
                    and green.get("single_scene_checkpoint_repair_verified") is True
                    and green.get("scoped_scene_plan_verified") is True
                    and isinstance(candidate, str) and re.fullmatch(r"[a-f0-9]{40}", candidate)
                    and candidate != implementation and scoped_worker_ready and scoped_worker_ready()):
                key = [request["request_id"], controller, worker, artifact, SCENE_RECOVERY, scenes]
                decision.update(state="RETRY_ELIGIBLE", next_implementation_sha=candidate, planned_attempts=1,
                                repair_kind=SCENE_RECOVERY, scoped_scene_plan_verified=True,
                                decision_key=hashlib.sha256(json.dumps(key).encode()).hexdigest())
            return decision
    if timeout:
        voice_passed = report.get("voice_platforms_passed") == ["tiktok", "youtube_shorts"] and not voice
        decision.update(timeout=timeout, voice_platforms_passed=voice_passed,
                        state="AWAITING_VERIFIED_SCENE_FIX" if scenes and voice_passed
                        and report.get("repair_target_stages") == ["VISUALS"] else "TECHNICAL_REPAIR_REQUIRED")
        candidate = green.get("implementation_sha") or ""
        if (decision["state"] == "AWAITING_VERIFIED_SCENE_FIX" and len(scenes) == 1
                and audit.get("passed") is False and report.get("state") == "PUBLISHABLE_OUTPUT_RETRY_REQUIRED"
                and green.get("schema") == "tayvoriq-production-green-v1"
                and green.get("implementation_repository") == STUDIO
                and green.get("full_preflight_passed") is True and green.get("quality_gates_weakened") is False
                and green.get("single_scene_checkpoint_repair_verified") is True
                and isinstance(candidate, str) and re.fullmatch(r"[a-f0-9]{40}", candidate) and candidate != implementation
                and scoped_worker_ready and scoped_worker_ready()):
            key = [request["request_id"], controller, worker, artifact, SCENE_RECOVERY, *scenes[0]]
            decision.update(state="RETRY_ELIGIBLE", next_implementation_sha=candidate, planned_attempts=1,
                            repair_kind=SCENE_RECOVERY, decision_key=hashlib.sha256(json.dumps(key).encode()).hexdigest())
        return decision
    if attempt_used:
        decision["state"] = "RECOVERY_EXHAUSTED"
        timeout = report.get("voice_timeout_seconds")
        if (type(timeout) is int and 60 <= timeout <= 1800 and voice
                and report.get("state") == "PUBLISHABLE_OUTPUT_RETRY_REQUIRED"
                and request["quality_recovery"].get("repair_kind") != VOICE_RECOVERY):
            decision.update(state="TECHNICAL_ANALYSIS_REQUIRED", voice_timeout_seconds=timeout)
            case = technical_lookup(controller) if technical_lookup else {}
            if (case.get("schema") == "tayvoriq-contabo-technical-case-v1"
                    and all(case.get(k) == decision[k] for k in
                            ("request_id", "source_context_sha256", "controller_run_id", "worker_run_id", "artifact_id"))
                    and case.get("failed_implementation_sha") == implementation
                    and case.get("voice_timeout_seconds") == timeout and case.get("quality_gates_weakened") is False):
                decision["technical_case_state"] = case.get("state")
                if case.get("state") == "PLAN_VERIFIED" and case.get("plan") == VOICE_PLAN and case.get("shared_checkpoint_proved") is True:
                    decision["state"] = "AWAITING_VERIFIED_TECHNICAL_FIX"
                    candidate = green.get("implementation_sha") or ""
                    if (green.get("schema") == "tayvoriq-production-green-v1"
                            and green.get("implementation_repository") == STUDIO
                            and green.get("full_preflight_passed") is True and green.get("quality_gates_weakened") is False
                            and green.get("voice_checkpoint_isolation_verified") is True
                            and isinstance(candidate, str) and re.fullmatch(r"[a-f0-9]{40}", candidate) and candidate != implementation):
                        key = [request["request_id"], controller, worker, artifact, candidate, VOICE_RECOVERY]
                        decision.update(state="RETRY_ELIGIBLE", next_implementation_sha=candidate, planned_attempts=1,
                                        repair_kind=VOICE_RECOVERY,
                                        decision_key=hashlib.sha256(json.dumps(key).encode()).hexdigest())
        return decision
    decision["state"] = "QUALITY_REPAIR_REQUIRED"
    if (audit.get("passed") is False and report.get("state") == "PUBLISHABLE_OUTPUT_RETRY_REQUIRED"
            and decision["deadline_exceeded"] and 0 < len(scenes) <= 2 and voice):
        decision["state"] = "AWAITING_VERIFIED_REPAIR"
        if (green.get("schema") == "tayvoriq-production-green-v1" and green.get("implementation_repository") == STUDIO
                and green.get("full_preflight_passed") is True and green.get("quality_gates_weakened") is False
                and green.get("mixed_checkpoint_recovery_verified") is True
                and re.fullmatch(r"[a-f0-9]{40}", (candidate := green.get("implementation_sha") or ""))
                and candidate != implementation):
            decision.update(state="RETRY_ELIGIBLE", next_implementation_sha=candidate, planned_attempts=1)
            stable = [decision[k] for k in ("request_id", "controller_run_id", "worker_run_id", "artifact_id", "next_implementation_sha")]
            decision["decision_key"] = hashlib.sha256(json.dumps(stable).encode()).hexdigest()
    return decision
