"""Read a consumed continuation's failure without granting another production attempt."""
import base64
import binascii
import hashlib
import io
import json
import os
import re
import subprocess
import zipfile

from tayvoriq_contabo_handoff import STUDIO

LIMIT = 5 * 1024 * 1024
FILES = ("control-plane/production-manifest.json", "self-heal/report.json",
         "control-plane/contabo-result.json")
COMPLETENESS_FILES = ("control-plane/editorial-repair-plan.json", "control-plane/calibrated-native-delivery.json",
                      "control-plane/calibrated-native-bootstrap-continuation.json",
                      "control-plane/native-speech-completeness-repair.json")
DURATION_FILES = ("control-plane/native-duration-revision.json",
                  "control-plane/native-duration-revision-proposal.json")
WORKFLOW = ".github/workflows/tayvoriq-contabo-produce.yml"
CONTENTS_SCHEMA = "tayvoriq-contabo-terminal-failure-proof-v1"
NATIVE_UTTERANCE_RUNNER_SHA256 = "684229550f1db95ad33f6ed2fa868361d7b3b81f0d527b02b6d9acd565dc84b5"


class TerminalFailureError(ValueError):
    pass


def require(condition, code):
    if not condition:
        raise TerminalFailureError(code)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def native_utterance_status(report, request, *, controller, worker, attempt, implementation):
    """Optional ASR evidence never grants quality approval or rate recalibration."""
    from tayvoriq_calibrated_native_delivery_v1 import (
        LOCAL_CTA_MODEL, LOCAL_CTA_MODEL_REVISION, LOCAL_CTA_MODEL_HASHES,
        LOCAL_CTA_ASR_VERSION, LOCAL_CTA_DECODER,
    )
    try:
        native = report["native_voice_failure"]
        proof = native["utterance_completeness"]
        evidence = proof["evidence"]
        transcript = evidence["transcript"]
        bindings = {"request_id": request["request_id"], "controller_run_id": controller,
                    "worker_run_id": worker, "worker_run_attempt": attempt}
        hashes = {"raw_audio_sha256": native["files"]["voice_chatterbox_raw.wav"]["sha256"],
                  "input_sha256": native["files"]["voice_chatterbox_input.txt"]["sha256"],
                  **{key: native["editorial_checkpoint_contract"][key]
                     for key in ("script_sha256", "spoken_text_sha256", "source_context_sha256")}}
        verified = (proof.get("schema") == "tayvoriq-native-utterance-completeness-v1"
            and proof.get("diagnostic_only") is True and proof.get("quality_approved") is False
            and proof.get("quality_gates_weakened") is False and proof.get("rate_recalibration_allowed") is False
            and native.get("implementation_sha") == implementation
            and native.get("source_context_sha256") == request["source_context_sha256"]
            and proof.get("source_context_sha256") == request["source_context_sha256"]
            and all(str(row.get(key)) == str(value) for row in (native, proof) for key, value in bindings.items())
            and all(re.fullmatch(r"[a-f0-9]{64}", str(value)) and proof.get(key) == value
                    for key, value in hashes.items())
            and all(evidence.get(key) == hashes[key] for key in ("raw_audio_sha256", "input_sha256"))
            and evidence.get("schema") == "tayvoriq-native-raw-asr-v1"
            and isinstance(transcript, str) and bool(transcript.strip())
            and evidence.get("transcript_sha256") == hashlib.sha256(transcript.encode()).hexdigest()
            and evidence.get("offline") is True and evidence.get("audio_mutated") is False
            and evidence.get("expected_script_prompt_used") is False and evidence.get("provider_calls") == 0
            and evidence.get("asr_model") == LOCAL_CTA_MODEL
            and evidence.get("model_revision") == LOCAL_CTA_MODEL_REVISION
            and evidence.get("model_hashes") == LOCAL_CTA_MODEL_HASHES
            and evidence.get("faster_whisper_version") == LOCAL_CTA_ASR_VERSION
            and evidence.get("decoder") == LOCAL_CTA_DECODER
            and evidence.get("runner_sha256") == NATIVE_UTTERANCE_RUNNER_SHA256)
        coverage, missing = proof.get("word_coverage"), proof.get("missing_spans")
        if not (verified and type(coverage) in (int, float) and 0 <= coverage <= 1
                and isinstance(missing, list) and all(isinstance(span, str) for span in missing)):
            return "UNVERIFIED"
        if proof.get("status") == "INCOMPLETE" and coverage < 0.90 and any(
                len(re.findall(r"\w+", span)) >= 4 for span in missing):
            return "INCOMPLETE"
        if (proof.get("status") == "COMPLETE" and coverage >= 0.95 and not missing
                and proof.get("tail_present") is True and proof.get("source_claims", {}).get("passed") is True):
            return "COMPLETE"
    except (KeyError, TypeError, AttributeError, ValueError):
        pass
    return "UNVERIFIED"


