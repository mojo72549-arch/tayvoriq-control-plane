"""Ask the local assistant to select a permitted action on verified speech evidence."""
import json
import re
from urllib.request import Request, urlopen

from tayvoriq_spoken_claim_contract_v1 import derive_contract, spoken_text

MODEL = "qwen3.5:4b"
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
    request = Request("http://127.0.0.1:11434/api/chat", data=json.dumps(body).encode(),
                      headers={"Content-Type": "application/json"})
    try:
        with open_request(request, timeout=12) as response:
            reply = json.loads(response.read(32_768))["message"]["content"]
        decision = json.loads(reply)
        if set(decision) == {"action"} and decision["action"] in allowed:
            return {"action": decision["action"], "decided_by": "OLLAMA", "model": MODEL}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {"action": RETAKE if can_retake else RECHECK, "decided_by": "RULES", "model": MODEL}
