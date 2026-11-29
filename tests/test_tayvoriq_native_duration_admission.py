"""Synthetic COMPLETE controls exercise the real admission and private store.

No independent production transcript or provider response is stored in fixtures.
"""
import copy
import json
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import tayvoriq_native_duration_admission as admission
import tayvoriq_native_duration_revision_v1 as policy
import tayvoriq_native_completeness_repair_v1 as prior_policy
import tayvoriq_native_voice_diagnostic_job as local
import tayvoriq_native_voice_corroboration_job as independent
import tayvoriq_contabo_recovery_decision as routing
import tayvoriq_contabo_terminal_failure as terminal
from test_tayvoriq_native_voice_diagnostic_job import case as local_case, result, route, store
from test_tayvoriq_native_voice_corroboration_job import corroborated


def fixture():
    args, evidence, report = local_case()
    request = args[1]
    prior = request[prior_policy.CLAIM_FIELD]
    package = request["calibrated_native_delivery"]["calibrated_compiled_plan"]["variants"]["youtube_shorts"]["text_package"]
    execution = prior_policy.verify_runtime_completeness(request["editorial_recovery"],
        request["calibrated_native_delivery"], prior, controller=prior["controller_run_id"],
        worker=prior["worker_run_id"], implementation=prior["next_implementation_sha"],
        reusable_workflow_pin=prior["reusable_workflow_pin"],
        bootstrap_continuation=request["calibrated_native_bootstrap_continuation"])["projected_delivery"]
    block = prior_policy.package_block_plan(package)
    native = report["native_voice_failure"]
    native["files"]["voice_chatterbox_input.txt"]["sha256"] = block["input_file_sha256"]
    native["utterance_completeness"]["input_sha256"] = block["input_file_sha256"]
    native["error"]["code"] = "NATIVE_DURATION_OUTSIDE_TARGET"
    native.update(platform="youtube_shorts", editorial_checkpoint_contract=package["editorial_checkpoint_contract"],
        native_completeness_repair_content_sha256=policy.digest(prior),
        native_completeness_execution_content_sha256=policy.digest(execution),
        raw_audio={"measured_seconds": 43.48, "frames": 1043520, "sample_rate": 24000, "channels": 1, "sample_width_bytes": 2},
        duration_contract=package["editorial_duration_contract"], generator_report={
            "provider": "chatterbox_multilingual", "passed": True, "model_version": policy.VOICE_PROFILE["model_version"],
            "requested_model_version": policy.VOICE_PROFILE["model_version"], "model_version_fallback": False,
            "language_id": policy.VOICE_PROFILE["language_id"], "cfg_weight": policy.VOICE_PROFILE["cfg_weight"],
            "exaggeration": policy.VOICE_PROFILE["exaggeration"], "reference_audio_used": True, "chunk_count": 3,
            "chunks": [row["text"] for row in block["chunks"]], "sample_rate": 24000, "duration_seconds": 43.48})
    repair = route(args, evidence)
    job = local.build_job(repair)
    checked = result(job, status="COMPLETED")
    checked["utterance_completeness"].update(status="UNVERIFIED", word_coverage=.9375,
        missing_spans=["synthetic unresolved transcription"], source_claims={"passed": False})
    checked["utterance_completeness"]["evidence"].update(audio_duration_seconds=43.48,
        segments=[{"text": checked["utterance_completeness"]["evidence"]["transcript"], "start": 0, "end": 43.0}])
    checked["raw_audio"] = {"duration_seconds": 43.48, "frames": 1043520, "sample_rate": 24000, "channels": 1}
    second = independent.build_job(job, checked)
    complete = corroborated(second, package)
    complete["transcript_evidence"]["raw_provider_response"]["synthetic_test_fixture_only"] = True
    complete["transcript_evidence"]["raw_provider_response_sha256"] = policy.digest(complete["transcript_evidence"]["raw_provider_response"])
    docs, writes, read, create = store()
    for path, value in ((local.queue_path(job), job), (local.result_path(job), checked),
                        (independent.queue_path(second), second), (independent.result_path(second), complete)):
        docs[path] = {"document": value, "sha": "f" * 40}
    green = args[3]
    green.update(implementation_sha="b" * 40, verification_policy_version=policy.POLICY_VERSION,
        native_duration_revision_verified=True, native_duration_revision_contract_hashes=policy.revision_contract_hashes(),
        native_duration_revision_voice_profile=policy.VOICE_PROFILE,
        native_duration_revision_budget=policy.RUNTIME_BUDGET_CONTRACT,
        native_duration_revision_caller_guard_verified=True, native_duration_revision_caller_file_sha256="c" * 64)
    contract = {"schema": policy.WORKER_SCHEMA, "reusable_workflow_pin": "d" * 40,
        "workflow_file_sha256": "c" * 64, "implementation_export_verified": True, "duration_revision_cli_verified": True}
    return args, evidence, repair, docs, writes, read, create, contract


