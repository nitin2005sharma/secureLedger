"""Pair the XGBoost score with its largest positive TreeSHAP signals."""
import pandas as pd
import xgboost as xgb

from feature_spec import FEATURE_NAMES

REASON_CODES = {
    "beneficiary_age_hours":        ("BENEFICIARY_NEW", "Beneficiary added very recently"),
    "is_new_beneficiary":           ("BENEFICIARY_NEW", "First transfer ever to this beneficiary"),
    "amount_zscore_sender_hist":    ("AMOUNT_ATYPICAL", "Amount is far outside this user's normal range"),
    "amount":                       ("AMOUNT_ATYPICAL", "Amount is unusually large"),
    "log1p_amount":                 ("AMOUNT_ATYPICAL", "Amount is unusually large"),
    "sender_txn_count_1h":          ("VELOCITY_SPIKE", "Unusual burst of transactions in the last hour"),
    "sender_txn_count_24h":         ("VELOCITY_SPIKE", "Unusual number of transactions in the last day"),
    "sender_cumulative_amount_24h": ("VELOCITY_SPIKE", "Unusually high total sent in the last 24 hours"),
    "device_is_new":                ("DEVICE_NEW", "Payment made from an unrecognised device"),
    "beneficiary_fan_in_10min":     ("MULE_PATTERN", "Receiving account shows pass-through, many-senders behaviour"),
    "hour_of_day":                  ("UNUSUAL_HOUR", "Payment made at an unusual hour for this user"),
}


class Explainer:
    def __init__(self, model_path: str):
        self.model = xgb.XGBClassifier(n_jobs=2)
        self.model.load_model(model_path)

    def score(self, feature_row: dict, top_k: int = 4) -> dict:
        frame = pd.DataFrame([feature_row], columns=FEATURE_NAMES)
        score = float(self.model.predict_proba(frame)[0, 1])
        booster = self.model.get_booster()
        trees = getattr(self.model, "best_iteration", booster.num_boosted_rounds() - 1) + 1
        # XGBoost returns one TreeSHAP contribution per feature plus the bias.
        row = booster.predict(xgb.DMatrix(frame), pred_contribs=True, iteration_range=(0, trees))[0, :-1]

        contributions = sorted(zip(FEATURE_NAMES, row), key=lambda pair: -pair[1])

        reason_codes, evidence = [], []
        for name, val in contributions[:top_k]:
            if val <= 0:
                break
            code, desc = REASON_CODES.get(name, (name.upper(), name))
            if code not in reason_codes:
                reason_codes.append(code)
            evidence.append({
                "feature": name, "shap_value": round(float(val), 4),
                "value": feature_row.get(name), "code": code, "description": desc,
            })
        return {"score": score, "reason_codes": reason_codes, "evidence": evidence}