def read_terminal_failure(worker, token, *, controller=None):
    """Prefer the private worker's verified Contents proof over cross-repository Actions reads."""
    def api(path, stage):
        try:
            payload = subprocess.check_output(["gh", "api", f"repos/{STUDIO}{path}"],
                env={**os.environ, "GH_TOKEN": token}, timeout=20, stderr=subprocess.PIPE)
        except subprocess.CalledProcessError as error:
            # Only retain the HTTP status; stderr can contain signed URLs or
            # sensitive authentication context and must never reach state/logs.
            stderr = error.stderr.decode("utf-8", "replace") if isinstance(error.stderr, bytes) else str(error.stderr or "")
            status = re.search(r"\bHTTP\s+(\d{3})\b", stderr)
            suffix = "HTTP_" + status[1] if status else "COMMAND_FAILED"
            raise TerminalFailureError(f"TERMINAL_DIAGNOSTIC_{stage}_{suffix}") from None
        except subprocess.TimeoutExpired:
            raise TerminalFailureError(f"TERMINAL_DIAGNOSTIC_{stage}_TIMEOUT") from None
        except OSError:
            raise TerminalFailureError(f"TERMINAL_DIAGNOSTIC_{stage}_COMMAND_UNAVAILABLE") from None
        require(len(payload) <= LIMIT, "TERMINAL_DIAGNOSTIC_RESPONSE_TOO_LARGE")
        return payload

    def json_api(path, stage):
        try:
            value = json.loads(api(path, stage))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise TerminalFailureError(f"TERMINAL_DIAGNOSTIC_{stage}_INVALID_JSON") from None
        require(isinstance(value, dict), f"TERMINAL_DIAGNOSTIC_{stage}_NOT_OBJECT")
        return value

    if controller is not None:
        require(type(controller) is int and controller > 0, "TERMINAL_DIAGNOSTIC_CONTROLLER_INVALID")
        try:
            response = json_api(f"/contents/run-status/contabo/terminal-failure/{controller}.json?ref=main", "CONTENTS")
        except TerminalFailureError as error:
            if str(error) != "TERMINAL_DIAGNOSTIC_CONTENTS_HTTP_404":
                raise
        else:
            try:
                raw = base64.b64decode("".join(response["content"].split()), validate=True)
                evidence = json.loads(raw)
            except (KeyError, TypeError, AttributeError, binascii.Error, UnicodeDecodeError, json.JSONDecodeError):
                raise TerminalFailureError("TERMINAL_DIAGNOSTIC_CONTENTS_INVALID_JSON") from None
            require(isinstance(evidence, dict) and evidence.get("schema") == CONTENTS_SCHEMA
                    and evidence.get("proof_source") == "verified-diagnostic-artifact"
                    and evidence.get("quality_gates_weakened") is False
                    and evidence.get("controller_run_id") == controller and evidence.get("worker_run_id") == worker,
                    "TERMINAL_DIAGNOSTIC_CONTENTS_BINDING_MISMATCH")
            # verify_terminal_failure checks these exact documents and the full
            # current request/claim before any fact is exposed as verified.
            return evidence

    run = json_api(f"/actions/runs/{worker}", "WORKER")
    require(run.get("id") == worker and run.get("status") == "completed"
            and run.get("conclusion") == "failure" and run.get("head_branch") == "main"
            and str(run.get("path", "")).split("@")[0] == WORKFLOW
            and type(run.get("run_attempt")) is int and run["run_attempt"] > 0,
            "TERMINAL_DIAGNOSTIC_WORKER_UNVERIFIED")
    expected = f"tayvoriq-x-diagnostics-{worker}-attempt-{run['run_attempt']}"
    artifacts = json_api(f"/actions/runs/{worker}/artifacts?name={expected}", "ARTIFACT_LIST").get("artifacts")
    require(isinstance(artifacts, list), "TERMINAL_DIAGNOSTIC_ARTIFACT_LIST_INVALID")
    matches = [a for a in artifacts if a.get("name") == expected and a.get("expired") is False
               and (a.get("workflow_run") or {}).get("id") == worker
               and 0 < a.get("size_in_bytes", 0) <= LIMIT]
    require(len(matches) == 1, "TERMINAL_DIAGNOSTIC_ARTIFACT_UNAVAILABLE_OR_AMBIGUOUS")
    artifact = matches[0]
    payload = api(f"/actions/artifacts/{int(artifact['id'])}/zip", "ARCHIVE")
    require(artifact.get("digest") == "sha256:" + hashlib.sha256(payload).hexdigest(),
            "TERMINAL_DIAGNOSTIC_ARTIFACT_DIGEST_MISMATCH")
    records = {}
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        names = list(FILES)
        for name in names:
            entries = [entry for entry in archive.infolist() if entry.filename == name]
            require(len(entries) == 1 and entries[0].file_size <= LIMIT,
                    "TERMINAL_DIAGNOSTIC_FILE_MISSING_OR_INVALID")
            raw = archive.read(entries[0])
            value = json.loads(raw)
            require(isinstance(value, dict), "TERMINAL_DIAGNOSTIC_FILE_NOT_OBJECT")
            records[name] = {"document": value, "file_sha256": hashlib.sha256(raw).hexdigest(),
                             "content_sha256": digest(value)}
            if (name == "self-heal/report.json"
                    and value.get("native_duration_revision_kind") == "NATIVE_DURATION_REVISION"):
                names.extend(COMPLETENESS_FILES + DURATION_FILES)
            elif (name == "self-heal/report.json"
                    and value.get("native_completeness_repair_kind") == "NATIVE_SPEECH_COMPLETENESS_REPAIR"):
                names.extend(COMPLETENESS_FILES)
    return {"worker": {key: run[key] for key in
            ("id", "status", "conclusion", "head_branch", "path", "run_attempt", "updated_at")},
            "artifact_id": artifact["id"], "artifact_digest": artifact["digest"], "files": records}


