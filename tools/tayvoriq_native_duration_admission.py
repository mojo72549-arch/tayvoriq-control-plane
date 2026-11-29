"""Private proposal preparation and immutable storage before a public claim.

Only an accepted independent COMPLETE observation can yield a compact candidate.
Provider responses stay in the private proposal; callers receive no new synthesis
or approval authority from this module. Existing claims are never mutated.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import re
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

import tayvoriq_native_duration_revision_v1 as policy
import tayvoriq_native_duration_revision_plan_v1 as compiler
import tayvoriq_native_voice_diagnostic_job as local
import tayvoriq_native_voice_corroboration_job as corroboration
import tayvoriq_native_voice_adjudication_job as adjudication

REPOSITORY = local.REPOSITORY
LIMIT = 1024 * 1024
digest, require = local.digest, local.require


def compact_candidates(packages):
    """Choose only explicitly allowed reductions, preserving hook/scope/method."""
    proposed = copy.deepcopy(packages)
    for platform, parent in packages.items():
        choices = compiler.allowed_scene_reductions(parent)
        for index in (3, 4, 5):
            proposed[platform]["scenes"][index]["spoken_chunk"] = min(choices[index], key=lambda text: (len(text), text))
        proposed[platform]["script"] = " ".join(row["spoken_chunk"] for row in proposed[platform]["scenes"])
        proposed[platform]["cta"] = proposed[platform]["scenes"][-1]["spoken_chunk"]
    return proposed


def collect_proposal(request, decision, terminal_proof, read_file):
    """Read the two exact accepted jobs and reverify the retained production failure."""
    from tayvoriq_contabo_terminal_failure import verify_terminal_failure
    if policy.CLAIM_FIELD in request or policy.CLAIM_FIELD + "_history" in request:
        return None
    job = local.build_job(decision)
    if job is None:
        return None
    verified = verify_terminal_failure(request, terminal_proof,
        controller=job["controller_run_id"], worker=job["worker_run_id"], attempt=job["worker_run_attempt"],
        claim_field="native_speech_completeness_repair")
    require(all(decision.get(k) == verified.get(k) for k in
        ("failure_evidence", "native_voice_diagnostic_binding", "implementation_sha")),
        "NATIVE_DURATION_TERMINAL_PROOF_CHANGED")
    accepted = read_file(local.queue_path(job))
    parent = read_file(local.result_path(job))
    if accepted is None or parent is None:
        return None
    require(accepted.get("document") == job, "NATIVE_DURATION_LOCAL_QUEUE_CHANGED")
    summary = local.summarize_result(job, parent["document"])
    if summary.get("status") != "COMPLETED" or summary.get("voice_completeness_state") != "UNVERIFIED":
        return None
    independent = corroboration.build_job(job, parent["document"])
    if independent is None:
        return None
    accepted = read_file(corroboration.queue_path(independent))
    result = read_file(corroboration.result_path(independent))
    if accepted is None or result is None:
        return None
    require(accepted.get("document") == independent, "NATIVE_DURATION_INDEPENDENT_QUEUE_CHANGED")
    observed = corroboration.summarize_result(independent, result["document"], request=request)
    if observed.get("status") != "COMPLETED":
        return None
    receipt = terminal_proof["files"]["self-heal/report.json"]["document"]["native_voice_failure"]
    proof = {"job": independent, "result": result["document"],
             "parent_diagnostic_result": parent["document"], "failure_receipt": receipt}
    if observed.get("voice_completeness_state") == "UNVERIFIED":
        final_job = adjudication.build_job(independent, result["document"], parent["document"], request=request)
        if final_job is None:
            return None
        accepted = read_file(adjudication.queue_path(final_job))
        final_result = read_file(adjudication.result_path(final_job))
        if accepted is None or final_result is None:
            return None
        require(accepted.get("document") == final_job, "NATIVE_DURATION_ADJUDICATION_QUEUE_CHANGED")
        final_observation = adjudication.summarize_result(final_job, final_result["document"], request=request,
            parent_diagnostic_result=parent["document"], parent_corroboration_result=result["document"])
        if (final_observation.get("status") != "COMPLETED"
                or final_observation.get("voice_completeness_state") != "COMPLETE"):
            return None
        proof = {"job": final_job, "result": final_result["document"], "parent_diagnostic_result": parent["document"],
                 "parent_corroboration_result": result["document"], "failure_receipt": receipt}
    elif observed.get("voice_completeness_state") != "COMPLETE":
        return None
    inputs = policy.verified_complete_inputs(request, proof)
    return policy.compile_proposal(request, proof, compact_candidates(inputs["parent_packages"]))


def _reference(reference):
    require(isinstance(reference, dict) and set(reference) == {"repository", "path", "payload_content_sha256"}
        and reference.get("repository") == REPOSITORY
        and re.fullmatch(r"run-status/contabo/native-duration-revision/[1-9][0-9]*\.json", str(reference.get("path")))
        and re.fullmatch(r"[a-f0-9]{64}", str(reference.get("payload_content_sha256"))),
        "NATIVE_DURATION_PROPOSAL_REFERENCE_INVALID")


def read_proposal(reference, read_file):
    _reference(reference)
    record = read_file(reference["path"])
    require(record is not None and isinstance(record.get("document"), dict)
        and set(record["document"]) == {"complete_proof", "revision_plan"}
        and digest(record["document"]) == reference["payload_content_sha256"],
        "NATIVE_DURATION_PROPOSAL_UNCONFIRMED")
    return record["document"]


def ensure_proposal(request, authority, proposal, read_file, create_file):
    """Create once and confirm bytes semantically, including a lost PUT response."""
    reference = authority["proposal_reference"]
    _reference(reference)
    checked = policy.build_proposal(request, proposal["complete_proof"], proposal["revision_plan"])
    require(checked == proposal and digest(proposal) == reference["payload_content_sha256"]
        and authority["complete_proof_content_sha256"] == digest(proposal["complete_proof"])
        and authority["compiled_plan_sha256"] == digest(proposal["revision_plan"]),
        "NATIVE_DURATION_PROPOSAL_CHANGED_BEFORE_CLAIM")
    require(len((json.dumps(proposal, ensure_ascii=False, indent=2) + "\n").encode()) < LIMIT,
        "NATIVE_DURATION_PROPOSAL_TRANSPORT_TOO_LARGE")
    existing = read_file(reference["path"])
    if existing is None:
        try:
            create_file(reference["path"], proposal)
        except OSError:
            # A conflict or lost acknowledgement is resolved only by a read of
            # this exact immutable path, never by overwriting its current SHA.
            pass
    confirmed = read_proposal(reference, read_file)
    require(confirmed == proposal, "NATIVE_DURATION_PROPOSAL_CONTENT_COLLISION")
    return dict(reference)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def client(token):
    """The existing private Contents credential is confined to one repository."""
    def call(path, payload=None):
        require(bool(token) and isinstance(path, str) and re.fullmatch(
            r"(?:\.automation/native-voice-(?:diagnostics|corroborations|adjudications)/[a-f0-9]{64}|"
            r"run-status/native-voice-(?:diagnostics|corroborations|adjudications)/[a-f0-9]{64}|"
            r"run-status/contabo/native-duration-revision/[1-9][0-9]*)\.json", path),
            "NATIVE_DURATION_PRIVATE_CONTENTS_SCOPE_INVALID")
        suffix = "?ref=main" if payload is None else ""
        request = Request("https://api.github.com/repos/" + REPOSITORY + "/contents/" + path + suffix,
            data=json.dumps(payload).encode() if payload is not None else None,
            method="PUT" if payload is not None else "GET", headers={"Authorization": "Bearer " + token,
                "Accept": "application/vnd.github+json", "User-Agent": "tayvoriq-native-duration-admission",
                "Content-Type": "application/json"})
        try:
            with build_opener(_NoRedirect()).open(request, timeout=20) as response:
                raw_response = response.read(2 * LIMIT + 1)
        except HTTPError as error:
            if error.code == 404 and payload is None:
                return None
            raise
        require(len(raw_response) <= 2 * LIMIT, "NATIVE_DURATION_CONTENTS_RESPONSE_TOO_LARGE")
        value = json.loads(raw_response)
        if payload is not None:
            return value
        require(value.get("encoding") == "base64" and value.get("type") == "file",
            "NATIVE_DURATION_CONTENTS_ENCODING_INVALID")
        raw = base64.b64decode("".join(value["content"].split()), validate=True)
        require(len(raw) < LIMIT and value.get("size") == len(raw)
            and value.get("sha") == hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest(),
            "NATIVE_DURATION_CONTENTS_HASH_MISMATCH")
        return {"document": json.loads(raw), "sha": value["sha"]}

    def create(path, proposal):
        require(re.fullmatch(r"run-status/contabo/native-duration-revision/[1-9][0-9]*\.json", path),
            "NATIVE_DURATION_PROPOSAL_WRITE_SCOPE_INVALID")
        raw = (json.dumps(proposal, ensure_ascii=False, indent=2) + "\n").encode()
        require(len(raw) < LIMIT, "NATIVE_DURATION_PROPOSAL_TRANSPORT_TOO_LARGE")
        return call(path, {"branch": "main", "message": "Preserve verified native duration proposal",
            "content": base64.b64encode(raw).decode()})
    return call, create
