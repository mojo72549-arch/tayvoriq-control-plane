"""Versioned story requests and scene contracts used by both control channels."""
from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from pathlib import Path
from urllib.parse import urlparse

PROFILE = "story_explainer_v1"
MIN_SECONDS, MAX_SECONDS = 90, 150
BEATS = {"hook", "setup", "obstacle", "turn", "answer", "present", "closing"}
VISUALS = {"clocks", "railway", "sun", "timeline", "route", "document"}


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def require(condition, code):
    if not condition:
        raise ValueError(code)


def validate_plan(plan):
    require(isinstance(plan, dict) and plan.get("profile") == PROFILE, "STORY_PROFILE_INVALID")
    target = plan.get("target_duration")
    require(type(target) is int and MIN_SECONDS <= target <= MAX_SECONDS, "STORY_DURATION_INVALID")
    sources = plan.get("sources", [])
    require(len(sources) >= 2 and all(urlparse(s.get("url", "")).scheme == "https"
            and s.get("publisher") and s.get("supports") for s in sources), "STORY_SOURCES_REQUIRED")
    require(len({s.get("reporting_origin", s["publisher"]) for s in sources}) >= 2,
            "STORY_INDEPENDENT_SOURCES_REQUIRED")
    claims = {c["id"]: c for c in plan.get("claims", [])}
    require(claims and all(c.get("text") and c.get("source_ids")
            and all(type(i) is int and 0 <= i < len(sources) for i in c["source_ids"])
            for c in claims.values()), "STORY_CLAIM_EVIDENCE_REQUIRED")
    scenes = plan.get("scenes", [])
    require(8 <= len(scenes) <= 24, "STORY_SCENE_COUNT_INVALID")
    require({s.get("beat") for s in scenes} >= BEATS, "STORY_NARRATIVE_INCOMPLETE")
    require(len({s.get("id") for s in scenes}) == len(scenes), "STORY_SCENE_IDS_INVALID")
    for scene in scenes:
        require(re.fullmatch(r"[a-z0-9_-]{1,40}", str(scene.get("id", ""))), "STORY_SCENE_ID_INVALID")
        require(scene.get("visual") in VISUALS and scene.get("spoken") and scene.get("caption"),
                "STORY_SCENE_INCOMPLETE")
        require(all(c in claims for c in scene.get("claim_ids", [])), "STORY_SCENE_CLAIM_INVALID")
        require(scene.get("claim_ids") or scene.get("beat") in {"hook", "closing"},
                "STORY_SCENE_UNSOURCED")
        require(len(scene["caption"]) <= 65, "STORY_CALLOUT_TOO_LONG")
        if scene['visual'] in {'document','timeline'}:
            graphic=scene.get('graphic') or {}
            require(all(isinstance(graphic.get(key),str) and 0<len(graphic[key])<=limit
                        for key,limit in [('heading',26),('date',22),('detail',40)]),
                    'STORY_GRAPHIC_CONTENT_INVALID')
        if scene.get("pexels_queries"):
            require(scene.get("stock_illustration") is True and scene.get("visual_subject"),
                    "STORY_STOCK_CONTEXT_REQUIRED")
    text = " ".join(s["spoken"] for s in scenes)
    words = len(re.findall(r"\b\w+\b", text))
    require(target * 1.65 <= words <= target * 2.7, "STORY_WORD_BUDGET_INVALID")
    require(plan.get("language") == "de" and plan.get("title"), "STORY_LANGUAGE_OR_TITLE_INVALID")
    return {"passed": True, "word_count": words, "plan_sha256": digest(plan)}


def make_request(plan, *, action_id, actor, approved_at, telegram_message_id=None):
    validate_plan(plan)
    require(re.fullmatch(r"[A-Za-z0-9_-]{8,64}", str(action_id)), "STORY_ACTION_INVALID")
    require(actor in {"control_center", "telegram_callback", "chat_direct_user_authorization"},
            "STORY_APPROVAL_ORIGIN_INVALID")
    if actor == "telegram_callback":
        require(type(telegram_message_id) is int and telegram_message_id > 0, "STORY_TELEGRAM_APPROVAL_REQUIRED")
    source = {"story_plan": deepcopy(plan), "sources": deepcopy(plan["sources"]),
              "independent_news_count": len(plan["sources"]), "verified_at": plan["verified_at"],
              "quality_gates_weakened": False}
    first = plan["scenes"][0]["spoken"]
    present = " ".join(scene['spoken'] for scene in plan['scenes'] if scene['beat']=='present')
    answers = dict(zip(("what_happened", "why_happening", "who_is_affected", "personal_impact", "action_now"),
                      [plan["title"], plan["claims"][0]["text"],
                       "Menschen, deren Alltag mit dem beschriebenen Thema verbunden ist.",
                       present, plan["scenes"][-1]["spoken"]]))
    source["fallback_editorial_answers"] = answers
    from tayvoriq_orchestration_contract import contract_hash, validate
    request = {"request_id": "story-" + action_id, "status": "APPROVED", "source": "story_topic_approval",
               "approved_via": actor, "approval_key": "story:" + actor + ":" + action_id,
               "approved_at": approved_at, "telegram_message_id": telegram_message_id,
               "selection_id": plan["episode_id"], "trend_id": "1", "topic": plan["title"],
               "trend_scope": "world_society", "language": "Deutsch", "platform": "youtube_tiktok",
               "mode": "full", "target_duration": plan["target_duration"],
               "production_profile": PROFILE, "story_plan_sha256": digest(plan),
               "approval_required_before_youtube_publish": True, "tiktok_delivery": "telegram_manual",
               "content_angle": plan["question"], "source_context": source,
               "source_context_sha256": digest(source), "primary_hook": first,
               "state_history": [{"state": "APPROVED", "at": approved_at, "actor": actor}]}
    request["contract_sha256"] = contract_hash(request)
    validate(request, require_claimable=True)
    return request


def validate_request(request):
    require(request.get("production_profile") == PROFILE, "STORY_REQUEST_PROFILE_INVALID")
    plan = request.get("source_context", {}).get("story_plan")
    validate_plan(plan)
    require(request.get("story_plan_sha256") == digest(plan)
            and request.get("source_context_sha256") == digest(request["source_context"])
            and request.get("target_duration") == plan["target_duration"]
            and request.get("topic") == plan["title"], "STORY_REQUEST_BINDING_CHANGED")
    return plan


def catalog(root=Path("config/story-episodes")):
    episodes = []
    for path in sorted(root.glob("*.json")):
        plan = json.loads(path.read_text())
        validate_plan(plan)
        episodes.append(plan)
    return episodes


def approved_story(request):
    if request.get("production_profile") != PROFILE:
        return False
    try:
        validate_request(request)
        return (request.get("source") == "story_topic_approval"
                and request.get("approved_via") in {"control_center", "telegram_callback", "chat_direct_user_authorization"}
                and request.get("approval_key", "").startswith("story:" + request["approved_via"] + ":"))
    except (ValueError, KeyError, TypeError):
        return False
