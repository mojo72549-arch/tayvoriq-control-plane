"""Authenticate a stopped request's actual scripts before a separate editorial repair.

This module cannot dispatch or declare an implementation ready. The lifecycle
owner must bind its result to the current terminal controller and verified code.
"""
from __future__ import annotations

import hashlib
import json
import re

EDITORIAL_RECOVERY = "EDITORIAL_CHECKPOINT_REPAIR"
EVIDENCE_SCHEMA = "tayvoriq-editorial-checkpoint-evidence-v1"
PLATFORMS = ("youtube_shorts", "tiktok")
FILES = ("job.json", "source_context.resume.json", *(f"{p}/{kind}.json"
         for p in PLATFORMS for kind in ("text_package", "render_report")))


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode()).hexdigest()


class EditorialEvidenceError(ValueError):
    pass


def require(condition, code):
    if not condition:
        raise EditorialEvidenceError(code)


def authenticated_editorial_job(request, manifest, checkpoint, report, *, controller, worker):
    """Return the hash-bound original job; absent optional evidence returns None."""
    certificate = report.get("editorial_checkpoint_evidence")
    if certificate is None:
        return None
    require(isinstance(certificate, dict)
            and certificate.get("schema") == EVIDENCE_SCHEMA
            and certificate.get("proof_source") == "verified-diagnostic-artifact"
            and certificate.get("quality_gates_weakened") is False,
            "EDITORIAL_EVIDENCE_SCHEMA_INVALID")
    require(all(x.get("source_request_id") == request["request_id"]
                and x.get("source_context_sha256") == request["source_context_sha256"]
                and str(x.get("run_id")) == str(controller)
                and x.get("quality_gates_weakened") is False
                for x in (manifest, checkpoint))
            and str(manifest.get("execution_run_id")) == str(worker)
            and checkpoint.get("implementation_sha") == manifest.get("implementation_sha"),
            "EDITORIAL_PARENT_IDENTITY_MISMATCH")
    require(digest(request["source_context"]) == request["source_context_sha256"],
            "EDITORIAL_APPROVED_SOURCE_HASH_MISMATCH")
    records, hashes = certificate.get("files"), checkpoint.get("files_sha256")
    require(isinstance(records, dict) and isinstance(hashes, dict), "EDITORIAL_HASH_INDEX_MISSING")
    documents = {}
    for name in FILES:
        record = records.get(name)
        require(isinstance(record, dict) and isinstance(record.get("document"), dict),
                "EDITORIAL_REQUIRED_DOCUMENT_MISSING:" + name)
        require(isinstance(hashes.get(name), str) and re.fullmatch(r"[a-f0-9]{64}", hashes[name])
                and record.get("file_sha256") == hashes[name]
                and record.get("content_sha256") == digest(record["document"]),
                "EDITORIAL_DOCUMENT_HASH_MISMATCH:" + name)
        documents[name] = record["document"]
    job, source = documents["job.json"], documents["source_context.resume.json"]
    require(source == request["source_context"] and digest(source) == request["source_context_sha256"],
            "EDITORIAL_SOURCE_CHANGED")
    require(job.get("topic") == request["topic"]
            and job.get("target_duration") == request["target_duration"]
            and job.get("language") == request["language"], "EDITORIAL_APPROVED_REQUEST_CHANGED")
    variants = job.get("variants")
    require(isinstance(variants, dict) and set(variants) == set(PLATFORMS),
            "EDITORIAL_PLATFORM_SET_CHANGED")
    for platform in PLATFORMS:
        variant = variants[platform]
        package = documents[f"{platform}/text_package.json"]
        render = documents[f"{platform}/render_report.json"]
        require(variant.get("text_package") == package
                and isinstance(variant.get("render"), dict)
                and isinstance(render.get("asset_report"), list)
                and render.get("requested_duration_seconds") == request["target_duration"]
                and package.get("source_context") == source
                and package.get("platform") == platform
                and package.get("target_duration") == request["target_duration"],
                "EDITORIAL_PLATFORM_BINDING_MISMATCH:" + platform)
        filename = "short_youtube.mp4" if platform == "youtube_shorts" else "short_tiktok.mp4"
        require(variant.get("video_path") == filename and isinstance(hashes.get(filename), str)
                and re.fullmatch(r"[a-f0-9]{64}", hashes[filename]),
                "EDITORIAL_PARENT_MEDIA_UNBOUND:" + platform)
    return job