def classify(args, evidence, read, contract):
    forbidden = Mock(side_effect=AssertionError("No historical admission or generation"))
    value = routing.contabo_decision(*args, diagnostics=forbidden,
        terminal_failure_lookup=lambda _: evidence,
        duration_revision_lookup=lambda decision, proof: admission.collect_proposal(args[1], decision, proof, read),
        duration_revision_worker_contract=lambda: contract)
    forbidden.assert_not_called()
    return value


def test_complete_only_admits_append_only_authority_without_private_transcript():
    args, evidence, repair, docs, writes, read, create, contract = fixture()
    before = copy.deepcopy((args, evidence, docs))
    proposal = admission.collect_proposal(args[1], repair, evidence, read)
    value = classify(args, evidence, read, contract)
    assert value["state"] == "RETRY_ELIGIBLE" and value["repair_kind"] == policy.KIND
    authority = value["native_duration_revision_plan"]
    assert authority["preserved_claims_sha256"] == {k: policy.digest(args[1][k]) for k in policy.PRESERVED_FIELDS}
    assert authority["proposal_reference"]["payload_content_sha256"] == policy.digest(proposal)
    assert authority["planned_duration_revisions"] == 1 and authority["new_native_take_limit_by_platform"] == {"tiktok": 1, "youtube_shorts": 1}
    for banned in ("complete_proof", "revision_plan", "raw_provider_response", "transcript"):
        assert ('"' + banned + '"') not in json.dumps(value)
    assert (args, evidence, docs) == before and not writes
    for row in proposal["revision_plan"]["variants"].values():
        assert len(prior_policy.sentence_blocks(row["text_package"]["editorial_spoken_text"])) == 3


def test_duration_operator_event_uses_verified_completeness_time_until_confirmed_dispatch():
    from tayvoriq_lifecycle_controller_v1 import decide
    from tayvoriq_contabo_operator_event import build_event
    args, evidence, repair, docs, _, read, _, contract = fixture()
    result_path = next(path for path in docs if path.startswith("run-status/native-voice-corroborations/"))
    docs[result_path]["document"]["completed_at"] = "2026-11-29T06:06:20+00:00"
    decision = classify(args, evidence, read, contract)
    assert decision["state"] == "RETRY_ELIGIBLE"
    state = decide(*args[:3], contabo=decision)
    event = build_event(state)
    assert state["action"] == "CONTABO_QUALITY_RECOVERY" and state["dispatch_verified"] is False
    assert event["happened_at"] == "2026-11-29T06:06:20+00:00" and event["stopped_at"] == repair["stopped_at"]
    assert "executor_run_id" not in event and "kein Reparaturjob" in event["next"]
    state.update(dispatch_verified=True, executor_run_id=99001, last_dispatch={"checked_at": "2026-11-29T08:15:00+00:00"})
    confirmed = build_event(state)
    assert confirmed["state"] == "RECOVERY_DISPATCHED" and confirmed["executor_run_id"] == 99001
    assert confirmed["happened_at"] == "2026-11-29T08:15:00+00:00"


@pytest.mark.parametrize("fault", ["missing_queue", "missing_result", "pending_result", "unverified", "forged_complete",
    "foreign_result", "changed_small", "changed_terminal", "changed_input", "green", "caller", "spent", "history"])
def test_unverified_binding_missing_evidence_or_spent_budget_cannot_admit(fault):
    args, evidence, repair, docs, writes, read, create, contract = fixture()
    path = next(p for p in docs if p.startswith("run-status/native-voice-corroborations/"))
    checked = docs[path]["document"]
    if fault == "missing_queue": docs.pop(path.replace("run-status/", ".automation/"))
    elif fault == "missing_result": docs.pop(path)
    elif fault == "pending_result": checked["status"] = "RUNNING"
    elif fault in {"unverified", "forged_complete"}:
        job = docs[path.replace("run-status/", ".automation/")]["document"]
        package = args[1]["calibrated_native_delivery"]["calibrated_compiled_plan"]["variants"]["youtube_shorts"]["text_package"]
        docs[path]["document"] = corroborated(job, package, text=package["script"].replace("Ausstattung", "Hausstattung"))
        if fault == "forged_complete": docs[path]["document"]["utterance_completeness"]["status"] = "COMPLETE"
    elif fault == "foreign_result": checked["worker_run_id"] += 1
    elif fault == "changed_small":
        small = next(p for p in docs if p.startswith("run-status/native-voice-diagnostics/"))
        docs[small]["document"]["checked_at"] = "changed"
    elif fault == "changed_terminal": evidence["artifact_digest"] = "sha256:" + "f" * 64
    elif fault == "changed_input": checked["transcript_evidence"]["input_sha256"] = "f" * 64
    elif fault == "green": args[3]["native_duration_revision_verified"] = False
    elif fault == "caller": contract["duration_revision_cli_verified"] = False
    elif fault == "spent": args[1][policy.CLAIM_FIELD] = {"state": "DISPATCHED", "controller_run_id": 7777}
    else: args[1][policy.CLAIM_FIELD + "_history"] = []
    value = classify(args, evidence, read, contract)
    assert value["state"] != "RETRY_ELIGIBLE" and "native_duration_revision_plan" not in value
    assert not writes


