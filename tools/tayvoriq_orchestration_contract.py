#!/usr/bin/env python3
"""Fail-closed orchestration contract for TAYVORIQ.

This module is intentionally dependency-free so the control-plane can validate
approval -> claim -> dispatch transitions before any media production starts.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import tayvoriq_retention_v5 as retention_v5
from tayvoriq_scheduled_render import SOURCE, scheduled_authority
from tayvoriq_chat_direct_approval_v1 import authorized_for_review

CLAIMABLE = {"APPROVED", "TREND_APPROVED", "READY_FOR_PRODUCTION"}
ALL_STATES = CLAIMABLE | {"DISPATCHING", "DISPATCHED", "DISPATCH_FAILED"}
SCOPES = {
    "auto_scope",
    "technology_ai",
    "technology_robotics_bw",
    "business_economy",
    "world_society",
    "sports",
    "creator_media",
    "mobility_energy",
    "science_future",
}
EXECUTION_MODES = {"full", "quality_gate_only"}
TRANSITIONS = {
    "APPROVED": {"DISPATCHING"},
    "TREND_APPROVED": {"DISPATCHING"},
    "READY_FOR_PRODUCTION": {"DISPATCHING"},
    "DISPATCHING": {"DISPATCHED", "DISPATCH_FAILED"},
    "DISPATCH_FAILED": {"APPROVED"},
    "DISPATCHED": set(),
}
IMMUTABLE_FIELDS = (
    "request_id",
    "trend_id",
    "topic",
    "trend_scope",
    "language",
    "platform",
    "target_duration",
    "approval_required_before_youtube_publish",
    "approval_key",
    "mode",
)
V5_IMMUTABLE_FIELDS = (
    "retention_contract_version",
    "content_angle",
    "series_id",
    "series_name",
    "episode_id",
    "episode_number",
    "continuity_hook",
    "next_episode_candidate",
    "next_episode_queue_status",
    "primary_hook",
    "viewer_question",
    "explanation_core",
    "surprise_or_reframe",
    "practical_relevance",
    "follow_reason",
    "open_loop",
    "open_loop_status",
    "cta_type",
    "cta_text",
    "retention_contract_sha256",
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_iso(value: str) -> None:
    datetime.fromisoformat(value.replace("Z", "+00:00"))


def contract_hash(data: dict) -> str:
    fields = IMMUTABLE_FIELDS
    if data.get("source_context_sha256"):
        fields = fields + ("source_context_sha256",)
    if str(data.get("retention_contract_version") or "").strip() == "v5":
        fields = fields + V5_IMMUTABLE_FIELDS
    if data.get('source') == 'chat_direct_user_authorization':
        fields = fields + ('source', 'selection_id', 'slot', 'tiktok_delivery', 'telegram_message_id')
    if data.get("source") == SOURCE:
        fields += ("source", "approved_via", "approved_at", "selection_id", "slot", "scheduled_research", "tiktok_delivery", "telegram_message_id")
    if data.get("production_profile"):
        fields += ("production_profile", "story_plan_sha256", "source", "approved_via", "approved_at")
    payload = {k: data.get(k) for k in fields}
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def validate(data: dict, *, require_claimable: bool = False) -> None:
    errors: list[str] = []
    request_id = str(data.get("request_id") or "").strip()
    status = str(data.get("status") or "").upper().strip()
    trend_id = str(data.get("trend_id") or "").strip()
    topic = str(data.get("topic") or "").strip()
    scope = str(data.get("trend_scope") or "").strip()
    language = str(data.get("language") or "").strip()
    platform = str(data.get("platform") or "").strip()
    approval_key = str(data.get("approval_key") or "").strip()
    mode = str(data.get("mode") or "").strip()

    if not request_id:
        errors.append("missing request_id")
    if status not in ALL_STATES:
        errors.append(f"invalid status={status!r}")
    if require_claimable and status not in CLAIMABLE:
        errors.append(f"status is not claimable: {status!r}")
    if trend_id not in {"1", "2", "3", "4", "5"}:
        errors.append(f"invalid trend_id={trend_id!r}")
    if not topic:
        errors.append("missing topic")
    if scope not in SCOPES:
        errors.append(f"invalid trend_scope={scope!r}")
    if language not in {"Deutsch", "de"}:
        errors.append(f"invalid language={language!r}")
    if platform != "youtube_tiktok":
        errors.append(f"invalid platform={platform!r}")
    if mode not in EXECUTION_MODES:
        errors.append(f"invalid mode={mode!r}")
    if data.get("approval_required_before_youtube_publish") is not True:
        errors.append("youtube approval gate must be true")
    try:
        duration = int(data.get("target_duration"))
        story = data.get("production_profile") == "story_explainer_v1"
        from tayvoriq_story_profile import stuttgart_documentary_short
        short = story and stuttgart_documentary_short((data.get("source_context") or {}).get("story_plan"))
        lower, upper = (45, 60) if short else (90, 150) if story else (35, 60)
        if duration < lower or duration > upper:
            errors.append(f"target_duration out of range: {duration}")
    except Exception:
        errors.append("target_duration must be an integer")
    if data.get("production_profile"):
        from tayvoriq_story_profile import validate_request
        try:
            validate_request(data)
        except ValueError as error:
            errors.append(str(error))
    if not approval_key:
        errors.append("missing approval_key")
    if data.get('source') == SOURCE and not scheduled_authority(data):
        errors.append('scheduled review authority invalid')
    if data.get('source') == 'chat_direct_user_authorization' and not authorized_for_review(data):
        errors.append('direct user approval provenance invalid')
    approved_at = str(data.get("approved_at") or "").strip()
    if status in CLAIMABLE | {"DISPATCHING", "DISPATCHED"}:
        if not approved_at:
            errors.append("missing approved_at")
        else:
            try:
                parse_iso(approved_at)
            except Exception:
                errors.append(f"invalid approved_at={approved_at!r}")

    expected = contract_hash(data)
    actual = str(data.get("contract_sha256") or "").strip()
    if actual != expected:
        errors.append("contract_sha256 mismatch")

    if str(data.get("retention_contract_version") or "").strip() == "v5":
        v5_contract = {key: data.get(key) for key in retention_v5.REQUEST_FIELDS}
        v5_contract["next_episode_queue_status"] = data.get("next_episode_queue_status")
        follow = retention_v5.evaluate_follow_conversion(
            v5_contract,
            sensitive_story=bool(data.get("sensitive_story")),
        )
        if follow.get("result") == "REWRITE_REQUIRED":
            errors.append(
                "v5 follow conversion invalid: "
                + ",".join(str(item) for item in follow.get("issues") or [])
            )
        expected_retention_hash = retention_v5.json_sha256({
            **{key: data.get(key) for key in retention_v5.REQUEST_FIELDS},
            "next_episode_queue_status": data.get("next_episode_queue_status"),
        })
        if str(data.get("retention_contract_sha256") or "") != expected_retention_hash:
            errors.append("retention_contract_sha256 mismatch")

    source_context = data.get("source_context")
    source_sha256 = str(data.get("source_context_sha256") or "").strip()
    if source_context is not None or source_sha256:
        if not isinstance(source_context, dict) or not source_context:
            errors.append("source_context must be a non-empty object")
        elif not source_sha256:
            errors.append("missing source_context_sha256")
        else:
            raw = json.dumps(
                source_context,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            if hashlib.sha256(raw).hexdigest() != source_sha256:
                errors.append("source_context_sha256 mismatch")

    history = data.get("state_history")
    if not isinstance(history, list) or not history:
        errors.append("missing state_history")
    elif str(history[-1].get("state") or "").upper() != status:
        errors.append("state_history does not end in current status")

    if errors:
        raise SystemExit("ORCHESTRATION_CONTRACT_FAILED: " + "; ".join(errors))


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def create_from_telegram(args: argparse.Namespace) -> None:
    create_review_request(args)


def create_review_request(args: argparse.Namespace, *, scheduled_research=None, editorial_council=None) -> None:
    scheduled = scheduled_research is not None
    trial = scheduled and bool(scheduled_research.get("trial_id"))
    if trial:
        from tayvoriq_explicit_editorial_trial import ACTOR, REQUEST_ID, TRIAL_ID, binding
        if not binding(scheduled_research):
            raise SystemExit("TRIAL_BINDING_INVALID")
    elif editorial_council is not None:
        raise SystemExit("UNEXPECTED_TRIAL_COUNCIL")
    trend_id = str(args.trend_id).strip()
    selection_id = str(args.selection_id).strip()
    message_id = str(args.message_id).strip()
    if trend_id not in {"1", "2", "3", "4", "5"}:
        raise SystemExit(f"invalid trend id: {trend_id!r}")
    if not scheduled and not message_id.isdigit():
        raise SystemExit("telegram message_id is required for idempotency")

    trend_request = read_json(Path(args.trend_request))
    if (trend_request.get('superseded') is True or trend_request.get('rejected_whole_selection') is True
            or str(trend_request.get('status', '')).upper() == 'REJECTED'):
        raise SystemExit('STALE_OR_WRONG_APPROVAL: selection was superseded or rejected')
    canonical_selection_id = str(trend_request.get("selection_id") or "").strip()
    if not canonical_selection_id or selection_id != canonical_selection_id:
        raise SystemExit(
            f"STALE_OR_WRONG_APPROVAL: callback selection {selection_id!r} "
            f"!= current selection {canonical_selection_id!r}"
        )
    selected = str(trend_request.get("selected_trend_id") or "").strip()
    if selected and selected != trend_id:
        raise SystemExit(
            f"STALE_OR_WRONG_APPROVAL: callback trend {trend_id} != current selected trend {selected}"
        )
    trends = trend_request.get("trends") or []
    trend = next((t for t in trends if str(t.get("id")) == trend_id), None)
    if not trend:
        raise SystemExit(f"trend {trend_id} not present in canonical trend request")
    canonical_topic = str(trend.get("title") or "").strip()
    if not canonical_topic:
        raise SystemExit("canonical trend has no title")

    payload_topic = str(args.payload_topic or "").strip()
    if payload_topic and canonical_topic not in payload_topic and payload_topic not in canonical_topic:
        raise SystemExit("STALE_OR_WRONG_APPROVAL: Telegram topic does not match canonical selected trend")

    source_context = trend.get("source_context")
    if not isinstance(source_context, dict):
        raise SystemExit("SOURCE_CONTEXT_MISSING: selected trend has no structured source context")
    sources = source_context.get("sources")
    answers = source_context.get("fallback_editorial_answers")
    required_answers = (
        "what_happened",
        "why_happening",
        "who_is_affected",
        "personal_impact",
        "action_now",
    )
    if not isinstance(sources, list) or len(sources) < 2:
        raise SystemExit("SOURCE_CONTEXT_QUALITY_FAILED: at least two sources are required")
    if int(source_context.get("independent_news_count") or 0) < 2:
        raise SystemExit("SOURCE_CONTEXT_QUALITY_FAILED: independent_news_count must be >= 2")
    if not isinstance(answers, dict) or any(
        not str(answers.get(key) or "").strip() for key in required_answers
    ):
        raise SystemExit("SOURCE_CONTEXT_QUALITY_FAILED: complete five-answer evidence is required")
    # The trend radar applies this gate to generated candidates. Curated or
    # repaired lists must pass it too, before a Telegram approval can claim a
    # production run and fail at the immutable lightweight preflight.
    from tayvoriq_agent_trend_radar_v6 import _downstream_editorial_contract_valid
    if not _downstream_editorial_contract_valid(answers):
        raise SystemExit("SOURCE_CONTEXT_EDITORIAL_INVALID: fallback answers fail downstream contract")
    for index, item in enumerate(sources, start=1):
        if not isinstance(item, dict):
            raise SystemExit(f"SOURCE_CONTEXT_QUALITY_FAILED: source {index} is not structured")
        if not str(item.get("publisher") or "").strip():
            raise SystemExit(f"SOURCE_CONTEXT_QUALITY_FAILED: source {index} has no publisher")
        if not str(item.get("url") or "").strip().startswith(("https://", "http://")):
            raise SystemExit(f"SOURCE_CONTEXT_QUALITY_FAILED: source {index} has no valid URL")
        if not str(item.get("supports") or "").strip():
            raise SystemExit(f"SOURCE_CONTEXT_QUALITY_FAILED: source {index} has no claim support")
    text_approval = str(getattr(args, "text_approval", "") or "").strip()
    if text_approval:
        match = re.fullmatch(r"([ab]):([a-f0-9]{10})", text_approval)
        if not match or str(source_context.get("editorial_story_contract_version")) != "2":
            raise SystemExit("TEXT_APPROVAL_INVALID: choose a displayed text version")
        variant, shown_hash = match.groups()
        field = "story_first_script_body" if variant == "a" else "story_first_script_body_b"
        body = str(source_context.get(field) or "").strip()
        reviewed = json.dumps([canonical_topic, body], ensure_ascii=False, separators=(",", ":"))
        digest = hashlib.sha256(reviewed.encode("utf-8")).hexdigest()
        if not body or digest[:10] != shown_hash:
            raise SystemExit("TEXT_APPROVAL_MISMATCH: reopen the text preview")
        source_context = dict(source_context)
        source_context["story_first_script_body"] = body
        source_context.pop("story_first_script_body_b", None)
        source_context["text_approval"] = {"variant": variant, "sha256": digest}
        trend = {**trend, "source_context": source_context}
    source_raw = json.dumps(
        source_context,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    source_sha256 = hashlib.sha256(source_raw).hexdigest()

    try:
        trend = retention_v5.apply_trend_contract(trend, strict=True)
    except ValueError as exc:
        raise SystemExit(f"V5_TREND_CONTRACT_FAILED:{exc}") from exc
    v5_fields = retention_v5.request_fields_from_trend(trend)
    follow_gate = retention_v5.evaluate_follow_conversion(
        {**v5_fields, "next_episode_queue_status": trend.get("next_episode_queue_status")},
        sensitive_story=bool(trend.get("sensitive_story")),
    )
    if follow_gate.get("result") == "REWRITE_REQUIRED":
        raise SystemExit(
            "V5_FOLLOW_CONVERSION_FAILED:"
            + ",".join(str(item) for item in follow_gate.get("issues") or [])
        )
    return_viewer_gate = retention_v5.evaluate_return_viewer(
        v5_fields,
        sensitive_story=bool(trend.get("sensitive_story")),
    )
    if return_viewer_gate.get("result") == "IMPROVE":
        raise SystemExit(
            "V5_RETURN_VIEWER_FAILED:"
            + ",".join(str(item) for item in return_viewer_gate.get("issues") or [])
        )
    retention_hash = retention_v5.json_sha256({
        **v5_fields,
        "next_episode_queue_status": str(trend.get("next_episode_queue_status") or "").strip() or None,
    })

    request_id = f"telegram-{message_id}-trend-{trend_id}"
    approval_key = f"telegram:{selection_id}:{message_id}:trend:{trend_id}"
    actor = "control_center" if os.environ.get('APPROVAL_ORIGIN') == 'control_center' else "telegram_callback"
    if scheduled:
        request_id = "slot-" + selection_id.removesuffix("-agentv2")
        approval_key = f"schedule:{selection_id}:trend:{trend_id}"
        actor = "berlin_slot_scheduler"
    if trial:
        request_id, approval_key, actor = REQUEST_ID, f"trial:{TRIAL_ID}:trend:1", ACTOR
    path = Path(args.out_dir) / f"{request_id}.json"
    if path.exists():
        existing = read_json(path)
        validate(existing)
        if str(existing.get("approval_key")) != approval_key:
            raise SystemExit("idempotency collision for existing request")
        if text_approval and (existing.get("source_context") or {}).get("text_approval") != source_context["text_approval"]:
            raise SystemExit("TEXT_ALREADY_APPROVED: the existing request keeps its confirmed script")
        print(path)
        return

    # Both operator surfaces consume the same selection. A second candidate
    # from an already approved list must not create a competing slot request.
    for prior_path in Path(args.out_dir).glob('*.json'):
        prior = read_json(prior_path)
        if (prior.get('request_id') and prior.get('approval_key')
                and prior.get('selection_id') == selection_id and prior.get('request_id') != request_id):
            raise SystemExit('SELECTION_ALREADY_APPROVED: request=' + str(prior.get('request_id')))

    approved_at = str(args.approved_at or "").strip() or utc_now()
    parse_iso(approved_at)
    scope = str(trend.get("trend_scope") or "auto_scope").strip()
    if scope not in SCOPES:
        raise SystemExit(f"invalid trend scope in canonical request: {scope!r}")
    data = {
        "request_id": request_id,
        "status": "APPROVED",
        "source": SOURCE if scheduled else "telegram_trend_approval",
        "approved_via": actor,
        "trend_id": trend_id,
        "topic": canonical_topic,
        "trend_scope": scope,
        "language": "Deutsch",
        "platform": "youtube_tiktok",
        "target_duration": 35,
        "approval_required_before_youtube_publish": True,
        "tiktok_delivery": "telegram_manual",
        "approved_at": approved_at,
        "telegram_message_id": None if scheduled else int(message_id),
        "approval_key": approval_key,
        "mode": "full",
        "selection_id": selection_id,
        "content_angle": str(trend.get("content_angle") or "").strip() or None,
        "retention_contract_version": "v5",
        **v5_fields,
        "next_episode_queue_status": str(trend.get("next_episode_queue_status") or "").strip() or None,
        "retention_contract_sha256": retention_hash,
        "follow_conversion_gate": follow_gate,
        "return_viewer_gate": return_viewer_gate,
        "source_context": source_context,
        "source_context_sha256": source_sha256,
        "golden_path_v5_state": "APPROVED",
        "golden_path_v5_history": [
            {"state": "TREND_CANDIDATES_SCORED", "at": approved_at, "actor": "trend_radar_v5"},
            {"state": "APPROVED", "at": approved_at, "actor": actor},
        ],
        "state_history": [
            {"state": "APPROVED", "at": approved_at, "actor": actor}
        ],
    }
    if scheduled:
        data.update(slot=trend_request["slot"], scheduled_research=scheduled_research)
    if trial:
        data["editorial_council"] = editorial_council
    data["contract_sha256"] = contract_hash(data)
    validate(data, require_claimable=True)
    write_json(path, data)
    print(path)


def validate_file(args: argparse.Namespace) -> None:
    data = read_json(Path(args.path))
    validate(data, require_claimable=args.require_claimable)
    print(json.dumps({
        "contract": "passed",
        "request_id": data["request_id"],
        "status": data["status"],
        "mode": data["mode"],
        "contract_sha256": data["contract_sha256"],
    }))


def transition(args: argparse.Namespace) -> None:
    path = Path(args.path)
    data = read_json(path)
    validate(data)
    current = str(data["status"]).upper()
    target = str(args.to).upper()
    allowed = TRANSITIONS.get(current, set())
    if target not in allowed:
        raise SystemExit(f"ILLEGAL_STATE_TRANSITION: {current} -> {target}")
    at = utc_now()
    data["status"] = target
    data.setdefault("state_history", []).append({
        "state": target,
        "at": at,
        "actor": args.actor,
    })
    for item in args.meta or []:
        if "=" not in item:
            raise SystemExit(f"invalid --meta value: {item!r}")
        key, value = item.split("=", 1)
        key = key.strip()
        if not key:
            raise SystemExit("empty metadata key")
        if value.isdigit():
            data[key] = int(value)
        else:
            data[key] = value
    if data.get("contract_sha256") != contract_hash(data):
        raise SystemExit("immutable request fields changed during transition")
    validate(data)
    write_json(path, data)
    print(json.dumps({"transition": f"{current}->{target}", "request_id": data["request_id"]}))


def self_test(_: argparse.Namespace) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "request.json"
        now = utc_now()
        good = {
            "request_id": "selftest-1",
            "status": "APPROVED",
            "source": "self_test",
            "trend_id": "1",
            "topic": "Self-test topic",
            "trend_scope": "technology_ai",
            "language": "Deutsch",
            "platform": "youtube_tiktok",
            "target_duration": 35,
            "approval_required_before_youtube_publish": True,
            "approved_at": now,
            "approval_key": "selftest:1",
            "mode": "quality_gate_only",
            "state_history": [{"state": "APPROVED", "at": now, "actor": "self_test"}],
        }
        good["contract_sha256"] = contract_hash(good)
        write_json(p, good)
        validate(read_json(p), require_claimable=True)

        bad = dict(good)
        bad["topic"] = "tampered"
        try:
            validate(bad)
        except SystemExit:
            pass
        else:
            raise SystemExit("self-test failed: tamper was not detected")

        wrong_mode = dict(good)
        wrong_mode["mode"] = "full"
        try:
            validate(wrong_mode)
        except SystemExit:
            pass
        else:
            raise SystemExit("self-test failed: execution-mode tamper was not detected")

        if "technology_robotics_bw" not in SCOPES:
            raise SystemExit("self-test failed: verified BW robotics scope is missing")
        if "DISPATCHING" not in TRANSITIONS["APPROVED"]:
            raise SystemExit("self-test failed: APPROVED cannot enter DISPATCHING")
        if "DISPATCHED" not in TRANSITIONS["DISPATCHING"]:
            raise SystemExit("self-test failed: DISPATCHING cannot enter DISPATCHED")
        if TRANSITIONS["DISPATCHED"]:
            raise SystemExit("self-test failed: DISPATCHED must be terminal")
        if "DISPATCHED" in TRANSITIONS["APPROVED"]:
            raise SystemExit("self-test failed: direct APPROVED->DISPATCHED must be forbidden")

    print("ORCHESTRATION_SELF_TEST_PASSED")


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("self-test")
    s.set_defaults(func=self_test)

    v = sub.add_parser("validate")
    v.add_argument("path")
    v.add_argument("--require-claimable", action="store_true")
    v.set_defaults(func=validate_file)

    c = sub.add_parser("create-from-telegram")
    c.add_argument("--trend-request", required=True)
    c.add_argument("--trend-id", required=True)
    c.add_argument("--selection-id", required=True)
    c.add_argument("--message-id", required=True)
    c.add_argument("--payload-topic", default="")
    c.add_argument("--approved-at", default="")
    c.add_argument("--text-approval", default="")
    c.add_argument("--out-dir", default="requests")
    c.set_defaults(func=create_from_telegram)

    t = sub.add_parser("transition")
    t.add_argument("path")
    t.add_argument("--to", required=True)
    t.add_argument("--actor", required=True)
    t.add_argument("--meta", action="append", default=[])
    t.set_defaults(func=transition)
    return p


if __name__ == "__main__":
    args = parser().parse_args()
    args.func(args)
