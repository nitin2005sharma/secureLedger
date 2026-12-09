import json
import logging
import os

import httpx


logger = logging.getLogger(__name__)

DEFAULT_OLLAMA_MODEL = "qwen2.5:0.5b"

REFERENCE_CASES = (
    ("CASE-01", {"BENEFICIARY_NEW", "AMOUNT_ATYPICAL"},
     "An unusually large payment to a first-time recipient was sent for review."),
    ("CASE-02", {"DEVICE_NEW", "VELOCITY_SPIKE"},
     "Several attempts from an unfamiliar device led to an account review."),
    ("CASE-03", {"MULE_PATTERN", "VELOCITY_SPIKE"},
     "Several senders paid one recipient in a short period. An analyst reviewed the pattern."),
)


def retrieve_cases(reason_codes):
    codes = set(reason_codes)
    ranked = sorted(REFERENCE_CASES, key=lambda case: -len(codes & case[1]))
    return [
        {"id": case_id, "summary": note, "matched_codes": sorted(codes & tags)}
        for case_id, tags, note in ranked if codes & tags
    ][:2]


def narrate(action, reason_codes, evidence):
    messages = {
        "ALLOW": "Completed.",
        "STEP_UP": "An analyst needs to review this request before it can go through.",
        "HOLD": "This request is on hold while an analyst reviews it.",
        "BLOCK": "This request was declined. You can open a dispute from Activity.",
    }
    descriptions = list(dict.fromkeys(item["description"].rstrip(".") for item in evidence))
    summary = ". ".join(descriptions) + "." if descriptions else "No individual risk signal stood out."
    return {
        "analyst_summary": summary,
        "customer_message": messages[action],
        "reference_cases": retrieve_cases(reason_codes) if action != "ALLOW" else [],
        "source": "template",
    }


def generate_summary(report):
    """Ask Ollama for a summary using the evidence and cases saved with the decision."""
    model = os.getenv("SECURELEDGER_OLLAMA_MODEL", DEFAULT_OLLAMA_MODEL).strip()
    cases = report["reference_cases"]
    if not cases or model.lower() in {"", "off"}:
        return None

    case_ids = [case["id"] for case in cases]
    output_format = {
        "type": "object",
        "properties": {
            "summary": {"type": "string"},
            "case_ids": {"type": "array", "items": {"type": "string", "enum": case_ids},
                         "minItems": 1, "maxItems": 1},
        },
        "required": ["summary", "case_ids"],
        "additionalProperties": False,
    }
    context = {
        "screening_action": report["action"],
        "product": report["product"],
        "amount_inr": report["amount_paise"] / 100,
        "signals": [
            {"feature": item["feature"], "value": item["value"], "reason_code": item["code"]}
            for item in report["evidence"]
        ],
        "fictional_reference_cases": cases,
    }
    instruction = (
        "Write two short sentences for a payment reviewer. First describe the recorded screening action "
        "and the strongest measured signal. Then explain how it resembles one fictional reference case. "
        "Use only the facts provided. An alert does not confirm fraud. Do not propose a new decision. "
        "Return JSON with summary and case_ids. Put one reference ID in case_ids."
    )
    try:
        response = httpx.post(
            "http://127.0.0.1:11434/api/generate",
            json={"model": model, "system": instruction, "prompt": json.dumps(context),
                  "stream": False, "format": output_format,
                  "options": {"temperature": 0, "num_predict": 160, "num_ctx": 2048}},
            timeout=httpx.Timeout(30, connect=2),
            trust_env=False,
        )
        response.raise_for_status()
        completion = response.json()
        result = json.loads(completion["response"])
        summary, cited = result["summary"], result["case_ids"]
        if (isinstance(summary, str) and 20 <= len(summary.strip()) <= 900
                and isinstance(cited, list) and len(cited) == 1 and cited[0] in case_ids):
            return {"summary": summary.strip(), "case_ids": cited, "model": completion.get("model", model)}
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        logger.warning("Ollama summary unavailable (%s)", type(exc).__name__)
    return None