def test_private_proposal_confirmation_survives_lost_ack_and_cannot_overwrite():
    args, evidence, repair, docs, writes, read, create, contract = fixture()
    proposal = admission.collect_proposal(args[1], repair, evidence, read)
    authority = classify(args, evidence, read, contract)["native_duration_revision_plan"]
    def lost_ack(path, payload):
        create(path, payload)
        raise OSError("connection lost after immutable commit")
    reference = admission.ensure_proposal(args[1], authority, proposal, read, lost_ack)
    assert admission.ensure_proposal(args[1], authority, proposal, read, create) == reference
    assert len(writes) == 1
    docs[reference["path"]]["document"]["revision_plan"]["decision_key"] = "0" * 64
    with pytest.raises(ValueError, match="PROPOSAL_UNCONFIRMED"):
        admission.ensure_proposal(args[1], authority, proposal, read, create)
    assert len(writes) == 1


def test_unconfirmed_or_foreign_proposal_never_grants_public_claim():
    args, evidence, repair, docs, writes, read, create, contract = fixture()
    proposal = admission.collect_proposal(args[1], repair, evidence, read)
    authority = classify(args, evidence, read, contract)["native_duration_revision_plan"]
    with pytest.raises(ValueError, match="PROPOSAL_UNCONFIRMED"):
        admission.ensure_proposal(args[1], authority, proposal, read, Mock())
    proposal["complete_proof"]["result"]["quality_approved"] = True
    with pytest.raises(ValueError):
        admission.ensure_proposal(args[1], authority, proposal, read, create)
    assert not writes


@pytest.mark.parametrize("case", ["complete", "orthography", "lexical", "missing_queue", "changed_parent", "model"])
def test_independent_final_adjudication_is_reverified_before_duration_admission(case):
    from test_native_voice_adjudication_job import completed
    import tayvoriq_native_voice_adjudication_job as adjudication
    args, evidence, repair, docs, writes, read, create, contract = fixture()
    request = args[1]
    groq_path = next(path for path in docs if path.startswith("run-status/native-voice-corroborations/"))
    parent_job = docs[groq_path.replace("run-status/", ".automation/")]["document"]
    package = request["calibrated_native_delivery"]["calibrated_compiled_plan"]["variants"]["youtube_shorts"]["text_package"]
    parent_result = corroborated(parent_job, package, text=package["editorial_spoken_text"].replace("Ausstattung", "Hausstattung"))
    docs[groq_path]["document"] = parent_result
    small = docs[local.result_path(independent.original_job(parent_job))]["document"]
    job = adjudication.build_job(parent_job, parent_result, small, request=request)
    transcript = package["editorial_spoken_text"]
    if case == "orthography": transcript = transcript.replace("Nettokaltmiete", "Netto-Kaltmiete")
    if case == "lexical": transcript = transcript.replace("Ausstattung", "Hausstattung")
    value = completed(job, package, text=transcript)
    docs[adjudication.queue_path(job)] = {"document": job, "sha": "c" * 40}
    docs[adjudication.result_path(job)] = {"document": value, "sha": "d" * 40}
    if case == "missing_queue": docs.pop(adjudication.queue_path(job))
    if case == "changed_parent": parent_result["checked_at"] = "changed"
    if case == "model": value["transcript_evidence"]["resolved_model"] = "another"
    decision = classify(args, evidence, read, contract)
    if case not in {"complete", "orthography"}:
        assert decision["state"] != "RETRY_ELIGIBLE" and "native_duration_revision_plan" not in decision
        assert not writes
        return
    assert decision["state"] == "RETRY_ELIGIBLE"
    authority = decision["native_duration_revision_plan"]
    assert authority["verified_complete_summary"]["verification_operation"] == "retained-native-gemini-v1"
    assert authority["verified_complete_summary"]["asr_model"] == "gemini-3.8-flash"
    proposal = admission.collect_proposal(request, repair, evidence, read)
    assert set(proposal["complete_proof"]) == {"job", "result", "parent_diagnostic_result", "parent_corroboration_result", "failure_receipt"}
    assert proposal["complete_proof"]["result"]["transcript_evidence"]["transcript"] == transcript
    assert all('"' + key + '"' not in json.dumps(authority) for key in ("transcript", "raw_provider_response", "complete_proof"))
    confirmed = admission.ensure_proposal(request, authority, proposal, read, create)
    assert confirmed == authority["proposal_reference"] and len(writes) == 1
