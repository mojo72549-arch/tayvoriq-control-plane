"""Pure retention checks shared by editorial admission and the private worker.

Checks match the production e402a8a retention gates. CTA history is an explicit
input, never an ambient runner variable, so the compiled plan is deterministic.
These metadata checks never replace the separate actual spoken-claim contract.
"""
from __future__ import annotations
import re
from typing import Any

CTA_TYPES = {"CURIOSITY", "EXPERTISE", "COMMUNITY", "SERIES", "DISCUSSION", "IDENTITY"}

OPEN_LOOP_STATUSES = {"NONE", "SOFT", "HARD"}

HARD_QUEUE_STATES = {"PLANNED", "QUEUED", "READY"}

_GENERIC_CTA = (
    r"^bitte\s+(?:jetzt\s+)?abonnier(?:e|t|en)?[.!]?$",
    r"^abonnier(?:e|t|en)?\s+(?:uns|den kanal)?[.!]?$",
    r"^folge\s+(?:uns|mir)?[.!]?$",
    r"^follow\s+(?:us|me)?[.!]?$",
)

def clean(value: Any, limit: int = 1600) -> str:
    return " ".join(str(value or "").split()).strip()[:limit]

def is_generic_cta(value: Any) -> bool:
    text = clean(value).casefold()
    if not text:
        return True
    return any(re.fullmatch(pattern, text, flags=re.I) for pattern in _GENERIC_CTA)

def _word_count(value: Any) -> int:
    return len(re.findall(r"\b[\wÄÖÜäöüß-]+\b", clean(value)))

def _token_set(value: Any) -> set[str]:
    return {
        token.casefold()
        for token in re.findall(r"\b[\wÄÖÜäöüß-]{4,}\b", clean(value))
    }

def _token_overlap(a: Any, b: Any) -> float:
    left, right = _token_set(a), _token_set(b)
    if not left or not right:
        return 0.0
    return len(left & right) / max(1, len(left | right))

def story_depth_gate(contract: dict[str, Any]) -> dict[str, Any]:
    """Reject metadata-complete but editorially shallow V5 stories.

    Presence alone is not enough. A publishable short needs a real hook, a
    question, a causal explanation, a distinct reframe, concrete relevance and
    a specific follow promise. Native V5 requests are held to this stronger gate;
    legacy packages stay compatible.
    """
    if clean(contract.get("contract_mode")) == "legacy_compatibility":
        return {"result": "NOT_APPLICABLE", "repair": None, "issues": []}

    issues: list[str] = []
    minimum_words = {
        "primary_hook": 8,
        "viewer_question": 7,
        "explanation_core": 14,
        "surprise_or_reframe": 12,
        "practical_relevance": 9,
        "follow_reason": 10,
    }
    for field, minimum in minimum_words.items():
        if _word_count(contract.get(field)) < minimum:
            issues.append(f"{field}_too_thin")

    if "?" not in clean(contract.get("viewer_question")):
        issues.append("viewer_question_not_explicit")
    if _token_overlap(contract.get("primary_hook"), contract.get("explanation_core")) > 0.78:
        issues.append("hook_repeats_explanation")
    if _token_overlap(contract.get("explanation_core"), contract.get("surprise_or_reframe")) > 0.72:
        issues.append("reframe_repeats_explanation")
    if _token_overlap(contract.get("practical_relevance"), contract.get("follow_reason")) > 0.80:
        issues.append("follow_reason_repeats_relevance")

    body = clean(contract.get("approved_story_body"), 4000)
    version = int(contract.get("editorial_story_contract_version") or 0)
    if version >= 3:
        sentences = [
            item.strip()
            for item in re.split(r"(?<=[.!?])\s+", body)
            if item.strip()
        ]
        if _word_count(body) < 55:
            issues.append("approved_story_body_too_short")
        if len(sentences) < 5:
            issues.append("approved_story_body_too_few_beats")
        if not any(char.isdigit() for char in body) and clean(contract.get("trend_scope")).casefold() == "business_economy":
            issues.append("business_story_missing_concrete_number")

    return {
        "result": "PASS" if not issues else "REWRITE_REQUIRED",
        "repair": None if not issues else "SCRIPT_RETENTION_REWRITE",
        "issues": issues,
    }

