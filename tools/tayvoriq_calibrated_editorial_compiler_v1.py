"""Add approved context using a verified planning rate; never approve media."""
import copy
import math
import re

import tayvoriq_spoken_claim_contract_v1 as legacy
import tayvoriq_editorial_retention_v1 as retention
from tayvoriq_editorial_duration_v1 import duration_plan

PACKAGE_VERSION = "calibrated-source-bound-editorial-checkpoint-v1"
COMPILER_VERSION = "stuttgart-mietspiegel-calibrated-compiler-v1"
PROFILE_ID = "chatterbox-v3-native-de-cfg030-v1"
QUESTION = "Was bedeutet das für deine Wohnung?"
AFFECTED = "Betroffen sind Mieter und Vermieter frei finanzierter Stuttgarter Wohnungen."


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _rate(rate):
    require(isinstance(rate, dict) and rate.get("schema") == "tayvoriq-verified-native-rate-v1"
        and rate.get("planning_only") is True and rate.get("original_duration_passed") is False
        and rate.get("quality_approved") is False and rate.get("voice_profile_id") == PROFILE_ID
        and type(rate.get("spoken_word_count")) is int and rate["spoken_word_count"] == 80
        and rate.get("duration_seconds") == 30.32 and rate.get("calibration_run_id") == 46177369454,
        "CALIBRATED_EDITORIAL_RATE_IDENTITY_INVALID")
    for key in ("measurement_proof_sha256", "raw_audio_sha256", "spoken_text_sha256"):
        require(re.fullmatch(r"[a-f0-9]{64}", str(rate.get(key) or "")), "CALIBRATED_EDITORIAL_RATE_HASH_MISSING")
    value = rate.get("words_per_minute")
    require(type(value) in (int, float) and math.isfinite(value)
        and abs(value - 80 * 60 / 30.32) < 1e-9, "CALIBRATED_EDITORIAL_RATE_ARITHMETIC_INVALID")
    return float(value)


def _narration_fields(package):
    scenes = package["scenes"]
    return {
        "semantic_blocks": [{"scene": index + 1, "role": scene["editorial_role"], "spoken_text": scene["spoken_chunk"]}
                            for index, scene in enumerate(scenes)],
        "storyboard": [{"scene": index + 1, "spoken_chunk": scene["spoken_chunk"], "visual_query": scene["visual_query"]}
                       for index, scene in enumerate(scenes)],
        "caption_source_text": package["script"],
    }


def _contains_spoken_surface(phrase, text):
    # Ignore punctuation/case and internal compound word breaks, preserving
    # every letter and both phrase boundaries ("unbetroffen" cannot match).
    tokens = re.findall(r"\w+", str(text or "").casefold())
    needle = "".join(re.findall(r"\w+", str(phrase or "").casefold()))
    joined, boundaries = "".join(tokens), {0}
    position = 0
    for token in tokens:
        position += len(token); boundaries.add(position)
    return bool(needle) and any(joined.startswith(needle, start) and start + len(needle) in boundaries for start in boundaries)


def _affected_scope_negated(text):
    # A substring of an expressly negated assertion is not factual coverage.
    # Keep the leading-negation check independent of ASR punctuation/compounds.
    negators = ("nicht", "nie", "niemals", "keinesfalls", "weder")
    if any(_contains_spoken_surface(word + " " + AFFECTED, text) for word in negators):
        return True
    return any(_contains_spoken_surface(AFFECTED, sentence)
        and re.search(r"\b(?:nicht|nie|niemals|keinesfalls|weder|kein(?:e|en|er|es|em)?)\b", sentence, re.IGNORECASE)
        for sentence in re.split(r"[.!?\n]+", str(text or "")))


