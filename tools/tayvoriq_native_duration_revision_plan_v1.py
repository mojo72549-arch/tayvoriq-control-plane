"""Plan a source-preserving duration revision; never authorize or execute it.

The caller must independently authenticate the ASR report and its verifier before
calling this pure compiler. We additionally bind their bytes/identities, measure
the retained WAV, and require the actual transcript to cover the complete ordered
input. A forged boolean or a high similarity score alone cannot establish that.

The operation is request-independent. Its current semantic profile is deliberately
limited by the existing source-claim checker to supported rent reports. Unknown
profiles fail closed. Approved reductions are mechanical, data-derived alternatives
to the parent wording; arbitrary paraphrases and added facts are not admitted.
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import math
from pathlib import Path
import re
import wave

from tayvoriq_calibrated_editorial_compiler_v1 import evaluate_calibrated_spoken_claims
from tayvoriq_editorial_duration_v1 import duration_plan
import tayvoriq_editorial_retention_v1 as retention
from tayvoriq_native_completeness_repair_v1 import sentence_blocks
from tayvoriq_spoken_claim_contract_v1 import (
    _fold, derive_contract, evaluate_spoken_claims, sha256, spoken_text,
)

KIND = "NATIVE_DURATION_REVISION"
SCHEMA = "tayvoriq-native-duration-revision-plan-v1"
VERIFICATION_SCHEMA = "tayvoriq-verified-complete-utterance-v1"
ROLES = ("main_claim", "value_and_effective_date", "source_methodology",
         "state_comparison", "viewer_comparison", "platform_cta")
PLATFORMS = {"youtube_shorts", "tiktok"}
INVALIDATIONS = ["voice", "captions", "timing", "render", "preapproval_audit",
                 "publication_audit", "platform_metadata"]


class DurationRevisionError(ValueError):
    pass


def require(value, code):
    if not value:
        raise DurationRevisionError(code)


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def clean(value):
    return " ".join(str(value or "").split())


def surface(value):
    # Match the existing completeness check: number speech and typography only.
    value = str(value).replace("%", " Prozent ").replace("€", " Euro ")
    value = re.sub(r"(?<!\w)m(?:²|2)(?!\w)", "Quadratmeter", value, flags=re.IGNORECASE)
    return "".join(re.findall(r"\w+", _fold(spoken_text(value))))


def claim_view(package, text):
    """Remove only typographic compound breaks already present as a parent word."""
    words = {w.casefold() for w in re.findall(r"\b\w+\b", package["script"])}
    def compound(match):
        joined = match[0].replace("-", "")
        return joined if joined.casefold() in words else match[0]
    return re.sub(r"\b[A-Za-zÄÖÜäöüß]+(?:-[A-Za-zÄÖÜäöüß]+)+\b", compound, text)


def scenes(package):
    rows = package.get("scenes") or []
    require(len(rows) == len(ROLES) and tuple(r.get("editorial_role") for r in rows) == ROLES,
            "DURATION_REVISION_ROLES_CHANGED")
    chunks = [clean(row.get("spoken_chunk")) for row in rows]
    require(all(chunks) and clean(package.get("script")) == " ".join(chunks)
            and clean(package.get("cta")) == chunks[-1], "DURATION_REVISION_SCRIPT_FIELDS_CHANGED")
    return chunks


def allowed_scene_reductions(parent):
    """Return narrow equivalents derived from parent phrases, never current IDs."""
    chunks = scenes(parent)
    allowed = [{chunk} for chunk in chunks]
    main = re.fullmatch(r"(.+ Vergleichsmiete) stieg binnen (.+?) um ([\d.,]+) Prozent\. (.+\?)", chunks[0])
    require(main is not None, "DURATION_REVISION_SEMANTIC_PROFILE_UNSUPPORTED")
    subject, period, amount, question = main.groups()
    allowed[0].add(f"{subject}: in {period} plus {amount} Prozent. {question}")
    scope = clean(parent["source_context"]["fallback_editorial_answers"]["who_is_affected"])
    value = re.fullmatch(r"Ab (.+?) liegt die durchschnittliche Vergleichsmiete bei ([\d.,]+) Euro kalt pro Quadratmeter\. (.+)", chunks[1])
    require(value is not None and value[3] == scope, "DURATION_REVISION_AFFECTED_SCOPE_UNBOUND")
    date, amount, _ = value.groups()
    allowed[1].add(f"Ab {date} beträgt sie durchschnittlich {amount} Euro kalt pro Quadratmeter. {scope}")
    comparison = re.fullmatch(r"Zum Vergleich: (.+ Nettokaltmieten) stiegen um ([\d.,]+) Prozent\.", chunks[3])
    require(comparison is not None, "DURATION_REVISION_COMPARISON_UNBOUND")
    allowed[3].add(f"{comparison[1]}: plus {comparison[2]} Prozent.")
    # Preserve methodology. Either keep the two original comparison sentences or
    # merge their unchanged action and complete dimension list grammatically.
    source = parent["source_context"]
    practical = clean(source["retention_v5"]["practical_relevance"])
    action = clean(source["fallback_editorial_answers"]["action_now"])
    require(chunks[4] == practical + " " + action,
            "DURATION_REVISION_COMPARISON_ACTION_UNBOUND")
    dimensions = re.fullmatch(r"Für den Vergleich deiner Wohnung zählen neben der (.+?) auch (.+)\.", practical)
    require(dimensions is not None and action.endswith("."), "DURATION_REVISION_DIMENSIONS_UNBOUND")
    allowed[4].add(f"{action[:-1]} nach {dimensions[1]}, {dimensions[2]}.")
    cta = re.fullmatch(r"(Abonniere diesen Kanal|Folge diesem Kanal) für die (.+?), die du beim (.+?) in ([A-Za-zÄÖÜäöüß]+) brauchst\.", chunks[5])
    require(cta is not None, "DURATION_REVISION_CTA_PROMISE_UNSUPPORTED")
    prefix, value, action, place = cta.groups()
    # This fixed grammatical transformation retains the same promised value,
    # action and place. It cannot introduce a series, date, promise or new fact.
    allowed[5].add(f"{prefix} für {place}er {value} zum {action}.")
    return allowed


def _parent_contract(parent, source_hash):
    chunks = scenes(parent)
    contract = derive_contract(parent["source_context"], parent["topic"])
    require(contract.get("applicable") is True and not contract.get("issues")
            and contract["source_context_sha256"] == source_hash, "DURATION_REVISION_SOURCE_UNSUPPORTED")
    require(parent.get("editorial_spoken_text") == spoken_text(parent["script"]),
            "DURATION_REVISION_PARENT_SPOKEN_TEXT_CHANGED")
    # Existing calibrated checker independently covers quantity/unit/date/period,
    # question, affected scope and the complete platform CTA.
    for text in (parent["script"], parent["editorial_spoken_text"]):
        report = evaluate_calibrated_spoken_claims(parent, text)
        require(report.get("passed") is True, "DURATION_REVISION_PARENT_CLAIMS_FAILED")
    require(chunks[2] and chunks[4], "DURATION_REVISION_REQUIRED_BLOCK_MISSING")
    allowed_scene_reductions(parent)
    return contract


def build_platform_metadata(package, parent):
    """Rebuild publication text from this revision and approved parent tags.

    Metadata is invalidated with the old narration. Only the unchanged title,
    source URLs and already approved hashtags survive; description and caption
    are assembled from the newly verified script, hook and platform CTA.
    """
    title = package.get("title")
    require(isinstance(title, str) and clean(title), "DURATION_REVISION_METADATA_TITLE_MISSING")
    sources = package.get("source_context", {}).get("sources")
    require(isinstance(sources, list) and sources and all(isinstance(item, dict)
        and isinstance(item.get("url"), str) and item["url"].startswith(("https://", "http://"))
        for item in sources), "DURATION_REVISION_METADATA_SOURCES_MISSING")
    tags = {}
    for name in ("youtube_metadata", "tiktok_metadata"):
        values = parent.get(name, {}).get("hashtags")
        require(isinstance(values, list) and values and all(isinstance(value, str)
            and re.fullmatch(r"#[^\s#]+", value) for value in values)
            and len(values) == len(set(values)), "DURATION_REVISION_PARENT_METADATA_TAGS_INVALID")
        tags[name] = list(values)
    links = "\n".join(item["url"] for item in sources)
    return {"youtube_metadata": {"title": title, "hashtags": tags["youtube_metadata"],
        "description": package["script"] + "\n\nQuellen:\n" + links + "\n\n" + " ".join(tags["youtube_metadata"])},
        "tiktok_metadata": {"caption": package["hook"] + " " + package["cta"] + " " + " ".join(tags["tiktok_metadata"]),
            "hashtags": tags["tiktok_metadata"]}}


def verified_planning_rate(request, parent, receipt, raw_audio, input_file,
                          asr_report, verification, *, trusted_verifier_sha256):
    """Read one immutable WAV; a complete report is necessary before any rate."""
    raw_audio, input_file = Path(raw_audio), Path(input_file)
    raw, original_input = raw_audio.read_bytes(), input_file.read_bytes()
    raw_hash, input_hash = hashlib.sha256(raw).hexdigest(), hashlib.sha256(original_input).hexdigest()
    source_hash = sha256(parent["source_context"])
    for key in ("request_id", "source_context_sha256"):
        require(request.get(key) == receipt.get(key), "DURATION_REVISION_REQUEST_BINDING_CHANGED")
    require(request["source_context_sha256"] == source_hash
            and sha256(request.get("source_context")) == source_hash
            and request.get("approval_required_before_youtube_publish") is True,
            "DURATION_REVISION_APPROVAL_OR_SOURCE_CHANGED")
    require(receipt["files"][raw_audio.name]["sha256"] == raw_hash
            and receipt["files"][input_file.name]["sha256"] == input_hash,
            "DURATION_REVISION_RETAINED_FILE_CHANGED")
    expected_input = parent["editorial_spoken_text"]
    if parent["platform"] == "tiktok":
        expected_input = expected_input.replace("Folge diesem Kanal", "Folge dem Kanal")
    require(original_input.decode() == expected_input + "\n", "DURATION_REVISION_RETAINED_INPUT_CHANGED")
    contract = parent["editorial_checkpoint_contract"]
    bindings = {"request_id": request["request_id"], "source_context_sha256": source_hash,
        "raw_audio_sha256": raw_hash, "input_sha256": input_hash,
        "script_sha256": sha256(parent["script"]),
        "spoken_text_sha256": sha256(parent["editorial_spoken_text"]),
        **{k: receipt[k] for k in ("controller_run_id", "worker_run_id", "worker_run_attempt", "implementation_sha")}}
    require(all(contract.get(k) == bindings[k] for k in ("source_context_sha256", "script_sha256", "spoken_text_sha256"))
            and receipt.get("editorial_checkpoint_contract") == contract,
            "DURATION_REVISION_PARENT_CONTRACT_CHANGED")
    require(re.fullmatch(r"[a-f0-9]{64}", trusted_verifier_sha256 or "")
            and verification.get("schema") == VERIFICATION_SCHEMA
            and verification.get("status") == "VERIFIED_COMPLETE"
            and verification.get("verifier_sha256") == trusted_verifier_sha256
            and verification.get("report_content_sha256") == digest(asr_report)
            and all(verification.get(k) == v for k, v in bindings.items())
            and verification.get("complete_ordered_utterance") is True
            and verification.get("source_claims_passed") is True
            and verification.get("tail_present") is True
            and verification.get("quality_approved") is False,
            "DURATION_REVISION_COMPLETE_EVIDENCE_REQUIRED")
    text = asr_report.get("transcript")
    require(isinstance(text, str) and bool(text.strip())
            and asr_report.get("transcript_sha256") == sha256(text)
            and verification.get("transcript_sha256") == sha256(text)
            and asr_report.get("raw_audio_sha256") == raw_hash
            and asr_report.get("input_sha256") == input_hash
            and asr_report.get("expected_script_prompt_used") is False
            and asr_report.get("audio_mutated") is False
            and bool(asr_report.get("asr_model")), "DURATION_REVISION_ASR_REPORT_UNBOUND")
    require(surface(text) == surface(expected_input), "DURATION_REVISION_UTTERANCE_NOT_COMPLETE")
    require(evaluate_calibrated_spoken_claims(parent, claim_view(parent, text)).get("passed") is True,
            "DURATION_REVISION_OBSERVED_CLAIMS_FAILED")
    with wave.open(io.BytesIO(raw)) as wav:
        require(wav.getnchannels() == 1 and wav.getsampwidth() == 2 and wav.getframerate() > 0,
                "DURATION_REVISION_WAV_INVALID")
        frames, sample_rate = wav.getnframes(), wav.getframerate()
        require(len(wav.readframes(frames)) == frames * 2, "DURATION_REVISION_WAV_TRUNCATED")
        duration = frames / sample_rate
    stated = asr_report.get("audio_duration_seconds")
    require(type(stated) in (int, float) and math.isfinite(stated) and abs(stated - duration) <= 1e-6
            and 0 < duration <= 65, "DURATION_REVISION_DURATION_EVIDENCE_CHANGED")
    words = len(re.findall(r"\b[\wÄÖÜäöüß'-]+\b", expected_input))
    rate = words * 60 / duration
    # Existing range, word budget and audio bounds are authoritative.
    plan = duration_plan(parent["target_duration"], expected_input, estimated_wpm=rate)
    require(not plan["minimum_duration_seconds"] <= duration <= plan["maximum_duration_seconds"],
            "DURATION_REVISION_DURATION_DEFECT_NOT_PROVEN")
    require(hashlib.sha256(raw_audio.read_bytes()).hexdigest() == raw_hash
            and hashlib.sha256(input_file.read_bytes()).hexdigest() == input_hash,
            "DURATION_REVISION_EVIDENCE_MUTATED_DURING_READ")
    return {**bindings, "verification_content_sha256": digest(verification),
        "report_content_sha256": digest(asr_report), "spoken_word_count": words,
        "duration_seconds": duration, "frames": frames, "sample_rate": sample_rate,
        "words_per_minute": rate, "planning_only": True, "quality_approved": False,
        "original_duration_passed": False}


def compile_duration_revision(request, parent_packages, receipt, raw_audio, input_file,
                              asr_report, verification, proposed_packages, *, trusted_verifier_sha256):
    """Return a new immutable proposal; no writes, claims, generation or dispatch."""
    require(set(parent_packages) == set(proposed_packages) == PLATFORMS,
            "DURATION_REVISION_PLATFORM_SET_CHANGED")
    measured_platform = receipt.get("platform")
    require(measured_platform in parent_packages, "DURATION_REVISION_MEASURED_PLATFORM_CHANGED")
    rate = verified_planning_rate(request, parent_packages[measured_platform], receipt, raw_audio,
        input_file, asr_report, verification, trusted_verifier_sha256=trusted_verifier_sha256)
    return _compile_verified_revision(request, parent_packages, receipt, asr_report, verification,
                                      proposed_packages, rate)


def _compile_verified_revision(request, parent_packages, receipt, asr_report, verification,
                               proposed_packages, rate):
    """Internal deterministic recompilation after separate evidence authentication.

    This function grants no authority. Production callers must verify the real
    independent result and immutable media identity before supplying its rate.
    """
    require(set(parent_packages) == set(proposed_packages) == PLATFORMS,
            "DURATION_REVISION_PLATFORM_SET_CHANGED")
    source_hash = request.get("source_context_sha256")
    contracts = {platform: _parent_contract(p, source_hash) for platform, p in parent_packages.items()}
    variants = {}
    for platform, parent in sorted(parent_packages.items()):
        proposal = proposed_packages[platform]
        require(proposal.get("platform") == parent.get("platform") == platform
                and all(proposal.get(k) == parent.get(k) for k in
                    ("topic", "target_duration", "language", "source_context", "retention_contract_v5")),
                "DURATION_REVISION_PROPOSED_IDENTITY_CHANGED")
        chunks = scenes(proposal)
        allowed = allowed_scene_reductions(parent)
        require(all(chunk in choices for chunk, choices in zip(chunks, allowed)),
                "DURATION_REVISION_REQUIRED_SEMANTICS_CHANGED")
        script, speech = " ".join(chunks), spoken_text(" ".join(chunks))
        require(script != parent["script"], "DURATION_REVISION_SCRIPT_UNCHANGED")
        plan = duration_plan(parent["target_duration"], speech, estimated_wpm=rate["words_per_minute"])
        require(plan["word_budget_passed"], "DURATION_REVISION_WORD_BUDGET_FAILED")
        # Build fresh dependent fields; no old narration or quality verdicts survive.
        package = {k: copy.deepcopy(parent[k]) for k in ("topic", "title", "platform", "language",
            "target_duration", "category", "source_context", "retention_contract_v5", "retention_contract_locked") if k in parent}
        package.update({k: copy.deepcopy(parent[k]) for k in
            ("editorial_visual_standard", "voice_quality_contract", "visual_topic_guard") if k in parent})
        package.update(script=script, script_body=" ".join(chunks[:-1]), hook=chunks[0], cta=chunks[-1],
            editorial_spoken_text=speech, editorial_duration_contract=plan, pronunciation_map={},
            caption_source_text=script,
            scenes=[{**copy.deepcopy(parent["scenes"][i]), "spoken_chunk": chunk} for i, chunk in enumerate(chunks)])
        package["semantic_blocks"] = [{"scene": i + 1, "role": ROLES[i], "spoken_text": chunk} for i, chunk in enumerate(chunks)]
        package["storyboard"] = [{"scene": i + 1, "spoken_chunk": chunk, "visual_query": package["scenes"][i].get("visual_query", "")}
                                 for i, chunk in enumerate(chunks)]
        metadata = build_platform_metadata(package, parent)
        package.update(metadata)
        reports = [evaluate_calibrated_spoken_claims(package, text) for text in (script, speech)]
        require(all(r.get("passed") is True for r in reports), "DURATION_REVISION_PROPOSED_CLAIMS_FAILED")
        # Also invoke the underlying source evaluator on its established adjacency
        # input, removing only the exact preserved nonfactual question.
        question = re.findall(r"[^.!?]+\?", chunks[0])[-1].strip()
        require(evaluate_spoken_claims(package, script.replace(question, "", 1)).get("passed") is True,
                "DURATION_REVISION_SOURCE_CLAIMS_FAILED")
        gates = retention.validate_package(package)
        require(all(g.get("result") == "PASS" for g in gates.values()), "DURATION_REVISION_RETENTION_FAILED")
        package.update(gates)
        package["editorial_checkpoint_contract"] = {"version": SCHEMA, "compiler_version": SCHEMA,
            "source_context_sha256": source_hash, "before_script_sha256": sha256(parent["script"]),
            "script_sha256": sha256(script), "spoken_text_sha256": sha256(speech),
            "claims_sha256": sha256(contracts[platform]), "duration_contract_sha256": sha256(plan),
            "platform_metadata_sha256": digest(metadata),
            "parent_platform_metadata_sha256": digest({key: parent[key] for key in metadata}),
            "verified_planning_rate_sha256": digest(rate), "quality_gates_weakened": False}
        routed = speech.replace("Folge diesem Kanal", "Folge dem Kanal") if platform == "tiktok" else speech
        blocks = sentence_blocks(routed)
        variants[platform] = {"text_package": package, "source_claim_evidence": reports,
            "duration_plan": plan, "semantic_reduction_policy": "parent-derived-exact-equivalents-v1",
            "parent_package_sha256": digest(parent), "proposed_package_sha256": digest(package),
            "native_blocks": blocks, "native_blocks_sha256": digest(blocks),
            "native_block_profile": {"worker_max_chars": 300, "worker_max_chunks": 3,
                                     "inter_chunk_pause_ms": 0, "speed_factor": 1.0, "pitch_factor": 1.0},
            "estimated_seconds_at_observed_rate": plan["word_count"] * 60 / rate["words_per_minute"]}
    core = {"schema": SCHEMA, "repair_kind": KIND, "request_id": request["request_id"],
        "source_context_sha256": source_hash, "parent_request_sha256": digest(request),
        "parent_claims_sha256": {k: digest(v) for k, v in request.items()
            if isinstance(v, dict) and ("decision_key" in v or "repair_kind" in v)},
        "parent_receipt_sha256": digest(receipt), "verified_planning_rate": rate, "variants": variants,
        "before_script_sha256_by_platform": {p: sha256(v["script"]) for p, v in parent_packages.items()},
        "after_script_sha256_by_platform": {p: sha256(v["text_package"]["script"]) for p, v in variants.items()},
        "complete_utterance_verification": copy.deepcopy(verification), "asr_report": copy.deepcopy(asr_report),
        "required_invalidations": INVALIDATIONS, "reuse_policy": "source_and_compatible_assets_only",
        "planned_native_takes_by_platform": {p: 1 for p in sorted(PLATFORMS)},
        "new_execution_claim_required": True, "voice_generation_calls": 0,
        "execution_authorized": False, "quality_approved": False, "quality_gates_weakened": False,
        "audio_mutated": False, "parent_claims_mutated": False, "planning_only": True,
        "state": "PLANNED_UNAUTHORIZED"}
    return {**core, "decision_key": digest(core)}


def evaluate_revision_spoken_claims(package, text):
    """Pure media predicate; execution authority must be authenticated separately."""
    report = evaluate_calibrated_spoken_claims(package, claim_view(package, str(text)))
    expected, actual = surface(package["editorial_spoken_text"]), surface(text)
    if package.get("platform") == "tiktok":
        # The already-admitted native router alias; no other word substitution.
        expected = expected.replace("folgediesemkanal", "folgedemkanal")
        actual = actual.replace("folgediesemkanal", "folgedemkanal")
    ordered = expected == actual
    issues = list(report["issues"])
    if not ordered:
        issues.append("duration_revision_ordered_full_utterance_mismatch")
    return {**report, "passed": not issues, "issues": issues,
        "complete_ordered_utterance": ordered, "original_transcript_sha256": sha256(str(text)),
        "evidence_stage": "actual_supplied_text", "quality_approved": False}


def validate_revision_package(package, plan):
    """Check the unchanged plan/package; this does not grant an execution claim."""
    require(plan.get("schema") == SCHEMA and plan.get("repair_kind") == KIND
            and plan.get("decision_key") == digest({k: v for k, v in plan.items() if k != "decision_key"}),
            "DURATION_REVISION_PLAN_CHANGED")
    platform = package.get("platform")
    row = plan.get("variants", {}).get(platform) or {}
    require(package == row.get("text_package") and digest(package) == row.get("proposed_package_sha256"),
            "DURATION_REVISION_PACKAGE_CHANGED")
    spoken = spoken_text(package["script"])
    contract = package["editorial_checkpoint_contract"]
    rate = plan["verified_planning_rate"]
    duration = duration_plan(package["target_duration"], spoken, estimated_wpm=rate["words_per_minute"])
    require(package["editorial_spoken_text"] == spoken and package["editorial_duration_contract"] == duration
            and duration["word_budget_passed"] and contract.get("version") == SCHEMA
            and contract.get("script_sha256") == sha256(package["script"])
            and contract.get("spoken_text_sha256") == sha256(spoken)
            and contract.get("source_context_sha256") == sha256(package["source_context"]) == plan["source_context_sha256"]
            and contract.get("duration_contract_sha256") == sha256(duration)
            and contract.get("verified_planning_rate_sha256") == digest(rate),
            "DURATION_REVISION_PACKAGE_CONTRACT_CHANGED")
    metadata = build_platform_metadata(package, package)
    require(all(package.get(key) == value for key, value in metadata.items())
            and contract.get("platform_metadata_sha256") == digest(metadata),
            "DURATION_REVISION_PLATFORM_METADATA_CHANGED")
    scenes(package)
    require(evaluate_revision_spoken_claims(package, spoken)["passed"], "DURATION_REVISION_PACKAGE_CLAIMS_FAILED")
    return duration


def quality_report(package, plan):
    """Planning text report; old rate/package validators remain unmodified."""
    duration = validate_revision_package(package, plan)
    gates = retention.validate_package(package)
    require(all(g["result"] == "PASS" for g in gates.values()), "DURATION_REVISION_RETENTION_FAILED")
    return {"passed": True, "quality_version": SCHEMA, "evidence_stage": "text_preflight_only",
        "duration_contract": duration, "retention_gates": gates,
        "spoken_claim_contract": evaluate_revision_spoken_claims(package, package["editorial_spoken_text"]),
        "word_count": duration["word_count"], "quality_gates_weakened": False,
        "media_and_publication_audits_still_required": True, "quality_approved": False}
