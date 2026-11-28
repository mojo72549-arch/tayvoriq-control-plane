"""Source-bound narration evidence; metadata never proves that a claim was spoken.

The first profile is deliberately limited to verified Stuttgart rent packets.
It derives every quantity from the immutable source record, checks the approved
retention inputs agree, and fails closed on missing or conflicting evidence.
This module does not synthesize, render, publish, or mutate an approved request.
"""
from __future__ import annotations

import hashlib
import copy
import json
import re
import unicodedata
from typing import Any
from urllib.parse import urlparse

VERSION = "source-bound-spoken-claims-v1"
_MEDIA_POLICY_INPUTS = ("editorial_visual_standard", "voice_quality_contract", "visual_topic_guard")
_MONTHS = "januar februar marz april mai juni juli august september oktober november dezember".split()
_NUMBER = r"\d+(?:[.,]\d+)?"
_ONES = "null eins zwei drei vier funf sechs sieben acht neun zehn elf zwolf dreizehn vierzehn funfzehn sechzehn siebzehn achtzehn neunzehn".split()
_TENS = {20: "zwanzig", 30: "dreissig", 40: "vierzig", 50: "funfzig", 60: "sechzig", 70: "siebzig", 80: "achtzig", 90: "neunzig"}


def _clean(value: Any) -> str:
    return " ".join(str(value or "").split())


def _fold(value: Any) -> str:
    text = unicodedata.normalize("NFKD", _clean(value).casefold().replace("ß", "ss"))
    return "".join(char for char in text if not unicodedata.combining(char)).replace("–", "-")