def evaluate_calibrated_spoken_claims(package, text):
    """Check supplied speech, including the full approved scope and platform CTA."""
    # The approved rhetorical question introduces no fact or competing place.
    # Skip only its exact words for the legacy checker's adjacent-sentence
    # context; every factual word still comes from the actual supplied speech.
    factual_text, skipped = re.subn(r"\bwas\W+bedeutet\W+das\W+für\W+deine\W+wohnung\s*[?!.]?",
                                  "", str(text), count=1, flags=re.IGNORECASE)
    base = legacy.evaluate_spoken_claims(package, factual_text)
    who = ((package.get("source_context") or {}).get("fallback_editorial_answers") or {}).get("who_is_affected")
    scope_negated = _affected_scope_negated(text)
    scope_present = who == AFFECTED and _contains_spoken_surface(AFFECTED, text) and not scope_negated
    question_present = _contains_spoken_surface(QUESTION, text)
    cta = str(package.get("cta") or "")
    ctas = [cta] if cta else []
    if package.get("platform") == "tiktok" and cta.startswith("Folge diesem Kanal "):
        ctas.append("Folge dem Kanal " + cta[len("Folge diesem Kanal "):])
    matched_cta = next((value for value in ctas if _contains_spoken_surface(value, text)), None)
    cta_present = matched_cta is not None
    issues = list(base["issues"])
    if not scope_present:
        issues.append("calibrated_spoken_affected_scope_missing")
    if scope_negated:
        issues.append("calibrated_spoken_affected_scope_negated")
    if not cta_present:
        issues.append("calibrated_spoken_platform_cta_missing")
    if not question_present:
        issues.append("calibrated_spoken_approved_question_missing")
    covered = sum(bool(item.get("spoken_span")) for item in base["evidence"]) + scope_present + cta_present + question_present
    score = round(100 * covered / (len(base["evidence"]) + 3))
    return {"passed": not issues, "issues": issues, "applicable": base["applicable"],
        "coverage_score": 100 if not issues else min(99, score), "base_claim_contract": base,
        "affected_scope_present": scope_present, "affected_scope_negated": scope_negated,
        "platform_cta_present": cta_present,
        "approved_question_present": question_present,
        "matched_spoken_cta": matched_cta,
        "approved_nonfactual_question_skipped_for_adjacency": bool(skipped),
        "evaluated_text_sha256": legacy.sha256(str(text)), "quality_gates_weakened": False}


def build_calibrated_editorial_quality_report(package):
    """Validate text consistency; delivery authority and real-media gates are separate."""
    rate = package.get("calibrated_rate_measurement") or {}
    speed = _rate(rate)
    script = str(package.get("script") or "")
    speech = legacy.spoken_text(script)
    source = package.get("source_context") or {}
    duration = duration_plan(package.get("target_duration"), speech, estimated_wpm=speed)
    contract = package.get("editorial_checkpoint_contract") or {}
    scenes = package.get("scenes") or []
    issues = []
    require(len(scenes) == 6, "CALIBRATED_EDITORIAL_SIX_SCENES_REQUIRED")
    who = (source.get("fallback_editorial_answers") or {}).get("who_is_affected")
    if (who != AFFECTED or not scenes[0]["spoken_chunk"].endswith(" " + QUESTION)
            or not scenes[1]["spoken_chunk"].endswith(" " + AFFECTED)
            or script.count(QUESTION) != 1 or script.count(AFFECTED) != 1):
        issues.append("calibrated_editorial_approved_additions_changed")
    old_script = script.replace(" " + QUESTION, "", 1).replace(" " + AFFECTED, "", 1)
    expected = {"version": PACKAGE_VERSION, "compiler_version": COMPILER_VERSION,
        "topic": package.get("topic"), "platform": package.get("platform"),
        "target_duration_seconds": package.get("target_duration"), "source_context_sha256": legacy.sha256(source),
        "before_script_sha256": legacy.sha256(old_script), "before_spoken_text_sha256": legacy.sha256(legacy.spoken_text(old_script)),
        "script_sha256": legacy.sha256(script), "spoken_text_sha256": legacy.sha256(speech),
        "claims_sha256": legacy.sha256(legacy.derive_contract(source, str(package.get("topic") or ""))),
        "duration_contract_sha256": legacy.sha256(duration), "measurement_proof_sha256": rate["measurement_proof_sha256"],
        "verified_rate_sha256": legacy.sha256(rate),
        "media_policy_inputs_sha256": legacy.sha256({key: package[key] for key in legacy._MEDIA_POLICY_INPUTS if key in package})}
    expected.update({key + "_sha256": legacy.sha256(value) for key, value in _narration_fields(package).items()})
    if any(contract.get(key) != value for key, value in expected.items()):
        issues.append("calibrated_editorial_contract_mismatch")
    if (package.get("editorial_spoken_text") != speech or package.get("editorial_duration_contract") != duration
            or package.get("script_body") != " ".join(scene["spoken_chunk"] for scene in scenes[:-1])
            or " ".join(scene["spoken_chunk"] for scene in scenes) != script
            or any(package.get(key) != value for key, value in _narration_fields(package).items())):
        issues.append("calibrated_editorial_narration_field_mismatch")
    if duration["word_count"] != 95 or not duration["word_budget_passed"]:
        issues.append("calibrated_editorial_word_budget")
    prefix = "Abonniere diesen Kanal " if package.get("platform") == "youtube_shorts" else "Folge diesem Kanal "
    if (package.get("platform") not in {"youtube_shorts", "tiktok"} or not str(package.get("cta")).startswith(prefix)
            or not script.endswith(package.get("cta") or "\x00")
            or package.get("hook") != scenes[0]["spoken_chunk"].removesuffix(" " + QUESTION)
            or str(package.get("language") or "").lower() not in {"de", "deutsch", "german"}):
        issues.append("calibrated_editorial_platform_language_or_hook_mismatch")
    evidence = evaluate_calibrated_spoken_claims(package, script)
    if not evidence["passed"] or not evaluate_calibrated_spoken_claims(package, speech)["passed"]:
        issues.append("calibrated_editorial_required_claim_missing")
    gates = retention.validate_package(package)
    for gate in ("follow_conversion_gate", "return_viewer_gate", "story_depth_gate"):
        if (gates.get(gate) or {}).get("result") != "PASS":
            issues.append("calibrated_editorial_retention:" + gate)
    return {"passed": not issues, "issues": issues, "quality_version": COMPILER_VERSION,
        "evidence_stage": "text_preflight_only", "script_sha256": legacy.sha256(script),
        "spoken_text_sha256": legacy.sha256(speech), "word_count": duration["word_count"],
        "target_word_range": [duration["minimum_words"], duration["maximum_words"]],
        "spoken_claim_contract": evidence, "retention_gates": gates, "duration_contract": duration,
        "media_and_publication_audits_still_required": True, "quality_gates_weakened": False}


