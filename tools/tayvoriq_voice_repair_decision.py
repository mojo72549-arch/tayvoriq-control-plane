"""Ask the local assistant to select a permitted action on verified speech evidence."""
import json
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from tayvoriq_spoken_claim_contract_v1 import derive_contract, spoken_text

MODEL = "qwen3.5:4b"
LOCAL_ALTERNATE = "qwen2.5:3b"
RECHECK = "RECHECK_FULL_RECORDING"
RETAKE = "RETAKE_CONFIRMED_SENTENCES"


def year_check(package, transcript):
    contract = derive_contract(package["source_context"], package.get("topic", ""))
    if contract["issues"]:
        return None
    for claim in contract["claims"]:
        month, expected = claim.get("effective_month"), claim.get("effective_year")
        if not (month and expected):
            continue
        times = re.findall(rf"\b{re.escape(month)}\s+([12]\d{{3}})\b", transcript, re.IGNORECASE)
        if not times and re.search(rf"\b{re.escape(month)}\s+{re.escape(spoken_text(expected))}\b", transcript, re.IGNORECASE):
            times = [expected]
        return {"expected_year": expected, "recognized_year": times[0] if len(times) == 1 else None}
    return None


def choose_action(evidence, *, can_retake, open_request=urlopen):
    allowed = [RECHECK, RETAKE] if can_retake else [RECHECK]
    body = {
        "model": MODEL, "stream": False, "think": False, "keep_alive": 0,
        "options": {"temperature": 0, "num_predict": 64},
        "format": {"type": "object", "required": ["action"], "additionalProperties": False,
                   "properties": {"action": {"type": "string", "enum": allowed}}},
        "messages": [{"role": "system", "content": (
            "Choose the next allowed action for German narration. Retake confirmed sentences only "
            "when full and scoped blind recognition agree the recorded sentence differs from the approved text. "
            "When the recognition evidence disagrees, recheck. Return the action only.")},
            {"role": "user", "content": json.dumps(evidence)}],
    }
    for model in (MODEL, LOCAL_ALTERNATE):
        body["model"] = model
        request = Request("http://127.0.0.1:11434/api/chat", data=json.dumps(body).encode(),
                          headers={"Content-Type": "application/json"})
        try:
            with open_request(request, timeout=45) as response:
                payload = json.loads(response.read(32_768))
            decision = json.loads(payload["message"]["content"])
            if (payload.get("model") in (None, model) and isinstance(decision, dict)
                    and set(decision) == {"action"} and decision["action"] in allowed):
                return {"action": decision["action"], "decided_by": "OLLAMA", "model": model}
            reason = "OLLAMA_RESPONSE_INVALID"
        except HTTPError as error:
            reason = f"OLLAMA_HTTP_{error.code}"
            if error.code == 404 and model == MODEL:
                continue
        except (TimeoutError, URLError, OSError) as error:
            timed_out = isinstance(getattr(error, "reason", error), TimeoutError)
            reason = "OLLAMA_TIMEOUT" if timed_out else "OLLAMA_UNREACHABLE"
        except (ValueError, KeyError, TypeError):
            reason = "OLLAMA_RESPONSE_INVALID"
        break
    return {"action": RETAKE if can_retake else RECHECK, "decided_by": "RULES", "model": model,
            "decision_fallback_reason": reason}