def _same_cta(a: Any, b: Any) -> bool:
    return bool(clean(a) and clean(a).casefold() == clean(b).casefold())

def follow_conversion_gate(contract: dict[str, Any], previous_cta: str = "") -> dict[str, Any]:
    sensitive = bool(contract.get("sensitive_story"))
    cta = clean(contract.get("cta_text"))
    if sensitive and not cta:
        return {"result": "NOT_APPLICABLE", "repair": None, "issues": [], "reason": "sensitive_story_cta_skipped"}

    issues: list[str] = []
    follow_reason = clean(contract.get("follow_reason"))
    status = clean(contract.get("open_loop_status")).upper() or "NONE"
    cta_type = clean(contract.get("cta_type")).upper()
    next_episode = clean(contract.get("next_episode_candidate"))
    queue_state = clean(contract.get("next_episode_queue_status")).upper()
    previous = clean(previous_cta)

    if is_generic_cta(cta):
        issues.append("generic_cta")
    if len(follow_reason.split()) < 5:
        issues.append("missing_or_generic_follow_reason")
    if cta_type not in CTA_TYPES:
        issues.append("invalid_cta_type")
    if status not in OPEN_LOOP_STATUSES:
        issues.append("invalid_open_loop_status")
    if status == "HARD":
        if not next_episode:
            issues.append("hard_open_loop_without_next_episode")
        if queue_state not in HARD_QUEUE_STATES:
            issues.append("hard_open_loop_without_planned_queue")
    if "morgen zeigen wir" in clean(contract.get("open_loop")).casefold() and status != "HARD":
        issues.append("false_tomorrow_promise")
    if _same_cta(cta, previous):
        issues.append("repeated_cta_wording")
    episode = contract.get("episode_number")
    if episode and not clean(contract.get("series_id")):
        issues.append("episode_number_without_real_series")

    if not issues:
        return {"result": "PASS", "repair": None, "issues": []}
    if any("open_loop" in issue or issue == "false_tomorrow_promise" for issue in issues):
        repair = "OPEN_LOOP_REWRITE_REQUIRED"
    elif "episode_number_without_real_series" in issues:
        repair = "SERIES_METADATA_REPAIR"
    elif "generic_cta" in issues or "repeated_cta_wording" in issues:
        repair = "CTA_REWRITE_REQUIRED"
    else:
        repair = "FOLLOW_CONVERSION_FAILED"
    return {"result": "REWRITE_REQUIRED", "repair": repair, "issues": issues}

def return_viewer_gate(contract: dict[str, Any]) -> dict[str, Any]:
    if bool(contract.get("sensitive_story")) and not clean(contract.get("cta_text")):
        return {"result": "NOT_APPLICABLE", "issues": []}
    issues: list[str] = []
    if not clean(contract.get("series_name")) and len(clean(contract.get("follow_reason")).split()) < 5:
        issues.append("missing_series_or_topic_promise")
    cta = clean(contract.get("cta_text"))
    if cta and "tayvoriq" not in cta.casefold():
        issues.append("brand_identity_not_explicit")
    if clean(contract.get("open_loop_status")).upper() == "HARD":
        if not clean(contract.get("next_episode_candidate")):
            issues.append("false_hard_open_loop")
        if clean(contract.get("next_episode_queue_status")).upper() not in HARD_QUEUE_STATES:
            issues.append("hard_open_loop_queue_not_proven")
    return {"result": "PASS" if not issues else "IMPROVE", "issues": issues}

def validate_package(package: dict[str, Any]) -> dict[str, Any]:
    contract = package.get("retention_contract_v5")
    if not isinstance(contract, dict):
        raise RuntimeError("EDITORIAL_RETENTION_CONTRACT_MISSING")
    return {
        "follow_conversion_gate": follow_conversion_gate(contract),
        "return_viewer_gate": return_viewer_gate(contract),
        "story_depth_gate": story_depth_gate(contract),
    }
