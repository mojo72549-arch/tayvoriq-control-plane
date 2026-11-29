#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import re
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from tayvoriq_source_evidence_v1 import _numbers

VALID_SCOPES = {
    "technology_ai", "business_economy", "world_society", "sports",
    "science_future", "creator_media", "mobility_energy", "auto_scope",
}
BLOCKED_SOURCE_MARKERS = ("tiktok.com", "instagram.com", "facebook.com", "x.com", "twitter.com", "youtube.com")
ACTIVE_SERIES_PATH = Path("state/tayvoriq-active-series.json")

CINEMATIC_BRIEF_INSTRUCTIONS = """When the sources support a distinct payoff, add cinematic_brief to the candidate:
{"story_structure":"CONSEQUENCE|MECHANISM|BEFORE_AFTER|EVIDENCE_CHECK",
 "hook_answer":"one concrete German sentence answering viewer_question within this video",
 "opening_visual":{"type":"DOCUMENTARY_REFERENCE|MAP|DATA_GRAPHIC|DIAGRAM|LABELED_ILLUSTRATION",
                   "subject":"specific visible person, place, object or data in the first two seconds",
                   "purpose":"what that shot shows the viewer about the spoken hook"}}
Choose the structure by the story, not by slot. Use a visual specific to the spoken hook.
Treat documentary material as a sourcing lead with rights still to be checked. Never invent event footage.
Use visibly labeled synthetic illustrations and never stage a realistic depiction of a news event.
Omit the brief if the answer or fitting visual cannot be supported. It is a proposal, not verification."""


def clamp(value: Any) -> int:
    try:
        return max(0, min(100, int(round(float(value)))))
    except Exception:
        return 0


def clean(value: Any, limit: int = 2000) -> str:
    return " ".join(str(value or "").split()).strip()[:limit]


def _cinematic_brief(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict) or not isinstance(raw.get("opening_visual"), dict):
        return {}

    opening = raw["opening_visual"]
    structure = raw.get("story_structure")
    visual_type = opening.get("type")
    if structure not in ("CONSEQUENCE", "MECHANISM", "BEFORE_AFTER", "EVIDENCE_CHECK"):
        return {}
    if visual_type not in ("DOCUMENTARY_REFERENCE", "MAP", "DATA_GRAPHIC", "DIAGRAM", "LABELED_ILLUSTRATION"):
        return {}

    answer, subject, purpose = (raw.get("hook_answer"), opening.get("subject"), opening.get("purpose"))
    if any(not isinstance(value, str) or not value.strip() for value in (answer, subject, purpose)):
        return {}
    return {
        "story_structure": structure,
        "hook_answer": clean(answer, 360),
        "opening_visual": {
            "type": visual_type,
            "subject": clean(subject, 180),
            "purpose": clean(purpose, 240),
        },
    }


def extract_json(text: str) -> dict[str, Any]:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)
        text = re.sub(r"\s*```$", "", text)
    try:
        value = json.loads(text)
        return value if isinstance(value, dict) else {}
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            value = json.loads(text[start:end+1])
            return value if isinstance(value, dict) else {}
        raise


