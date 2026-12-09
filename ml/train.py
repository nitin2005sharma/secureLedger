"""Train the fraud model and compare it against two baselines."""
import sys
import json
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent.parent))
import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, roc_curve, precision_score, recall_score
from sklearn.preprocessing import StandardScaler
import xgboost as xgb

from feature_spec import FEATURE_NAMES

DATA = Path(__file__).parent / "data" / "transactions.csv"
MODELS = Path(__file__).parent / "models"
MODELS.mkdir(exist_ok=True)


def recall_at_fpr(y_true, y_score, target_fpr=0.01):
    fpr, tpr, thr = roc_curve(y_true, y_score)
    idx = max(int(np.searchsorted(fpr, target_fpr, side="right")) - 1, 0)
    return float(tpr[idx]), float(thr[idx])


def main():
    df = pd.read_csv(DATA, parse_dates=["timestamp"]).sort_values("timestamp").reset_index(drop=True)
    n = len(df)
    i1, i2 = int(n * 0.70), int(n * 0.85)
    train, val, test = df.iloc[:i1], df.iloc[i1:i2], df.iloc[i2:]

    X_train, y_train = train[FEATURE_NAMES], train["is_fraud"]
    X_val, y_val = val[FEATURE_NAMES], val["is_fraud"]
    X_test, y_test = test[FEATURE_NAMES], test["is_fraud"]

    print(f"rows: train={len(train)} val={len(val)} test={len(test)}  "
          f"fraud rate: train={y_train.mean():.3%} val={y_val.mean():.3%} test={y_test.mean():.3%}")

    results = {}

    rule_pred = (test["would_rule_flag"] == 1).astype(int)
    results["rule_engine"] = {
        "precision": round(float(precision_score(y_test, rule_pred, zero_division=0)), 4),
        "recall": round(float(recall_score(y_test, rule_pred, zero_division=0)), 4),
        "note": "fixed threshold (amount>10000); no probability output, so no AUC-PR / recall@FPR is computable",
    }

    scaler = StandardScaler().fit(X_train)
    lr = LogisticRegression(max_iter=1000, class_weight="balanced")
    lr.fit(scaler.transform(X_train), y_train)
    lr_scores = lr.predict_proba(scaler.transform(X_test))[:, 1]
    r, _ = recall_at_fpr(y_test, lr_scores)
    results["logistic_regression"] = {
        "auc_pr": round(float(average_precision_score(y_test, lr_scores)), 4),
        "recall_at_1pct_fpr": round(r, 4),
    }

    pos, neg = int(y_train.sum()), int(len(y_train) - y_train.sum())
    model = xgb.XGBClassifier(
        n_estimators=400, max_depth=5, learning_rate=0.06,
        subsample=0.85, colsample_bytree=0.85, min_child_weight=3,
        reg_lambda=2.0, objective="binary:logistic", eval_metric="aucpr",
        scale_pos_weight=neg / max(pos, 1), early_stopping_rounds=40,
        n_jobs=4, random_state=7,
    )
    model.fit(X_train, y_train, eval_set=[(X_val, y_val)], verbose=False)
    xgb_scores = model.predict_proba(X_test)[:, 1]
    r, _ = recall_at_fpr(y_test, xgb_scores)
    results["xgboost"] = {
        "auc_pr": round(float(average_precision_score(y_test, xgb_scores)), 4),
        "recall_at_1pct_fpr": round(r, 4),
        "best_iteration": int(getattr(model, "best_iteration", model.n_estimators)),
    }

    print(json.dumps(results, indent=2))

    test_scored = test.copy()
    test_scored["score"] = xgb_scores
    print("\nrecall by fraud pattern at score >= 0.5:")
    for pattern in ["app_fraud", "account_takeover", "mule_ring", "structuring"]:
        sub = test_scored[test_scored.fraud_pattern == pattern]
        if len(sub):
            print(f"  {pattern:18s} n={len(sub):4d}  recall={(sub.score >= 0.5).mean():.3f}")
        else:
            print(f"  {pattern:18s} n=0 (none landed in the test split this run)")

    model.save_model(str(MODELS / "xgb_model.json"))
    with open(MODELS / "metrics.json", "w") as f:
        json.dump(results, f, indent=2)
    print(f"\nsaved model -> {MODELS/'xgb_model.json'}")
    print(f"saved metrics -> {MODELS/'metrics.json'}")


if __name__ == "__main__":
    main()