def sha256(value: Any) -> str:
    raw = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _integer_words(value: int) -> str:
    if value < 20:
        return _ONES[value]
    if value < 100:
        unit = value % 10
        return (("ein" if unit == 1 else _ONES[unit]) + "und" if unit else "") + _TENS[value - unit]
    if value < 1000:
        return ("ein" if value // 100 == 1 else _ONES[value // 100]) + "hundert" + (_integer_words(value % 100) if value % 100 else "")
    return ("ein" if value // 1000 == 1 else _integer_words(value // 1000)) + "tausend" + (_integer_words(value % 1000) if value % 1000 else "")


def _number(value: str) -> str:
    return value.replace(",", ".")


def _quantity_pattern(value: str) -> str:
    whole, _, fraction = _number(value).partition(".")
    numeral = re.escape(whole) + (r"\s*[,.]\s*" + re.escape(fraction) if fraction else "")
    spoken = _integer_words(int(whole)).replace("tausend", r"tausend\s*").replace("hundert", r"hundert\s*")
    if fraction:
        decimals = [" ".join(_ONES[int(digit)] for digit in fraction)]
        if not fraction.startswith("0"):
            decimals.append(_integer_words(int(fraction)))
        spoken += r"\s+komma\s+(?:" + "|".join(re.escape(item) for item in decimals) + ")"
    return rf"(?<!\w)(?:{numeral}|{spoken})(?!\w)"


def _has_quantity(text: str, value: str) -> bool:
    return bool(re.search(_quantity_pattern(value), _fold(text)))


def _sentences(value: Any) -> list[str]:
    return [part.strip() for part in re.split(r"(?<=[.!?])\s+", _clean(value)) if part.strip()]


def derive_contract(source: dict[str, Any], topic: str = "") -> dict[str, Any]:
    retention = source.get("retention_v5") or {}
    approved = " ".join([topic, *(str(retention.get(key) or "") for key in ("primary_hook", "explanation_core", "surprise_or_reframe"))])
    applicable = "stuttgart" in _fold(approved) and any(word in _fold(approved) for word in ("vergleichsmiet", "mietspiegel", "kaltmiete"))
    result: dict[str, Any] = {"version": VERSION, "applicable": applicable, "source_context_sha256": sha256(source), "claims": [], "issues": []}
    if not applicable:
        return result
    records = [item for item in source.get("sources", []) if isinstance(item, dict)]
    origins = {_fold(item.get("reporting_origin") or item.get("publisher")) for item in records}
    urls = {str(item.get("url") or "") for item in records}
    official = [item for item in records if (urlparse(str(item.get("url") or "")).hostname or "").removeprefix("www.") == "stuttgart.de"]
    if len(records) < 2 or len(urls) < 2 or "" in urls or len(origins - {""}) < 2 or int(source.get("independent_news_count") or 0) < 2 or len(official) != 1:
        result["issues"].append("verified_independent_rent_sources_missing")
        return result
    primary = official[0]
    sentences = _sentences(primary.get("supports"))
    level = [s for s in sentences if re.search(rf"({_NUMBER})\s+euro\s+(?:pro|je)\s+quadratmeter", _fold(s)) and re.search(r"(?:" + "|".join(_MONTHS) + r")\s+20\d{2}", _fold(s))]
    change_rows = [s for item in records for s in _sentences(item.get("supports")) if "vergleichsmiet" in _fold(s) and re.search(r"(?:zwei|2)\s+jahren", _fold(s)) and "prozent" in _fold(s)]
    state = [s for s in sentences if "baden-wurttemberg" in _fold(s) and "nettokaltmiet" in _fold(s) and "prozent" in _fold(s)]
    changes = {_number(match[1]) for s in change_rows for match in re.finditer(rf"({_NUMBER})\s+prozent", _fold(s))}
    if len(level) != 1 or len(changes) != 1 or len(state) != 1 or len(change_rows) < 2:
        result["issues"].append("rent_source_claim_missing_or_conflicting")
        return result
    amount = re.search(rf"({_NUMBER})\s+euro", _fold(level[0]))[1]
    month, year = re.search(r"(" + "|".join(_MONTHS) + r")\s+(20\d{2})", _fold(level[0])).groups()
    state_amount = re.findall(rf"({_NUMBER})\s+prozent", _fold(state[0]))
    if len(state_amount) != 1:
        result["issues"].append("rent_state_comparison_ambiguous")
        return result
    change = next(iter(changes))
    levels = {_number(match[1]) for item in records for match in re.finditer(rf"({_NUMBER})\s+euro\s+(?:pro|je)\s+quadratmeter", _fold(item.get("supports")))}
    if levels != {_number(amount)} or "kalt" not in _fold(approved):
        result["issues"].append("rent_source_level_or_cold_unit_conflicting")
        return result
    approved_change_rows = [s for s in _sentences(approved) if "stuttgart" in _fold(s) and re.search(rf"{_NUMBER}\s+prozent", _fold(s))]
    approved_changes = {_number(match[1]) for s in approved_change_rows for match in re.finditer(rf"({_NUMBER})\s+prozent", _fold(s))}
    approved_levels = {_number(match[1]) for match in re.finditer(rf"({_NUMBER})\s+euro", _fold(approved))}
    if (not all(_has_quantity(approved, value) for value in (change, amount, state_amount[0]))
            or approved_changes != {change} or approved_levels != {_number(amount)}):
        result["issues"].append("approved_retention_and_source_quantities_disagree")
        return result
    common = {"source_url": primary["url"]}
    result["claims"] = [
        {**common, "id": "stuttgart_comparative_rent_change", "quantity": change, "unit": "percent", "period_years": 2, "source_excerpt": change_rows[0]},
        {**common, "id": "stuttgart_comparative_rent_level", "quantity": _number(amount), "unit": "eur_per_sqm_cold", "effective_month": month, "effective_year": year, "source_excerpt": level[0]},
        {**common, "id": "baden_wurttemberg_rent_comparison", "quantity": _number(state_amount[0]), "unit": "percent", "source_excerpt": state[0]},
    ]
    return result


def _claim_span(claim: dict[str, Any], text: str) -> str:
    sentences = _sentences(text)
    for index, sentence in enumerate(sentences):
        current = _fold(sentence)
        # This is deliberately not a free-text entailment score. A negated or
        # corrected numerical claim cannot establish the positive assertion.
        if re.search(r"\b(?:nicht|kein\w*|falsch|weder)\b", current):
            continue
        has_amount = _has_quantity(current, claim["quantity"])
        if claim["unit"] == "eur_per_sqm_cold":
            whole, _, cents = claim["quantity"].partition(".")
            currency_surface = rf"{_quantity_pattern(whole)}\s+euro\s+{_quantity_pattern(cents)}" if cents else ""
            has_amount = has_amount or bool(currency_surface and re.search(currency_surface, current))
        if not has_amount:
            continue
        context = " ".join(sentences[max(0, index - 1): index + 1])
        nearby = _fold(context)
        if claim["id"] == "stuttgart_comparative_rent_change":
            ok = "stuttgart" in current and "vergleichsmiet" in current and re.search(r"(?:zwei|2)\s+jahren", current) and re.search(r"(?:prozent|%)", current) and re.search(r"stieg|gestiegen|erhoht|zunahm|plus", current)
        elif claim["id"] == "stuttgart_comparative_rent_level":
            ok = ("euro" in current and re.search(r"(?:pro|je)\s+(?:quadratmeter|m2|m²|qm)", current)
                  and ("kalt" in current or "nettokalt" in current)
                  and "vergleichsmiet" in nearby and "stuttgart" in nearby
                  and claim["effective_month"] in current and _has_quantity(current, claim["effective_year"]))
        else:
            ok = (re.search(r"baden[ -]wurttemberg", current) and "nettokaltmiet" in current
                  and re.search(r"prozent|%", current) and re.search(r"stieg|gestiegen|erhoht|zunahm|plus", current))
        if ok:
            return context if claim["id"] == "stuttgart_comparative_rent_level" else sentence
    return ""


def evaluate_spoken_claims(package: dict[str, Any], text: str | None = None) -> dict[str, Any]:
    """Evaluate ONLY the final script or the supplied final-media transcript."""
    source = package.get("source_context") if isinstance(package.get("source_context"), dict) else {}
    contract = derive_contract(source, str(package.get("topic") or package.get("title") or ""))
    actual = str(package.get("script") or "") if text is None else str(text)
    evidence = [{**claim, "spoken_span": _claim_span(claim, actual)} for claim in contract["claims"]]
    missing = [item["id"] for item in evidence if not item["spoken_span"]]
    issues = list(contract["issues"])
    issues.extend("source_main_claim_missing:" + claim for claim in missing)
    return {**contract, "passed": not issues, "issues": issues,
            "evidence_kind": "final_script" if text is None else "final_media_transcript",
            "text_sha256": sha256(actual), "evidence": evidence,
            "coverage_score": round(100 * (len(evidence) - len(missing)) / len(evidence)) if evidence else (0 if issues else None),
            "metadata_does_not_count_as_speech": True}


def enforce_spoken_claims(package: dict[str, Any]) -> dict[str, Any]:
    report = evaluate_spoken_claims(package)
    if not report["passed"]:
        raise RuntimeError("CONTENT_REPAIR_REQUIRED:spoken_claim_contract:" + ",".join(report["issues"]))
    return report


def spoken_text(script: str) -> str:
    """Derive German number speech from the one authoritative visible script."""
    def replace(match: re.Match[str]) -> str:
        whole, _, fraction = _number(match[0]).partition(".")
        if int(whole) >= 10000 or len(fraction) > 2:
            raise RuntimeError("CONTENT_REPAIR_REQUIRED:unsupported_editorial_number_surface")
        words = _integer_words(int(whole))
        if fraction:
            # Match the existing final audit's strict German decimal contract.
            words += " Komma " + " ".join(_ONES[int(d)] for d in fraction)
        return words.replace("funf", "fünf").replace("zwolf", "zwölf").replace("dreissig", "dreißig")
    return re.sub(rf"(?<!\w){_NUMBER}(?!\w)", replace, str(script))


def compile_editorial_checkpoint(job: dict[str, Any], canonical_source: dict[str, Any] | None = None) -> dict[str, Any]:
    """Prepare a separate native narration checkpoint; never reuse old PASS flags.

    Media work is deliberately outside this pure compiler. The caller must bind
    this result to its authenticated parent checkpoint, rebuild every dependent
    stage, and obtain fresh final-media evidence before marking it publishable.
    """
    from tayvoriq_editorial_duration_v1 import duration_plan
    import tayvoriq_editorial_retention_v1 as retention_v5

    topic = str(job.get("topic") or "")
    target = int(job.get("target_duration") or 0)
    variants = job.get("variants") or {}
    if set(variants) != {"youtube_shorts", "tiktok"} or not topic or target <= 0:
        raise RuntimeError("EDITORIAL_CHECKPOINT_INVALID_PARENT")
    result: dict[str, Any] = {
        "version": "native-source-bound-editorial-checkpoint-v1",
        "compiler_version": "stuttgart-mietspiegel-source-compiler-v1",
        "topic": topic, "target_duration": target,
        "parent_job_sha256": sha256(job), "variants": {},
        "source_context_sha256_by_platform": {},
        "before_script_sha256_by_platform": {}, "after_script_sha256_by_platform": {},
        "required_invalidations": ["voice", "captions", "timing", "render", "preapproval_audit", "publication_audit", "platform_metadata"],
        "reuse_policy": "source_and_compatible_assets_only",
        "requires_fresh_media_and_audits": True,
    }
    for platform in sorted(variants):
        previous = variants[platform].get("text_package") or {}
        source = previous.get("source_context")
        if not isinstance(source, dict) or previous.get("topic", topic) != topic or int(previous.get("target_duration") or target) != target:
            raise RuntimeError("EDITORIAL_CHECKPOINT_PARENT_BINDING_MISMATCH")
        if canonical_source is not None and source != canonical_source:
            raise RuntimeError("EDITORIAL_CHECKPOINT_CANONICAL_SOURCE_MISMATCH")
        contract = derive_contract(source, topic)
        if not contract["applicable"] or contract["issues"]:
            raise RuntimeError("EDITORIAL_CHECKPOINT_SOURCE_UNSUPPORTED:" + ",".join(contract["issues"]))
        retention = source.get("retention_v5") or {}
        locked_retention = previous.get("retention_contract_v5") or {}
        if (locked_retention.get("contract_mode") != "native_v5"
                or locked_retention.get("source_context_sha256") != sha256(source)
                or locked_retention.get("topic") != topic
                or any(_clean(locked_retention.get(key)) != _clean(retention.get(key))
                       for key in ("primary_hook", "explanation_core", "surprise_or_reframe", "practical_relevance", "follow_reason", "cta_text"))):
            raise RuntimeError("EDITORIAL_CHECKPOINT_LOCKED_RETENTION_MISMATCH")
        explanation = _fold(retention.get("explanation_core"))
        practical = _clean(retention.get("practical_relevance"))
        action = _clean((source.get("fallback_editorial_answers") or {}).get("action_now"))
        if (not all(term in explanation for term in ("stadt", "mietverhaltnisse", "ausgewertet", "mietspiegel", "fortgeschrieben"))
                or not all(term in _fold(practical) for term in ("vergleich", "wohnung", "grosse", "ausstattung", "baujahr", "lage"))
                or action != "Vergleiche deine Nettokaltmiete mit der passenden Wohnungskategorie."):
            raise RuntimeError("EDITORIAL_CHECKPOINT_APPROVED_CONTEXT_UNSUPPORTED")
        cta_match = re.fullmatch(r"Folge TAYVORIQ (für .+)[.!?]", _clean(retention.get("cta_text")))
        if not cta_match:
            raise RuntimeError("EDITORIAL_CHECKPOINT_APPROVED_CTA_UNSUPPORTED")
        prefix = "Abonniere diesen Kanal" if platform == "youtube_shorts" else "Folge diesem Kanal"
        cta = prefix + " " + cta_match[1] + "."
        change, level, state = contract["claims"]
        decimal = lambda value: str(value).replace(".", ",")
        month = "März" if level["effective_month"] == "marz" else level["effective_month"].capitalize()
        chunks = [
            f"Stuttgarts Vergleichsmiete stieg binnen zwei Jahren um {decimal(change['quantity'])} Prozent.",
            f"Ab {month} {level['effective_year']} liegt die durchschnittliche Vergleichsmiete bei {decimal(level['quantity'])} Euro kalt pro Quadratmeter.",
            "Die Stadt hat Mietverhältnisse ausgewertet und den Mietspiegel fortgeschrieben.",
            f"Zum Vergleich: Baden-Württembergs Nettokaltmieten stiegen um {decimal(state['quantity'])} Prozent.",
            practical + " " + action,
            cta,
        ]
        script = " ".join(chunks)
        speech = spoken_text(script)
        duration = duration_plan(target, speech)
        if not duration["minimum_words"] <= duration["word_count"] <= duration["maximum_words"]:
            raise RuntimeError("EDITORIAL_CHECKPOINT_SOURCE_CANNOT_MEET_DURATION_BUDGET")
        previous_scenes = previous.get("scenes") if isinstance(previous.get("scenes"), list) else []
        roles = ("main_claim", "value_and_effective_date", "source_methodology", "state_comparison", "viewer_comparison", "platform_cta")
        package: dict[str, Any] = {
            "topic": topic, "title": topic, "platform": platform,
            "language": str(job.get("language") or "Deutsch"), "target_duration": target,
            "category": previous.get("category") or "business_economy",
            "script": script, "script_body": " ".join(chunks[:-1]), "hook": chunks[0], "cta": cta,
            "source_context": copy.deepcopy(source), "pronunciation_map": {},
            "retention_contract_v5": copy.deepcopy(locked_retention), "retention_contract_locked": True,
            "editorial_spoken_text": speech, "editorial_duration_contract": duration,
            "scenes": [{"spoken_chunk": chunk, "editorial_role": roles[index], "overlay_text": "",
                        "visual_query": str(previous_scenes[index].get("visual_query") or "") if index < len(previous_scenes) and isinstance(previous_scenes[index], dict) else "Stuttgart Germany residential apartment buildings rental housing"}
                       for index, chunk in enumerate(chunks)],
        }
        # Preserve constraints, never old gate verdicts, counts or media proofs.
        media_policy = {key: copy.deepcopy(previous[key]) for key in _MEDIA_POLICY_INPUTS if key in previous}
        package.update(media_policy)
        evidence = enforce_spoken_claims(package)
        if not evaluate_spoken_claims(package, speech)["passed"]:
            raise RuntimeError("EDITORIAL_CHECKPOINT_NUMBER_EXPANSION_CHANGED_CLAIMS")
        before = sha256(str(previous.get("script") or ""))
        package["editorial_checkpoint_contract"] = {
            "version": result["version"], "compiler_version": result["compiler_version"],
            "topic": topic, "platform": platform, "target_duration_seconds": target,
            "source_context_sha256": contract["source_context_sha256"],
            "before_script_sha256": before, "script_sha256": sha256(script),
            "spoken_text_sha256": sha256(speech), "claims_sha256": sha256(contract),
            "duration_contract_sha256": sha256(duration),
            "media_policy_inputs_sha256": sha256(media_policy),
        }
        fresh_retention = retention_v5.validate_package(package)
        for gate_name in ("follow_conversion_gate", "return_viewer_gate", "story_depth_gate"):
            gate = fresh_retention.get(gate_name) or {}
            if gate.get("result") != "PASS":
                raise RuntimeError("EDITORIAL_CHECKPOINT_RETENTION_NOT_PASSED:" + gate_name)
            package[gate_name] = gate
        package.update(build_editorial_platform_metadata(package))
        result["variants"][platform] = {"text_package": package, "claim_evidence": evidence, "duration_contract": duration}
        result["source_context_sha256_by_platform"][platform] = contract["source_context_sha256"]
        result["before_script_sha256_by_platform"][platform] = before
        result["after_script_sha256_by_platform"][platform] = sha256(script)
    if len(set(result["source_context_sha256_by_platform"].values())) != 1:
        raise RuntimeError("EDITORIAL_CHECKPOINT_PLATFORMS_HAVE_DIFFERENT_APPROVED_SOURCES")
    return result


def build_editorial_platform_metadata(package: dict[str, Any]) -> dict[str, Any]:
    """Build descriptions from this script and its unchanged source links."""
    enforce_spoken_claims(package)
    source = package["source_context"]
    links = "\n".join(str(item["url"]) for item in source["sources"])
    tags = ["#Stuttgart", "#Mietspiegel", "#Wohnen"]
    return {
        "youtube_metadata": {"title": package["title"],
                             "description": package["script"] + "\n\nQuellen:\n" + links + "\n\n" + " ".join([*tags, "#Shorts"]),
                             "hashtags": [*tags, "#Shorts"]},
        "tiktok_metadata": {"caption": package["hook"] + " " + package["cta"] + " " + " ".join(tags), "hashtags": tags},
    }


def build_editorial_quality_report(package: dict[str, Any]) -> dict[str, Any]:
    """Re-evaluate native text preflight; this is not a media/publication PASS."""
    from tayvoriq_editorial_duration_v1 import duration_plan
    import tayvoriq_editorial_retention_v1 as retention_v5

    evidence = evaluate_spoken_claims(package)
    issues = list(evidence["issues"])
    script = str(package.get("script") or "")
    speech = spoken_text(script)
    plan = duration_plan(package.get("target_duration"), speech)
    contract = package.get("editorial_checkpoint_contract") or {}
    claims = derive_contract(package.get("source_context") or {}, str(package.get("topic") or ""))
    expected = {
        "version": "native-source-bound-editorial-checkpoint-v1", "compiler_version": "stuttgart-mietspiegel-source-compiler-v1",
        "topic": package.get("topic"), "platform": package.get("platform"),
        "target_duration_seconds": package.get("target_duration"),
        "source_context_sha256": sha256(package.get("source_context") or {}),
        "script_sha256": sha256(script), "spoken_text_sha256": sha256(speech),
        "claims_sha256": sha256(claims), "duration_contract_sha256": sha256(plan),
        "media_policy_inputs_sha256": sha256({key: package[key] for key in _MEDIA_POLICY_INPUTS if key in package}),
    }
    if any(contract.get(key) != value for key, value in expected.items()):
        issues.append("native_editorial_package_binding_mismatch")
    if package.get("editorial_spoken_text") != speech or package.get("editorial_duration_contract") != plan:
        issues.append("native_editorial_spoken_or_duration_contract_mismatch")
    if not plan["minimum_words"] <= plan["word_count"] <= plan["maximum_words"]:
        issues.append("native_editorial_word_budget")
    scenes = package.get("scenes") or []
    if len(scenes) != 6 or " ".join(str(item.get("spoken_chunk") or "") for item in scenes) != script:
        issues.append("native_editorial_scene_script_mismatch")
    platform = package.get("platform")
    prefix = "Abonniere diesen Kanal " if platform == "youtube_shorts" else "Folge diesem Kanal "
    cta = str(package.get("cta") or "")
    if platform not in {"youtube_shorts", "tiktok"} or not cta.startswith(prefix) or not script.endswith(cta):
        issues.append("native_editorial_platform_cta_mismatch")
    if str(package.get("language") or "").casefold() not in {"de", "deutsch", "german"}:
        issues.append("native_editorial_language_mismatch")
    retention = retention_v5.validate_package(package)
    for gate in ("follow_conversion_gate", "return_viewer_gate", "story_depth_gate"):
        if (retention.get(gate) or {}).get("result") != "PASS":
            issues.append("native_editorial_retention:" + gate)
    return {"passed": not issues, "issues": issues, "quality_version": "native-source-bound-editorial-preflight-v1",
            "evidence_stage": "text_preflight_only", "script_sha256": sha256(script), "spoken_text_sha256": sha256(speech),
            "word_count": plan["word_count"], "target_word_range": [plan["minimum_words"], plan["maximum_words"]],
            "spoken_claim_contract": evidence, "retention_gates": retention, "duration_contract": plan,
            "media_and_publication_audits_still_required": True, "quality_gates_weakened": False}