def terminal_evidence_from_rate_measurement(proof):
    """Adapt a separately verified rate proof's unchanged original failure documents."""
    execution = proof["failed_execution"]
    return {"worker": {"id": execution["worker_run_id"],
            "run_attempt": execution["worker_run_attempt"], "status": execution["worker_status"],
            "conclusion": execution["worker_conclusion"], "head_branch": execution["worker_head_branch"],
            "path": execution["worker_workflow"], "updated_at": execution["stopped_at"]},
            "artifact_id": execution["artifact_id"], "artifact_digest": execution["artifact_digest"],
            "files": {name: execution["files"][name] for name in FILES}}


def verify_terminal_failure(request, evidence, *, controller, worker, attempt,
                            claim_field="editorial_cpu_recovery"):
    """Return diagnostic facts only; the consumed retry token stays consumed."""
    require(isinstance(evidence, dict), "TERMINAL_DIAGNOSTIC_EVIDENCE_MISSING")
    run = evidence.get("worker") or {}
    require(run.get("id") == worker and run.get("run_attempt") == attempt
            and run.get("status") == "completed" and run.get("conclusion") == "failure"
            and run.get("head_branch") == "main" and str(run.get("path", "")).split("@")[0] == WORKFLOW,
            "TERMINAL_DIAGNOSTIC_WORKER_BINDING_MISMATCH")
    require(type(evidence.get("artifact_id")) is int and evidence["artifact_id"] > 0
            and re.fullmatch(r"sha256:[a-f0-9]{64}", str(evidence.get("artifact_digest") or "")),
            "TERMINAL_DIAGNOSTIC_ARTIFACT_UNBOUND")
    records = evidence.get("files") or {}
    duration_revision = claim_field == "native_duration_revision"
    expected_files = (FILES + COMPLETENESS_FILES + DURATION_FILES if duration_revision else
                      FILES + COMPLETENESS_FILES if claim_field == "native_speech_completeness_repair" else FILES)
    require(set(records) == set(expected_files), "TERMINAL_DIAGNOSTIC_DOCUMENTS_MISSING")
    for row in records.values():
        require(isinstance(row.get("document"), dict)
                and row.get("content_sha256") == digest(row["document"])
                and re.fullmatch(r"[a-f0-9]{64}", str(row.get("file_sha256") or "")),
                "TERMINAL_DIAGNOSTIC_DOCUMENT_HASH_MISMATCH")
    manifest, report, result = (records[name]["document"] for name in FILES)
    if "schema" in evidence:
        require(evidence.get("schema") == CONTENTS_SCHEMA
                and evidence.get("proof_source") == "verified-diagnostic-artifact"
                and evidence.get("quality_gates_weakened") is False
                and evidence.get("controller_run_id") == controller and evidence.get("worker_run_id") == worker
                and evidence.get("run_attempt") == attempt
                and evidence.get("request_id") == request["request_id"]
                and evidence.get("source_context_sha256") == request["source_context_sha256"]
                and evidence.get("implementation_sha") == manifest.get("implementation_sha"),
                "TERMINAL_DIAGNOSTIC_CONTENTS_BINDING_MISMATCH")
    require(claim_field in {"editorial_cpu_recovery", "calibrated_native_delivery",
                            "calibrated_native_bootstrap_continuation", "native_speech_completeness_repair",
                            "native_duration_revision"},
            "TERMINAL_DIAGNOSTIC_CLAIM_KIND_INVALID")
    bootstrap = claim_field == "calibrated_native_bootstrap_continuation"
    completeness = claim_field == "native_speech_completeness_repair"
    bootstrap_fields = ("bootstrap_continuation_kind", "bootstrap_decision_key",
                        "bootstrap_continuation_content_sha256", "parent_calibrated_delivery_content_sha256")
    if duration_revision:
        from tayvoriq_native_duration_revision_v1 import (
            KIND as DURATION_KIND, PRESERVED_FIELDS, NativeDurationRevisionError, verify_runtime_revision)
        repair = request[claim_field]
        expected_documents = (request["editorial_recovery"], request["calibrated_native_delivery"],
            request["calibrated_native_bootstrap_continuation"], request["native_speech_completeness_repair"], repair)
        require(all(records[name]["document"] == value
            for name, value in zip(COMPLETENESS_FILES + DURATION_FILES[:1], expected_documents)),
            "TERMINAL_DIAGNOSTIC_DURATION_ARCHIVED_CLAIMS_CHANGED")
        require(attempt == 1 and all(digest(request[name]) == repair.get("preserved_claims_sha256", {}).get(name)
            for name in PRESERVED_FIELDS), "TERMINAL_DIAGNOSTIC_DURATION_PARENTS_CHANGED")
        try:
            verified = verify_runtime_revision(request["editorial_recovery"], request["calibrated_native_delivery"],
                request["calibrated_native_bootstrap_continuation"], request["native_speech_completeness_repair"], repair,
                controller=controller, worker=worker, implementation=manifest.get("implementation_sha"),
                reusable_workflow_pin=repair.get("reusable_workflow_pin"),
                proposal=records[DURATION_FILES[1]]["document"])
        except NativeDurationRevisionError:
            raise TerminalFailureError("TERMINAL_DIAGNOSTIC_DURATION_EXECUTION_MISMATCH") from None
        claim = verified["projected_delivery"]
        require(all(report.get(key) == value for key, value in verified["repair_binding"].items()),
            "TERMINAL_DIAGNOSTIC_DURATION_REPORT_BINDING_MISMATCH")
        # New report fields bind this new execution. Optional old provenance
        # must still identify the historical claim, never the current worker.
        historical = request["calibrated_native_delivery"]
        prior = request["native_speech_completeness_repair"]
        for key, value in {"calibrated_delivery_kind": historical["repair_kind"],
            "calibrated_delivery_decision_key": historical["decision_key"],
            "calibrated_delivery_content_sha256": digest(historical),
            "native_completeness_repair_kind": prior["repair_kind"],
            "native_completeness_decision_key": prior["decision_key"],
            "native_completeness_repair_content_sha256": digest(prior)}.items():
            require(key not in report or report[key] == value, "TERMINAL_DIAGNOSTIC_DURATION_HISTORY_REBOUND")
    elif completeness:
        from tayvoriq_native_completeness_repair_v1 import (
            KIND as COMPLETENESS_KIND, PRESERVED_FIELDS, NativeCompletenessError, verify_runtime_completeness)
        repair = request[claim_field]
        expected_documents = (request["editorial_recovery"], request["calibrated_native_delivery"],
                              request["calibrated_native_bootstrap_continuation"], repair)
        require(all(records[name]["document"] == value for name, value in zip(COMPLETENESS_FILES, expected_documents)),
                "TERMINAL_DIAGNOSTIC_COMPLETENESS_ARCHIVED_CLAIMS_CHANGED")
        require(attempt == 1 and all(digest(request[name]) == repair.get("preserved_claims_content_sha256", {}).get(name)
                    for name in PRESERVED_FIELDS), "TERMINAL_DIAGNOSTIC_COMPLETENESS_PARENTS_CHANGED")
        try:
            verified = verify_runtime_completeness(request["editorial_recovery"], request["calibrated_native_delivery"], repair,
                controller=controller, worker=worker, implementation=manifest.get("implementation_sha"),
                reusable_workflow_pin=repair.get("reusable_workflow_pin"),
                bootstrap_continuation=request["calibrated_native_bootstrap_continuation"])
        except NativeCompletenessError:
            raise TerminalFailureError("TERMINAL_DIAGNOSTIC_COMPLETENESS_EXECUTION_MISMATCH") from None
        claim = verified["projected_delivery"]
        require(all(report.get(key) == value for key, value in verified["repair_binding"].items()),
                "TERMINAL_DIAGNOSTIC_COMPLETENESS_REPORT_BINDING_MISMATCH")
        # Historical fields may be retained as provenance, never rebound to the
        # new execution or used to imply an older generation slot reopened.
        historical = request["calibrated_native_delivery"]
        for key, value in {"calibrated_delivery_kind": historical["repair_kind"],
                           "calibrated_delivery_decision_key": historical["decision_key"],
                           "calibrated_delivery_content_sha256": digest(historical)}.items():
            require(key not in report or report[key] == value, "TERMINAL_DIAGNOSTIC_COMPLETENESS_HISTORY_REBOUND")
    elif bootstrap:
        from tayvoriq_calibrated_bootstrap_continuation_v1 import (
            KIND as BOOTSTRAP_KIND, PRESERVED_FIELDS, BootstrapContinuationError, project_bootstrap_delivery,
        )
        child = request[claim_field]
        parent = request["calibrated_native_delivery"]
        require(all(digest(request[name]) == child.get("preserved_claims_content_sha256", {}).get(name)
                    for name in PRESERVED_FIELDS), "TERMINAL_DIAGNOSTIC_BOOTSTRAP_PARENT_CLAIMS_CHANGED")
        try:
            claim = project_bootstrap_delivery(request["editorial_recovery"], parent, child,
                controller=controller, worker=worker, worker_attempt=attempt,
                implementation=manifest.get("implementation_sha"),
                reusable_workflow_pin=child.get("reusable_workflow_pin"))
        except BootstrapContinuationError:
            raise TerminalFailureError("TERMINAL_DIAGNOSTIC_BOOTSTRAP_EXECUTION_BINDING_MISMATCH") from None
        require(report.get("bootstrap_continuation_kind") == BOOTSTRAP_KIND
                and report.get("bootstrap_decision_key") == child.get("decision_key")
                and report.get("bootstrap_continuation_content_sha256") == digest(child)
                and report.get("parent_calibrated_delivery_content_sha256") == digest(parent),
                "TERMINAL_DIAGNOSTIC_BOOTSTRAP_REPORT_BINDING_MISMATCH")
    else:
        claim = request[claim_field]
        require(not any(field in report for field in bootstrap_fields),
                "TERMINAL_DIAGNOSTIC_REPORT_BINDING_MISMATCH")
    require(claim.get("controller_run_id") == controller and claim.get("worker_run_id") == worker
            and claim.get("state") == "DISPATCHED"
            and manifest.get("source_request_id") == request["request_id"]
            and str(manifest.get("run_id")) == str(controller)
            and str(manifest.get("execution_run_id")) == str(worker)
            and str(manifest.get("run_attempt")) == str(attempt)
            and manifest.get("implementation_sha") == claim.get("next_implementation_sha")
            and manifest.get("implementation_ref") == claim.get("next_implementation_sha")
            and manifest.get("execution_backend") == "contabo_private_runner"
            and manifest.get("implementation_binding") == "production-green-immutable-sha"
            and manifest.get("autocodefix_overlay_applied") is False,
            "TERMINAL_DIAGNOSTIC_MANIFEST_BINDING_MISMATCH")
    calibrated = claim_field in {"calibrated_native_delivery", "calibrated_native_bootstrap_continuation"}
    kind_field = "native_duration_revision_kind" if duration_revision else "native_completeness_repair_kind" if completeness else "calibrated_delivery_kind" if calibrated else "technical_repair_kind"
    decision_field = "native_duration_revision_decision_key" if duration_revision else "native_completeness_decision_key" if completeness else "calibrated_delivery_decision_key" if calibrated else "technical_decision_key"
    content_field = "native_duration_revision_execution_content_sha256" if duration_revision else "native_completeness_execution_content_sha256" if completeness else "calibrated_delivery_content_sha256" if calibrated else "technical_continuation_content_sha256"
    expected_kind = DURATION_KIND if duration_revision else COMPLETENESS_KIND if completeness else "CALIBRATED_NATIVE_EDITORIAL_DELIVERY" if calibrated else "EDITORIAL_CPU_TECHNICAL_CONTINUATION"
    opposite_fields = (("technical_repair_kind", "technical_decision_key", "technical_continuation_content_sha256")
                       if calibrated or completeness or duration_revision else ("calibrated_delivery_kind", "calibrated_delivery_decision_key",
                                                          "calibrated_delivery_content_sha256"))
    require(claim.get("repair_kind") == expected_kind
            and report.get("schema_version") == 2 and report.get("state") == "PUBLISHABLE_OUTPUT_RETRY_REQUIRED"
            and not any(field in report for field in opposite_fields)
            and report.get("repair_kind") == (expected_kind if calibrated or completeness or duration_revision else "EDITORIAL_CHECKPOINT_REPAIR")
            and report.get("request_id") == request["request_id"]
            and str(report.get("run_id")) == str(controller)
            and report.get("execution_controller_run_id") == controller
            and report.get("execution_worker_run_id") == worker
            and report.get("execution_worker_run_attempt") == attempt
            and report.get(kind_field) == expected_kind
            and report.get(decision_field) == claim.get("decision_key")
            and report.get(content_field) == digest(claim)
            and report.get("original_plan_content_sha256") == (repair.get("original_plan_content_sha256")
                if duration_revision else claim.get("original_plan_content_sha256"))
            and report.get("original_checkpoint_preserved") is True,
            "TERMINAL_DIAGNOSTIC_REPORT_BINDING_MISMATCH")
    if calibrated or completeness or duration_revision:
        original = request.get("editorial_recovery") or {}
        require(report.get("repair_kind") == expected_kind
                and report.get("original_plan_content_sha256") == digest(original)
                and report.get("original_decision_key") == original.get("decision_key"),
                "TERMINAL_DIAGNOSTIC_ORIGINAL_PLAN_BINDING_MISMATCH")
    require(result.get("schema") == "tayvoriq-contabo-result-v1"
            and result.get("request_id") == request["request_id"] and result.get("run_id") == controller
            and result.get("run_attempt") == attempt and result.get("quality_passed") is False
            and all(row.get("source_context_sha256") == request["source_context_sha256"]
                    and row.get("quality_gates_weakened") is False for row in (manifest, report, result)),
            "TERMINAL_DIAGNOSTIC_RESULT_BINDING_MISMATCH")
    reason = report.get("reason")
    require(isinstance(reason, str) and 0 < len(reason) <= 1000 and "\n" not in reason and "\r" not in reason,
            "TERMINAL_DIAGNOSTIC_REASON_INVALID")
    # Runtime exception text can contain credentials, signed URLs or provider
    # output. Keep it in the authenticated private proof; public state gets a
    # fixed code and a correlation hash unless the full known grammar is safe.
    failure = {"failure_reason": "TERMINAL_CONTINUATION_FAILED:details_retained_in_private_evidence",
               "failure_code": "TERMINAL_CONTINUATION_FAILED",
               "failure_reason_sha256": hashlib.sha256(reason.encode()).hexdigest(),
               "diagnostic_state": "VERIFIED", "stopped_at": run.get("updated_at"),
               "implementation_sha": manifest["implementation_sha"], "artifact_id": evidence["artifact_id"],
               "failure_evidence": {"artifact_id": evidence["artifact_id"],
                   "artifact_digest": evidence["artifact_digest"], "worker_run_id": worker,
                   "worker_run_attempt": attempt, "file_sha256": {
                       name: row["file_sha256"] for name, row in records.items()}},
               "decision_required": "VERIFY_TARGETED_FIX_FOR_NEW_CONTINUATION_FAILURE"}
    number = r"([0-9]+(?:\.[0-9]+)?)"
    duration = re.fullmatch(r"NATIVE_DURATION_OUTSIDE_TARGET:raw_voice:" + number
                            + r":expected=" + number + r"\.\." + number, reason)
    if duration:
        measured, minimum, maximum = map(float, duration.groups())
        require(0 < minimum < maximum < 3600 and 0 < measured < 3600
                and not minimum <= measured <= maximum, "TERMINAL_DIAGNOSTIC_DURATION_INVALID")
        failure.update(failure_reason=reason, failure_code="NATIVE_DURATION_OUTSIDE_TARGET",
                       voice_duration_seconds=measured, minimum_voice_duration_seconds=minimum,
                       maximum_voice_duration_seconds=maximum,
                       decision_required="VERIFY_SOURCE_BOUND_UTTERANCE_BEFORE_DURATION_FIX",
                       rate_recalibration_allowed=False,
                       voice_completeness_state=native_utterance_status(report, request,
                           controller=controller, worker=worker, attempt=attempt,
                           implementation=manifest["implementation_sha"]))
        if failure["voice_completeness_state"] == "INCOMPLETE":
            failure.update(voice_failure_classification="NATIVE_UTTERANCE_INCOMPLETE",
                           decision_required="VERIFY_SOURCE_BOUND_UTTERANCE_REPAIR")
        elif failure["voice_completeness_state"] == "UNVERIFIED":
            from tayvoriq_native_voice_diagnostic_job import project_environment_failure
            failure.update(project_environment_failure(report, request, controller=controller, worker=worker,
                attempt=attempt, implementation=manifest["implementation_sha"], artifact=evidence["artifact_id"],
                artifact_digest=evidence["artifact_digest"]))
    failure["failure_signature"] = digest([controller, worker, attempt, evidence["artifact_digest"], reason])
    return failure
