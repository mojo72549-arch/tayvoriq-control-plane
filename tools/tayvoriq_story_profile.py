"""Versioned story requests and scene contracts used by both control channels."""
from __future__ import annotations

import hashlib
import json
import math
import re
from copy import deepcopy
from pathlib import Path
from urllib.parse import urlparse

PROFILE = "story_explainer_v1"
MIN_SECONDS, MAX_SECONDS = 90, 150
BEATS = {"hook", "setup", "obstacle", "turn", "answer", "present", "closing"}
VISUALS = {"clocks", "railway", "sun", "timeline", "route", "document", "archive"}
LOCAL_ILLUSTRATIONS = {'coast', 'objective', 'identity', 'pockets', 'letters', 'diversion', 'landing', 'radar'}


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def require(condition, code):
    if not condition:
        raise ValueError(code)


def stuttgart_documentary_short(plan):
    return (isinstance(plan, dict)
            and ((plan.get("episode_id") == "stuttgart-dreischienengleis"
                  and plan.get("format") == "stuttgart_documentary_short_v1")
                 or (plan.get("format") == "licensed_documentary_short_v1"
                     and bool(re.fullmatch(r'[a-z0-9-]{3,60}', str(plan.get('episode_id', '')))))))


def validate_plan(plan):
    require(isinstance(plan, dict) and plan.get("profile") == PROFILE, "STORY_PROFILE_INVALID")
    target = plan.get("target_duration")
    short = stuttgart_documentary_short(plan)
    lower, upper = (45, 60) if short else (MIN_SECONDS, MAX_SECONDS)
    require(type(target) is int and lower <= target <= upper, "STORY_DURATION_INVALID")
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
    if short:
        sequence = [s.get('beat') for s in scenes]
        narrative = (5 <= len(scenes) <= 10 and sequence[0] == 'hook' and sequence[-1] == 'present'
                     and {'hook', 'setup', 'answer', 'present'} <= set(sequence))
        if plan.get('format') == 'stuttgart_documentary_short_v1':
            narrative = sequence == ["hook", "setup", "obstacle", "answer", "present"]
        require(narrative
                and len(plan["sources"]) >= 3 and bool(plan.get("media_credits")), "STUTTGART_EDITORIAL_BRIEF_INCOMPLETE")
    else:
        require(8 <= len(scenes) <= 24, "STORY_SCENE_COUNT_INVALID")
        require({s.get("beat") for s in scenes} >= BEATS, "STORY_NARRATIVE_INCOMPLETE")
    require(len({s.get("id") for s in scenes}) == len(scenes), "STORY_SCENE_IDS_INVALID")
    for scene in scenes:
        require(re.fullmatch(r"[a-z0-9_-]{1,40}", str(scene.get("id", ""))), "STORY_SCENE_ID_INVALID")
        require((scene.get("visual") in VISUALS or (short and scene.get("visual") in {"factory","portrait","document_photo","architecture"}))
                and scene.get("spoken") and scene.get("caption"),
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
        if scene['visual']=='archive':
            asset=scene.get('archive_asset') or {}
            audit=asset.get('independent_audit') or {}
            require(asset.get('media_source')=='dvids' and asset.get('additional_cost_eur')==0
                and asset.get('license')=='Public Domain' and asset.get('license_url')=='https://www.dvidshub.net/about/copyright'
                and urlparse(asset.get('url','')).hostname=='d34w7g4gy10iej.cloudfront.net'
                and urlparse(asset.get('source_url','')).hostname=='www.dvidshub.net'
                and re.fullmatch('[a-f0-9]{64}',asset.get('sha256',''))
                and audit.get('asset_sha256')==asset['sha256'] and audit.get('scene_id')==scene['id']
                and audit.get('origin')=='independent_visual_review'
                and len(set(audit.get('frame_sha256',[])))>=3
                and audit.get('historical_context_checked') is True
                and asset.get('segments') and all(type(s.get('start')) in (int,float)
                    and type(s.get('end')) in (int,float) and math.isfinite(s['start'])
                    and math.isfinite(s['end']) and 0<=s['start']<s['end'] for s in asset['segments']),
                'STORY_ARCHIVE_EVIDENCE_REQUIRED')
    text = " ".join(s["spoken"] for s in scenes)
    words = len(re.findall(r"\b\w+\b", text))
    require(target * 1.65 <= words <= target * 2.7, "STORY_WORD_BUDGET_INVALID")
    require(plan.get("language") == "de" and plan.get("title"), "STORY_LANGUAGE_OR_TITLE_INVALID")
    return {"passed": True, "word_count": words, "plan_sha256": digest(plan)}


def make_request(plan, *, action_id, actor, approved_at, telegram_message_id=None):
    validate_plan(plan)
    from tayvoriq_story_editorial_policy import require_new_story_fit
    require_new_story_fit(plan, approved_at)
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
    if plan.get('production_route'):
        request['series_pilot_route']=deepcopy(plan['production_route'])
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
        # Fiction shares the directory and is never an eligible factual explainer.
        if (isinstance(plan, dict) and plan.get('profile') == 'everyday_fiction_v1'
                and plan.get('content_type') == 'fiction'):
            continue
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


def verified_series_pilot(request):
    """Admit a series episode through its own verified media route."""
    plan=validate_request(request)
    route=request.get('series_pilot_route') or {}
    receipt=route.get('verification_receipt') or {}
    if stuttgart_documentary_short(plan):
        payload = {key:value for key,value in plan.items() if key != "production_route"}
        require(plan.get("production_route") == route and approved_story(request)
                and route.get("schema") == "tayvoriq-licensed-documentary-short-v1"
                and route.get("state") == "LICENSED_DOCUMENTARY_SHORT_VERIFIED"
                and route.get("additional_cost_budget_eur") == 0
                and route.get("contract_tests_passed") is True
                and route.get("ffmpeg_smoke_passed") is True
                and re.fullmatch(r"[a-f0-9]{40}", route.get("implementation_sha", ""))
                and type(route.get("verification_run_id")) is int and route["verification_run_id"] > 0
                and receipt.get("tested_sha") == route["implementation_sha"]
                and receipt.get("run_id") == route["verification_run_id"]
                and receipt.get("state") == route["state"]
                and receipt.get("plan_sha256") == digest(payload)
                and receipt.get("quality_gates_weakened") is False
                and receipt.get("verified_visual_scenes") == len(plan["scenes"])
                and receipt.get("postmux_verified") is True, "STUTTGART_DOCUMENTARY_SHORT_NOT_VERIFIED")
        return dict(enabled=True, contract_tests_passed=True, implementation_sha=route["implementation_sha"])
    episode_id, episode_number = plan.get('episode_id'), plan.get('episode_number')
    original_pilot = episode_id == 'geisterarmee' and episode_number == 1
    follow_up = (type(episode_number) is int and episode_number > 1
                 and bool(re.fullmatch(r'[a-z0-9-]{3,40}', str(episode_id or ''))))
    scenes = plan['scenes']
    archival = (route.get('schema') == 'tayvoriq-archival-pilot-route-v1'
                and route.get('state') == 'ARCHIVAL_PIPELINE_VERIFIED'
                and all(scene['visual'] == 'archive' for scene in scenes))
    manifest = (plan.get('recorded_narration') or {}).get('manifest_sha256', '')
    illustrated = (follow_up and route.get('schema') == 'tayvoriq-local-illustration-route-v1'
                   and route.get('state') == 'LOCAL_ILLUSTRATION_PIPELINE_VERIFIED'
                   and receipt.get('schema') == 'tayvoriq-local-illustration-verification-v1'
                   and plan.get('narration_profile') == 'de-recorded-narrator-v1'
                   and isinstance(manifest, str)
                   and bool(re.fullmatch(r'[a-f0-9]{64}', manifest))
                   and receipt.get('recording_manifest_sha256') == manifest
                   and receipt.get('verified_visual_scenes') == len(scenes)
                   and all(isinstance(scene.get('local_illustration'), str)
                           and scene['local_illustration'] in LOCAL_ILLUSTRATIONS
                           and scene['visual'] != 'archive' and not scene.get('pexels_queries')
                           for scene in scenes))
    require(plan.get('production_route')==route and plan.get('series_id')=='unglaublich-aber-passiert'
        and (original_pilot or follow_up)
        and approved_story(request)
        and (archival or illustrated)
        and route.get('contract_tests_passed') is True and route.get('ffmpeg_smoke_passed') is True
        and route.get('additional_cost_budget_eur')==0
        and re.fullmatch('[a-f0-9]{40}',route.get('implementation_sha',''))
        and type(route.get('verification_run_id')) is int and route['verification_run_id']>0
        and receipt.get('state')==route.get('state')
        and receipt.get('tested_sha')==route['implementation_sha']
        and receipt.get('run_id')==route['verification_run_id'], 'STORY_SERIES_PILOT_NOT_VERIFIED')
    if not original_pilot:
        require(receipt.get('episode_id')==episode_id
            and receipt.get('quality_gates_weakened') is False
            and receipt.get('plan_sha256')==digest({key:value for key,value in plan.items() if key!='production_route'}),
            'STORY_SERIES_PILOT_NOT_VERIFIED')
    return dict(enabled=True,contract_tests_passed=True,implementation_sha=route['implementation_sha'])