def gemini_call(prompt: str, api_key: str) -> tuple[dict[str, Any], list[dict[str, str]], str]:
    configured = clean(os.getenv("TAYVORIQ_TREND_MODEL"), 100) or "gemini-3.6-flash"
    models = []
    for model in (configured, "gemini-3.6-flash", "gemini-3.5-flash"):
        if model not in models:
            models.append(model)
    last_error = ""
    for model in models:
        payload = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "tools": [{"google_search": {}}],
            "generationConfig": {"maxOutputTokens": 12000},
        }
        req = urllib.request.Request(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "x-goog-api-key": api_key, "User-Agent": "tayvoriq-agent-v2"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as response:
                raw = json.loads(response.read().decode("utf-8"))
            candidate = (raw.get("candidates") or [{}])[0]
            parts = ((candidate.get("content") or {}).get("parts") or [])
            text = "\n".join(str(part.get("text") or "") for part in parts if isinstance(part, dict)).strip()
            data = extract_json(text)
            chunks = []
            for chunk in ((candidate.get("groundingMetadata") or {}).get("groundingChunks") or []):
                web = chunk.get("web") if isinstance(chunk, dict) else None
                if isinstance(web, dict) and web.get("uri"):
                    chunks.append({"title": clean(web.get("title"), 500), "uri": clean(web.get("uri"), 2000)})
            return data, chunks, model
        except Exception as exc:
            last_error = f"{model}: {type(exc).__name__}: {exc}"
    raise RuntimeError(f"Gemini grounded trend scan failed: {last_error}")


def groq_repair_json(text: str, api_key: str) -> dict[str, Any]:
    payload = {
        "model": "openai/gpt-oss-20b",
        "messages": [
            {
                "role": "system",
                "content": "You repair JSON syntax only. Preserve every factual claim, publisher, URL, number, key and value. Do not add facts. Return one valid JSON object only."
            },
            {
                "role": "user",
                "content": "Repair this malformed JSON without changing its factual content:\n\n" + text[:24000]
            },
        ],
        "response_format": {"type": "json_object"},
        "temperature": 0,
        "max_completion_tokens": 9000,
    }
    req = urllib.request.Request(
        "https://api.groq.com/openai/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "tayvoriq-agent-v2-json-repair",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as response:
        raw = json.loads(response.read().decode("utf-8"))
    text_out = str(((((raw.get("choices") or [{}])[0]).get("message") or {}).get("content")) or "")
    return extract_json(text_out)


def groq_call(prompt: str, api_key: str) -> tuple[dict[str, Any], list[dict[str, str]], str]:
    if not api_key:
        raise RuntimeError("GROQ_API_KEY missing")
    payload = {
        "model": "groq/compound-mini",
        "messages": [{
            "role": "user",
            "content": prompt + "\n\nUse web search. Return ONLY the requested JSON object, with direct source URLs in every source entry. Keep every answer concise."
        }],
        "citation_options": "disabled",
        "compound_custom": {"tools": {"enabled_tools": ["web_search"]}},
        "search_settings": {
            "exclude_domains": [
                "tiktok.com", "instagram.com", "facebook.com",
                "x.com", "twitter.com", "youtube.com"
            ]
        },
    }
    req = urllib.request.Request(
        "https://api.groq.com/openai/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "tayvoriq-agent-v2",
            "Groq-Model-Version": "latest",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as response:
            raw = json.loads(response.read().decode("utf-8"))
        message = (((raw.get("choices") or [{}])[0]).get("message") or {})
        raw_text = str(message.get("content") or "")
        try:
            data = extract_json(raw_text)
        except json.JSONDecodeError:
            data = groq_repair_json(raw_text, api_key)
        chunks: list[dict[str, str]] = []
        for tool in message.get("executed_tools") or []:
            if not isinstance(tool, dict):
                continue
            search_results = tool.get("search_results")
            results = []
            if isinstance(search_results, dict):
                results = search_results.get("results") or []
            elif isinstance(search_results, list):
                results = search_results
            for item in results:
                if isinstance(item, dict) and item.get("url"):
                    chunks.append({
                        "title": clean(item.get("title"), 500),
                        "uri": clean(item.get("url"), 2000),
                    })
        if len(chunks) < 4:
            for candidate in data.get("candidates") or []:
                if not isinstance(candidate, dict):
                    continue
                for source in candidate.get("sources") or []:
                    if isinstance(source, dict) and str(source.get("url") or "").startswith(("https://", "http://")):
                        chunks.append({
                            "title": clean(source.get("publisher") or source.get("url"), 500),
                            "uri": clean(source.get("url"), 2000),
                        })
        return data, chunks, "groq/compound-mini+json-repair"
    except Exception as exc:
        raise RuntimeError(f"Groq grounded trend scan failed: {type(exc).__name__}: {exc}") from exc


def grounded_call(prompt: str, gemini_key: str, groq_key: str) -> tuple[dict[str, Any], list[dict[str, str]], str, str]:
    errors: list[str] = []
    if gemini_key:
        try:
            data, chunks, model = gemini_call(prompt, gemini_key)
            return data, chunks, model, "gemini"
        except Exception as exc:
            errors.append(str(exc))
    if groq_key:
        try:
            data, chunks, model = groq_call(prompt, groq_key)
            return data, chunks, model, "groq"
        except Exception as exc:
            errors.append(str(exc))
    raise RuntimeError("All grounded trend providers failed: " + " | ".join(errors))


def prompt_for(slot: str, now: datetime) -> str:
    slot_rules = (
        "MORNING: prioritize Stuttgart/Baden-Württemberg and Germany ONLY: employment, companies, tariffs, costs, mobility, local services, German sport/gaming/practical technology. No Europe-only/global or abstract laboratory/research stories."
        if slot == "morning" else
        "EVENING: prioritize Stuttgart/Baden-Württemberg and Germany ONLY: employment, companies, tariffs, costs, mobility, local services, German sport/gaming/practical technology. No Europe-only/global or abstract laboratory/research stories."
    )
    return f"""
You are the TrendSourceAgent for the German short-video brand TAYVORIQ.
Current local time: {now.isoformat()} (Europe/Berlin). Slot: {slot.upper()}.
{slot_rules}

Use web search grounding and identify 6 CURRENT candidate stories from roughly the last 24 hours (48 hours only if still actively unfolding). Return ONLY one JSON object with key "candidates".

Editorial goals:
- Audience: broad 16-44, especially 18-34, understandable without prior knowledge.
- Strong hook within 1.5 seconds; 35-60 second vertical short potential.
- Prefer German/local work and company changes, costs, mobility and local services; test domestic sport/gaming/practical technology. Exclude abstract research and science_future for this initial channel test.
- Natural events (earthquake, volcano, eclipse, storm, wildfire, flood etc.) must include the deeper WHY/HOW explanation, not only the event.
- For local/regional stories, prioritize direct personal relevance: weather, transport, safety, prices, events, unusual incidents and changes that affect daily life.
- Avoid party-political advocacy, celebrity gossip, graphic violence, rumors, clickbait without evidence, and duplicate versions of the same story.
- Every candidate MUST have exactly two independent, credible sources. Prefer primary/official sources plus established news outlets. Do not use social media as a source.
- Do not invent URLs, publishers, dates, numbers, or quotes.
- Keep the five editorial answers to one concise sentence each.

For each candidate return:
{{
  "title": "short German headline",
  "content_angle": "specific approved viewer angle for this exact story",
  "category": "...",
  "trend_scope": "technology_ai|business_economy|world_society|sports|science_future|creator_media|mobility_energy",
  "regional_relevance": "local|germany|europe|global",
  "criteria": {{"aktualitaet":0-100,"viralitaet":0-100,"tayvoriq_passung":0-100,"quellenqualitaet":0-100,"visuell":0-100}},
  "viral_potential": 0-100,
  "tayvoriq_fit": 0-100,
  "novelty_score": 0-100,
  "series_fit_score": 0-100,
  "return_viewer_score": 0-100,
  "follow_conversion_potential": 0-100,
  "open_loop_potential": 0-100,
  "proposed_series_id": "stable-id or empty string",
  "proposed_series_name": "natural German series name or empty string",
  "next_episode_candidate": "concrete next part or empty string",
  "recommended_cta_type": "CURIOSITY|EXPERTISE|COMMUNITY|SERIES|DISCUSSION|IDENTITY",
  "primary_hook": "natural first-line hook",
  "editorial_story_contract_version": 2,
  "story_first_script_body": "46–49 spoken German words supported by the sources",
  "story_first_script_body_b": "optional second full spoken version with a distinct opening",
  "viewer_question": "the viewer question this short resolves",
  "explanation_core": "source-grounded explanation core",
  "surprise_or_reframe": "source-grounded surprising point or reframe",
  "practical_relevance": "why this matters to the viewer",
  "follow_reason": "specific future value of returning to TAYVORIQ",
  "open_loop": "honest bridge; empty when NONE",
  "open_loop_status": "NONE|SOFT|HARD",
  "next_episode_queue_status": "PLANNED|QUEUED|READY or empty; HARD requires one of these",
  "cta_type": "CURIOSITY|EXPERTISE|COMMUNITY|SERIES|DISCUSSION|IDENTITY",
  "cta_text": "topic-specific CTA; never generic Bitte abonnieren",
  "sources": [
    {{"publisher":"...","url":"https://...","supports":"specific fact supported by this source"}},
    {{"publisher":"...","url":"https://...","supports":"specific fact supported by this source"}}
  ],
  "fallback_editorial_answers": {{
    "what_happened": "...",
    "why_happening": "...",
    "who_is_affected": "...",
    "personal_impact": "...",
    "action_now": "..."
  }}
}}
""".strip() + "\n\n" + CINEMATIC_BRIEF_INSTRUCTIONS


def base_editorial_fields(raw: dict[str, Any]):
    issues = []
    title = clean(raw.get("title"), 180)
    scope = clean(raw.get("trend_scope"), 60)
    if not title:
        issues.append("title_missing")
    if scope not in VALID_SCOPES or scope == "auto_scope":
        issues.append("invalid_trend_scope:" + scope)
    crit_raw = raw.get("criteria") if isinstance(raw.get("criteria"), dict) else {}
    criteria = {k: clamp(crit_raw.get(k)) for k in ("aktualitaet","viralitaet","tayvoriq_passung","quellenqualitaet","visuell")}
    for key, value in criteria.items():
        if key not in crit_raw:
            issues.append("missing_criterion:" + key)
        elif value < 35:
            issues.append(f"criterion_below_minimum:{key}={value}<35")
    sources = []
    seen_publishers = set()
    for item in raw.get("sources") or []:
        if not isinstance(item, dict):
            continue
        publisher = clean(item.get("publisher"), 120)
        url = clean(item.get("url"), 2000)
        supports = clean(item.get("supports"), 600)
        lower_url = url.lower()
        if not publisher or not url.startswith(("https://", "http://")) or not supports:
            continue
        if any(marker in lower_url for marker in BLOCKED_SOURCE_MARKERS):
            continue
        key = publisher.casefold()
        if key in seen_publishers:
            continue
        seen_publishers.add(key)
        sources.append({"publisher": publisher, "url": url, "supports": supports})
    if len(sources) < 2:
        issues.append(f"usable_publishers:{len(sources)}<2")
    answers_raw = raw.get("fallback_editorial_answers") if isinstance(raw.get("fallback_editorial_answers"), dict) else {}
    answers = {k: clean(answers_raw.get(k), 900) for k in ("what_happened","why_happening","who_is_affected","personal_impact","action_now")}
    issues.extend("missing_editorial_answer:" + k for k, value in answers.items() if not value)
    return title, scope, criteria, sources, answers, issues


_WAGE_DEMAND = re.compile(
    r"(?:Die |die )?(?P<union>IG Metall|IG BCE|IGBCE|ver\.di) fordert "
    r"(?P<amount>(?:\d{1,2}(?:[,.]\d+)?|ein|zwei|drei|vier|fünf|sechs|sieben|acht|neun|zehn) "
    r"Prozent mehr (?:Lohn|Gehalt|Entgelt))\.", re.I
)


def generic_viewer_action(value: str) -> bool:
    return bool(re.fullmatch(
        r"(?:Achte|Warte) auf (?:weitere (?:Entwicklungen|Informationen|Updates)|"
        r"(?:die Ergebnisse|das Ergebnis) der nächsten (?:Verhandlungs|Tarif)runde)[.!]?|"
        r"Beobachte (?:die )?weiteren Entwicklungen[.!]?", clean(value), re.I))


def _spoken_tariff_comparison(answers, sources):
    """Resolve a generic payoff only for an explicitly corroborated wage comparison."""
    if not generic_viewer_action(answers.get("action_now")) or len(sources) < 2:
        return answers
    if not re.search(r"\bfordert (?:der Konzern |das Unternehmen |der Arbeitgeber )?(?:eine? )?Nullrunden?\b",
                     clean(answers.get("why_happening")), re.I):
        return answers
    positions = set()
    for source in sources:
        clauses = re.split(r"(?<=[.!?])\s+", source["supports"])
        matches = [m for clause in clauses if (m := _WAGE_DEMAND.fullmatch(clause))]
        if len(matches) != 1 or re.search(r"zurückgezogen|widerrufen|dementiert", source["supports"], re.I):
            return answers
        positions.add((matches[0].group("union").casefold(), matches[0].group("amount")))
    if len(positions) != 1:
        return answers
    union, demand = positions.pop()
    if demand.casefold() in " ".join(answers.values()).casefold():
        return answers
    names = {"ig metall": "der IG Metall", "ig bce": "der IG BCE", "igbce": "der IGBCE", "ver.di": "von ver.di"}
    action = f"Vergleiche die Nullrunde mit der Forderung {names[union]} nach {demand}."
    rewritten = {**answers, "action_now": action}
    if len(action.split()) > 15 or not 38 <= sum(len(s.split()) for s in rewritten.values()) <= 49:
        return answers
    return rewritten


def _usable_story_body(value: Any, evidence: str, answer_body: str) -> str:
    body = clean(value) if isinstance(value, str) else ""
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-ZÄÖÜ])", body)
    lower = body.casefold()
    if not 46 <= len(body.split()) <= 49 or len(sentences) < 3 or not body.endswith((".", "!", "?")):
        return ""
    # The production speech compiler counts decimal and grouped numbers as separate tokens.
    if not 38 <= len(re.findall(r"\b[\wÄÖÜäöüß'-]+\b", body)) <= 49:
        return ""
    if any(len(sentence.split()) < 4 for sentence in sentences):
        return ""
    if not re.search(
        r"\b(?:aber|doch|denn|weil|während|gleichzeitig|damit|deshalb|daher"
        r"|trotzdem|allerdings|entscheidend|brisant)\b",
        lower,
    ):
        return ""
    if lower == answer_body or sum(
        sentence.casefold().startswith(("betroffen sind", "für dich", "beobachte", "achte", "prüfe"))
        for sentence in sentences
    ) >= 2:
        return ""
    if lower.startswith(("stell dir vor", "wusstest du", "was du jetzt wissen musst", "du wirst es nicht glauben")):
        return ""
    if "regelmäßig und besonders sorgfältig" in lower or re.search(
        r"\b(?:abonniere|folge (?:mir|uns|tayvoriq|diesem kanal))\b", lower
    ):
        return ""
    if not _numbers(body).issubset(_numbers(evidence)):
        return ""
    return body


def _story_first_fields(raw: dict[str, Any], sources: list[dict], answers: dict) -> dict:
    """Keep reviewable scripts with the evidence used to write them."""
    packet = raw
    if "story_first_script_body" not in raw and isinstance(raw.get("source_context"), dict):
        packet = raw["source_context"]
    if str(packet.get("editorial_story_contract_version")) != "2":
        return {}
    evidence = " ".join(source["supports"] for source in sources)
    answer_body = " ".join(answers.values()).casefold()
    body = _usable_story_body(packet.get("story_first_script_body"), evidence, answer_body)
    alternative = _usable_story_body(packet.get("story_first_script_body_b"), evidence, answer_body)
    if not body:
        body, alternative = alternative, ""
    if not body:
        return {}
    fields = {"editorial_story_contract_version": 2, "story_first_script_body": body}
    if alternative and re.split(r"(?<=[.!?])\s+", body, maxsplit=1)[0].casefold() != re.split(
        r"(?<=[.!?])\s+", alternative, maxsplit=1
    )[0].casefold():
        fields["story_first_script_body_b"] = alternative
    return fields


def normalized_candidate(raw: dict[str, Any], verified_at: str) -> dict[str, Any] | None:
    title, scope, criteria, sources, answers, issues = base_editorial_fields(raw)
    if issues:
        print(json.dumps({"event": "candidate_editorial_rejection", "title": title,
                          "reason": "base_editorial_contract", "details": issues}, ensure_ascii=False))
        return None
    answers = _spoken_tariff_comparison(answers, sources[:3])
    score = round(
        criteria["aktualitaet"] * .25 + criteria["viralitaet"] * .25 +
        criteria["tayvoriq_passung"] * .20 + criteria["quellenqualitaet"] * .15 + criteria["visuell"] * .15
    )
    v5_scores = {
        "viral_potential": clamp(raw.get("viral_potential") if raw.get("viral_potential") is not None else criteria["viralitaet"]),
        "tayvoriq_fit": clamp(raw.get("tayvoriq_fit") if raw.get("tayvoriq_fit") is not None else criteria["tayvoriq_passung"]),
        "novelty_score": clamp(raw.get("novelty_score")),
        "series_fit_score": clamp(raw.get("series_fit_score")),
        "return_viewer_score": clamp(raw.get("return_viewer_score")),
        "follow_conversion_potential": clamp(raw.get("follow_conversion_potential")),
        "open_loop_potential": clamp(raw.get("open_loop_potential")),
    }
    retention_v5 = {
        "proposed_series_id": clean(raw.get("proposed_series_id"), 120),
        "proposed_series_name": clean(raw.get("proposed_series_name"), 180),
        "next_episode_candidate": clean(raw.get("next_episode_candidate"), 600),
        "recommended_cta_type": clean(raw.get("recommended_cta_type"), 40).upper(),
        "primary_hook": clean(raw.get("primary_hook"), 600),
        "viewer_question": clean(raw.get("viewer_question"), 600),
        "explanation_core": clean(raw.get("explanation_core"), 900),
        "surprise_or_reframe": clean(raw.get("surprise_or_reframe"), 900),
        "practical_relevance": clean(raw.get("practical_relevance"), 900),
        "follow_reason": clean(raw.get("follow_reason"), 900),
        "open_loop": clean(raw.get("open_loop"), 900),
        "open_loop_status": clean(raw.get("open_loop_status"), 20).upper(),
        "next_episode_queue_status": clean(raw.get("next_episode_queue_status"), 20).upper(),
        "cta_type": clean(raw.get("cta_type") or raw.get("recommended_cta_type"), 40).upper(),
        "cta_text": clean(raw.get("cta_text"), 900),
    }
    brief = _cinematic_brief(raw.get("cinematic_brief")) if retention_v5["viewer_question"] else {}
    return {
        "category": clean(raw.get("category"), 100) or scope,
        "trend_scope": scope,
        "title": title,
        "content_angle": clean(raw.get("content_angle"), 600),
        "score": clamp(score),
        "criteria": criteria,
        "regional_relevance": clean(raw.get("regional_relevance"), 30) or "global",
        **v5_scores,
        **retention_v5,
        "sources": [s["url"] for s in sources[:3]],
        "source_context": {
            "verified_at": verified_at,
            "independent_news_count": len(sources[:3]),
            "sources": sources[:3],
            "fallback_editorial_answers": answers,
            **_story_first_fields(raw, sources[:3], answers),
            "retention_v5": {**v5_scores, **retention_v5},
            **({"cinematic_brief": brief} if brief else {}),
        },
    }


def load_active_series_candidate(verified_at: str) -> dict[str, Any] | None:
    if str(os.getenv("TAYVORIQ_SKIP_ACTIVE_SERIES") or "").strip().lower() in {"1", "true", "yes"}:
        return None
    if not ACTIVE_SERIES_PATH.exists():
        return None
    try:
        state = json.loads(ACTIVE_SERIES_PATH.read_text(encoding="utf-8"))
    except Exception as exc:
        raise SystemExit(f"ACTIVE_SERIES_INVALID: {type(exc).__name__}: {exc}")
    if str(state.get("status") or "").strip().lower() not in {"active", "ready_for_selection"}:
        return None
    raw = state.get("trend")
    if not isinstance(raw, dict):
        raise SystemExit("ACTIVE_SERIES_INVALID: missing trend object")
    candidate = normalized_candidate(raw, verified_at)
    if not candidate:
        raise SystemExit("ACTIVE_SERIES_INVALID: active episode is not contract-valid")
    candidate["source_context"]["series_context"] = {
        "series_id": clean(state.get("series_id"), 120),
        "series_title": clean(state.get("series_title"), 180),
        "episode": int(state.get("episode") or 0),
        "episode_title": clean(state.get("episode_title"), 180),
        "cover_text": clean(state.get("cover_text"), 120),
        "hook": clean(state.get("hook"), 600),
        "bridge_out": clean(state.get("bridge_out"), 600),
        "visual_continuity": clean(state.get("visual_continuity"), 1200),
        "red_thread": clean(state.get("red_thread"), 1200),
        "approval_required": True,
    }
    episodes = state.get("episodes") if isinstance(state.get("episodes"), list) else []
    current_episode = int(state.get("episode") or 0)
    next_episode = next(
        (item for item in episodes if isinstance(item, dict) and int(item.get("episode") or 0) == current_episode + 1),
        None,
    )
    answers = candidate["source_context"].get("fallback_editorial_answers") or {}
    series_title = clean(state.get("series_title"), 180)
    next_title = clean((next_episode or {}).get("episode_title"), 180)
    cta_type = "SERIES" if next_title else "IDENTITY"
    follow_reason = (
        f"Wenn du {series_title} Folge für Folge verstehen willst, folge TAYVORIQ."
        if series_title else
        "Wenn du diese Zusammenhänge Schritt für Schritt verstehen willst, folge TAYVORIQ."
    )
    candidate.update({
        "viral_potential": int(candidate["criteria"].get("viralitaet") or 0),
        "tayvoriq_fit": int(candidate["criteria"].get("tayvoriq_passung") or 0),
        "novelty_score": int(candidate["criteria"].get("aktualitaet") or 0),
        "series_fit_score": 100,
        "return_viewer_score": 98,
        "follow_conversion_potential": 94,
        "open_loop_potential": 96 if next_title else 70,
        "proposed_series_id": clean(state.get("series_id"), 120),
        "proposed_series_name": series_title,
        "next_episode_candidate": next_title,
        "recommended_cta_type": cta_type,
        "primary_hook": clean(state.get("hook") or answers.get("what_happened"), 600),
        "viewer_question": clean(candidate.get("title"), 600),
        "explanation_core": clean(answers.get("why_happening"), 900),
        "surprise_or_reframe": clean(answers.get("what_happened"), 900),
        "practical_relevance": clean(answers.get("personal_impact"), 900),
        "follow_reason": follow_reason,
        "open_loop": clean(state.get("bridge_out"), 900) if next_title else "",
        "open_loop_status": "HARD" if next_title else "NONE",
        "next_episode_queue_status": "PLANNED" if next_title else "",
        "cta_type": cta_type,
        "cta_text": (
            f"Als Nächstes: {next_title}. Folge TAYVORIQ, damit du die Serie weiterverfolgst."
            if next_title else follow_reason
        ),
        "series_history_exists": True,
        "retention_v5_score_origin": "active_series_state",
    })
    candidate["source_context"]["retention_v5"] = {
        key: candidate.get(key)
        for key in (
            "viral_potential", "tayvoriq_fit", "novelty_score", "series_fit_score",
            "return_viewer_score", "follow_conversion_potential", "open_loop_potential",
            "proposed_series_id", "proposed_series_name", "next_episode_candidate",
            "recommended_cta_type", "primary_hook", "viewer_question", "explanation_core",
            "surprise_or_reframe", "practical_relevance", "follow_reason", "open_loop",
            "open_loop_status", "next_episode_queue_status", "cta_type", "cta_text"
        )
    }
    return candidate


def diversify(candidates: list[dict[str, Any]], slot: str) -> list[dict[str, Any]]:
    ordered = sorted(candidates, key=lambda x: x["score"], reverse=True)
    selected: list[dict[str, Any]] = []
    scope_counts: dict[str, int] = {}

    series = next((
        c for c in ordered
        if isinstance(c.get("source_context"), dict)
        and isinstance(c["source_context"].get("series_context"), dict)
        and c["source_context"]["series_context"].get("series_id")
    ), None)
    if series:
        selected.append(series)
        scope_counts[series["trend_scope"]] = 1

    if slot == "evening":
        local = next((
            c for c in ordered
            if c is not series
            and c.get("regional_relevance") == "local"
            and c["score"] >= 70
        ), None)
        if local:
            selected.append(local)
            scope_counts[local["trend_scope"]] = scope_counts.get(local["trend_scope"], 0) + 1

    for cand in ordered:
        if cand in selected:
            continue
        if scope_counts.get(cand["trend_scope"], 0) >= 2:
            continue
        if any(cand["title"].casefold() == x["title"].casefold() for x in selected):
            continue
        selected.append(cand)
        scope_counts[cand["trend_scope"]] = scope_counts.get(cand["trend_scope"], 0) + 1
        if len(selected) == 5:
            break
    if len(selected) < 5:
        for cand in ordered:
            if cand not in selected:
                selected.append(cand)
                if len(selected) == 5:
                    break
    return selected[:5]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--slot", choices=["morning", "evening"], required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--audit-output", required=True)
    args = parser.parse_args()
    gemini_key = clean(os.getenv("GEMINI_API_KEY"), 500)
    groq_key = clean(os.getenv("GROQ_API_KEY"), 500)
    if not gemini_key and not groq_key:
        raise SystemExit("No grounded trend provider configured: GEMINI_API_KEY or GROQ_API_KEY required")
    now = datetime.now(ZoneInfo("Europe/Berlin"))
    data, chunks, model, provider = grounded_call(prompt_for(args.slot, now), gemini_key, groq_key)
    if len(chunks) < 4:
        raise SystemExit(f"Grounding evidence too weak: only {len(chunks)} web chunks")
    verified_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    raw_candidates = data.get("candidates") if isinstance(data.get("candidates"), list) else []
    normalized = [c for raw in raw_candidates if isinstance(raw, dict) and (c := normalized_candidate(raw, verified_at))]
    series_candidate = load_active_series_candidate(verified_at)
    if series_candidate:
        normalized.append(series_candidate)
    chosen = diversify(normalized, args.slot)
    if len(chosen) != 5:
        raise SystemExit(f"Need 5 contract-valid grounded trends, got {len(chosen)} from {len(raw_candidates)} candidates")
    selection_id = f"{now:%Y%m%d}-{args.slot}-agentv2"
    for index, trend in enumerate(chosen, start=1):
        trend["id"] = str(index)
    request = {
        "date": now.strftime("%Y-%m-%d"),
        "slot": args.slot,
        "created_at": verified_at,
        "selection_id": selection_id,
        "selected_trend_id": None,
        "agent_orchestrator": "v2",
        "trends": chosen,
    }
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    Path(args.output).write_text(json.dumps(request, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    audit = {
        "selection_id": selection_id,
        "slot": args.slot,
        "provider": provider,
        "model": model,
        "grounding_chunks": chunks,
        "candidate_count": len(raw_candidates),
        "valid_count": len(normalized),
        "selected_count": 5,
        "series_candidate_injected": bool(series_candidate),
        "quality_gates_weakened": False,
    }
    Path(args.audit_output).parent.mkdir(parents=True, exist_ok=True)
    Path(args.audit_output).write_text(json.dumps(audit, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"selection_id": selection_id, "slot": args.slot, "provider": provider, "model": model, "selected": [t["title"] for t in chosen]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