def compile_calibrated_editorial_checkpoint(original_job, verified_rate, canonical_source=None):
    speed = _rate(verified_rate)
    old = legacy.compile_editorial_checkpoint(original_job, canonical_source)
    measured = old["variants"]["youtube_shorts"]["text_package"]
    require(legacy.sha256(measured["editorial_spoken_text"]) == verified_rate["spoken_text_sha256"],
            "CALIBRATED_EDITORIAL_MEASURED_INPUT_CHANGED")
    result = copy.deepcopy(old)
    result.update(version=PACKAGE_VERSION, compiler_version=COMPILER_VERSION,
        original_compiled_plan_sha256=legacy.sha256(old),
        original_checkpoint_script_sha256_by_platform=copy.deepcopy(old["before_script_sha256_by_platform"]),
        before_script_sha256_by_platform=copy.deepcopy(old["after_script_sha256_by_platform"]),
        measurement_proof_sha256=verified_rate["measurement_proof_sha256"],
        verified_rate=copy.deepcopy(verified_rate))
    for platform, row in result["variants"].items():
        package = row["text_package"]
        require(package["editorial_duration_contract"]["word_count"] == 80, "CALIBRATED_EDITORIAL_ORIGINAL_WORD_COUNT_CHANGED")
        who = package["source_context"]["fallback_editorial_answers"].get("who_is_affected")
        require(who == AFFECTED, "CALIBRATED_EDITORIAL_APPROVED_AFFECTED_SCOPE_CHANGED")
        old_speech = package["editorial_spoken_text"]
        package["scenes"][0]["spoken_chunk"] += " " + QUESTION
        package["scenes"][1]["spoken_chunk"] += " " + who
        script = " ".join(scene["spoken_chunk"] for scene in package["scenes"])
        speech = legacy.spoken_text(script)
        duration = duration_plan(package["target_duration"], speech, estimated_wpm=speed)
        package.update(script=script, script_body=" ".join(scene["spoken_chunk"] for scene in package["scenes"][:-1]),
            editorial_spoken_text=speech, editorial_duration_contract=duration,
            calibrated_rate_measurement=copy.deepcopy(verified_rate))
        package.update(_narration_fields(package))
        contract = package["editorial_checkpoint_contract"]
        contract.update(version=PACKAGE_VERSION, compiler_version=COMPILER_VERSION,
            before_script_sha256=old["after_script_sha256_by_platform"][platform],
            before_spoken_text_sha256=legacy.sha256(old_speech), script_sha256=legacy.sha256(script),
            spoken_text_sha256=legacy.sha256(speech), duration_contract_sha256=legacy.sha256(duration),
            measurement_proof_sha256=verified_rate["measurement_proof_sha256"], verified_rate_sha256=legacy.sha256(verified_rate))
        contract.update({key + "_sha256": legacy.sha256(value) for key, value in _narration_fields(package).items()})
        quality = build_calibrated_editorial_quality_report(package)
        require(quality["passed"], "CALIBRATED_EDITORIAL_TEXT_QUALITY_FAILED:" + ",".join(quality["issues"]))
        for gate in ("follow_conversion_gate", "return_viewer_gate", "story_depth_gate"):
            package[gate] = quality["retention_gates"][gate]
        links = "\n".join(str(item["url"]) for item in package["source_context"]["sources"])
        tags = ["#Stuttgart", "#Mietspiegel", "#Wohnen"]
        package.update(youtube_metadata={"title": package["title"], "hashtags": [*tags, "#Shorts"],
            "description": script + "\n\nQuellen:\n" + links + "\n\n" + " ".join([*tags, "#Shorts"])},
            tiktok_metadata={"caption": package["hook"] + " " + package["cta"] + " " + " ".join(tags), "hashtags": tags})
        row.update(claim_evidence=evaluate_calibrated_spoken_claims(package, script), duration_contract=duration, quality_report=quality)
        result["after_script_sha256_by_platform"][platform] = legacy.sha256(script)
    return result
