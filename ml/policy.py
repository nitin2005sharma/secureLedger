"""Screening thresholds for the synthetic model used in the local demo."""

THRESHOLDS = {"step_up": 0.30, "hold": 0.60, "block": 0.85}


def decide(score: float) -> str:
    if score >= THRESHOLDS["block"]:
        return "BLOCK"
    if score >= THRESHOLDS["hold"]:
        return "HOLD"
    if score >= THRESHOLDS["step_up"]:
        return "STEP_UP"
    return "ALLOW"