def editorial_defects(request, manifest, checkpoint, report, *, controller, worker):
    """Prove a script defect without claiming that executable repair code exists."""
    from tayvoriq_spoken_claim_contract_v1 import evaluate_spoken_claims

    job = authenticated_editorial_job(request, manifest, checkpoint, report,
                                     controller=controller, worker=worker)
    if job is None:
        return None
    proofs = {p: evaluate_spoken_claims(job["variants"][p]["text_package"]) for p in PLATFORMS}
    if all(proof.get("applicable") is False for proof in proofs.values()):
        return None
    defects, metadata_defects = {}, {}
    records = report["editorial_checkpoint_evidence"]["files"]
    for platform, proof in proofs.items():
        require(proof.get("applicable") is True
                and not any(not x.startswith("source_main_claim_missing:") for x in proof.get("issues", [])),
                "EDITORIAL_SOURCE_CONTRACT_UNPROVABLE")
        if proof.get("passed") is False:
            defects[platform] = proof
        saved = records[f"{platform}/render_report.json"]["document"]
        current = job["variants"][platform]["render"]
        if saved != current:
            metadata_defects[platform] = {"reason": "PARENT_RENDER_METADATA_DISAGREES",
                "saved_report_sha256": digest(saved), "job_report_sha256": digest(current),
                "old_duration_proof_accepted": False, "required_action": "REBUILD_AND_MEASURE_FINAL_MEDIA"}
    return {"job": job, "defects": defects, "metadata_defects": metadata_defects} if defects else None


def editorial_repair_plan(request, manifest, checkpoint, report, *, controller, worker,
                          artifact_id, next_implementation_sha):
    """Return an exact one-attempt proposal only for source-proven spoken defects.

    Implementation readiness, terminal status, active-pointer ownership and the
    durable attempt claim remain mandatory responsibilities of the caller.
    """
    from tayvoriq_spoken_claim_contract_v1 import compile_editorial_checkpoint

    previous = [request.get("quality_recovery") or {}, request.get("editorial_recovery") or {},
                *(request.get("quality_recovery_history") or [])]
    require(not any(item.get("repair_kind") == EDITORIAL_RECOVERY for item in previous
                    if isinstance(item, dict)), "EDITORIAL_ATTEMPT_ALREADY_USED")
    require(request.get("approval_required_before_youtube_publish") is True
            and str(request.get("status") or "").upper() not in {"PUBLISHED", "CANCELLED", "REJECTED"},
            "EDITORIAL_REQUEST_NOT_REPAIRABLE")
    evidence = editorial_defects(request, manifest, checkpoint, report, controller=controller, worker=worker)
    if evidence is None:
        return None
    job, defects = evidence["job"], evidence["defects"]
    candidate = next_implementation_sha
    require(isinstance(candidate, str) and re.fullmatch(r"[a-f0-9]{40}", candidate),
            "EDITORIAL_VERIFIED_IMPLEMENTATION_REQUIRED")
    compiled = compile_editorial_checkpoint(job)
    plan = {
        "repair_kind": EDITORIAL_RECOVERY, "planned_attempts": 1,
        "request_id": request["request_id"], "source_context_sha256": request["source_context_sha256"],
        "topic": request["topic"], "target_duration": request["target_duration"],
        "parent_run_id": controller, "worker_run_id": worker, "artifact_id": artifact_id,
        "implementation_sha": manifest["implementation_sha"], "next_implementation_sha": candidate,
        "checkpoint_content_sha256": digest(checkpoint), "compiled_plan_sha256": digest(compiled),
        "before_script_sha256_by_platform": compiled["before_script_sha256_by_platform"],
        "after_script_sha256_by_platform": compiled["after_script_sha256_by_platform"],
        "source_defects": defects, "metadata_defects": evidence["metadata_defects"],
        "required_invalidations": compiled["required_invalidations"],
        "reuse_policy": "source_and_compatible_assets_only", "voice_reuse_allowed": False,
        "quality_gates_weakened": False,
    }
    plan["decision_key"] = digest(plan)
    return plan
