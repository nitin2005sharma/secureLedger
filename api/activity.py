import json
import uuid
from decimal import Decimal, ROUND_HALF_UP

from fastapi import HTTPException

from api import live_features, market
from ledger.store import now_iso
from ml import narrator, policy


SCHEMA = """
CREATE TABLE IF NOT EXISTS access_keys (
    token_hash TEXT PRIMARY KEY,
    account_id TEXT NOT NULL UNIQUE REFERENCES accounts(account_id)
);

CREATE TABLE IF NOT EXISTS identities (
    account_id TEXT PRIMARY KEY REFERENCES accounts(account_id),
    status TEXT NOT NULL,
    document BLOB,
    selfie BLOB,
    checks TEXT NOT NULL,
    note TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS activity (
    activity_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(account_id),
    request_id TEXT NOT NULL,
    request_json TEXT NOT NULL,
    recipient TEXT REFERENCES accounts(account_id),
    product TEXT NOT NULL,
    status TEXT NOT NULL,
    details TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(account_id, request_id)
);

CREATE INDEX IF NOT EXISTS activity_recipient ON activity(recipient, created_at);

CREATE TABLE IF NOT EXISTS assets (
    account_id TEXT NOT NULL REFERENCES accounts(account_id),
    symbol TEXT NOT NULL,
    units INTEGER NOT NULL CHECK(units >= 0),
    PRIMARY KEY (account_id, symbol)
);

CREATE TABLE IF NOT EXISTS disputes (
    dispute_id TEXT PRIMARY KEY,
    activity_id TEXT NOT NULL REFERENCES activity(activity_id),
    account_id TEXT NOT NULL REFERENCES accounts(account_id),
    status TEXT NOT NULL,
    description TEXT NOT NULL,
    note TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(account_id, activity_id)
);

CREATE TABLE IF NOT EXISTS demo_runs (
    request_id TEXT PRIMARY KEY,
    completed_payment_id TEXT NOT NULL REFERENCES activity(activity_id),
    held_payment_id TEXT NOT NULL REFERENCES activity(activity_id),
    dispute_id TEXT NOT NULL REFERENCES disputes(dispute_id),
    balance_at_setup_paise INTEGER NOT NULL
);
"""


def get_activity(db, activity_id):
    row = db.execute("SELECT * FROM activity WHERE activity_id = ?", (activity_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Activity not found.")
    return row


def present(row, *, analyst=False):
    details = json.loads(row["details"])
    if not analyst:
        details = {key: value for key, value in details.items() if key not in {
            "risk_score", "reason_codes", "evidence", "analyst_summary", "source", "reference_cases",
            "generated_summary",
        }}
    return {"activity_id": row["activity_id"], "account_id": row["account_id"],
            "recipient": row["recipient"], "product": row["product"], "status": row["status"],
            "created_at": row["created_at"], **details}


def require_verified(db, account_id):
    verified = db.execute(
        "SELECT 1 FROM identities WHERE account_id = ? AND status = 'VERIFIED'", (account_id,)
    ).fetchone()
    if not verified:
        raise HTTPException(409, "Both sending and receiving accounts must be verified before use.")


def existing_request(db, account, request_id, fingerprint):
    previous = db.execute(
        "SELECT * FROM activity WHERE account_id = ? AND request_id = ?", (account, request_id)
    ).fetchone()
    if previous and previous["request_json"] != fingerprint:
        raise HTTPException(409, "That request ID was already used for a different operation.")
    return previous


def request_fingerprint(product, body):
    data = body.model_dump(mode="json", exclude={"request_id"})
    for name in ("amount_rupees", "quantity"):
        if name in data:
            data[name] = format(getattr(body, name).normalize(), "f")
    return json.dumps([product, data], sort_keys=True)


def add_funds(store, account, body):
    request_id = str(body.request_id)
    request_json = request_fingerprint("DEPOSIT", body)
    previous = existing_request(store.conn, account, request_id, request_json)
    if previous:
        return present(previous)

    require_verified(store.conn, account)
    amount = int(body.amount_rupees * 100)
    deposit_id = uuid.uuid4().hex
    store.post_journal("SYSTEM", account, amount, deposit_id)
    store.append("DEPOSIT", {"activity_id": deposit_id, "account_id": account, "amount_paise": amount})
    details = {"amount_paise": amount, "customer_message": "Practice funds added."}
    store.conn.execute(
        "INSERT INTO activity VALUES (?, ?, ?, ?, NULL, 'DEPOSIT', 'COMPLETED', ?, ?)",
        (deposit_id, account, request_id, request_json, json.dumps(details), now_iso()),
    )
    return present(get_activity(store.conn, deposit_id))


def open_dispute(store, account, body):
    row = get_activity(store.conn, body.activity_id)
    is_recipient = row["recipient"] == account and row["status"] == "COMPLETED"
    if row["product"] == "DEPOSIT" or not (row["account_id"] == account or is_recipient):
        raise HTTPException(404, "Activity not found.")
    previous = store.conn.execute(
        "SELECT dispute_id FROM disputes WHERE account_id = ? AND activity_id = ?",
        (account, body.activity_id),
    ).fetchone()
    if previous:
        raise HTTPException(409, "You already opened a dispute for this activity.")
    dispute_id = uuid.uuid4().hex
    store.conn.execute("INSERT INTO disputes VALUES (?, ?, ?, 'OPEN', ?, NULL, ?)",
                       (dispute_id, body.activity_id, account, body.description, now_iso()))
    store.append("DISPUTE_OPENED", {"dispute_id": dispute_id, "activity_id": body.activity_id})
    return {"dispute_id": dispute_id, "status": "OPEN"}


def units_held(db, account, symbol):
    row = db.execute("SELECT units FROM assets WHERE account_id = ? AND symbol = ?", (account, symbol)).fetchone()
    return row["units"] if row else 0


def check_funds(store, account, details):
    if details.get("side") == "SELL":
        if units_held(store.conn, account, details["symbol"]) < details["units"]:
            raise HTTPException(409, "You do not hold enough units for this sale.")
    elif store.get_balance(account) < details["amount_paise"]:
        raise HTTPException(409, "Insufficient practice balance.")


def trade_details(body, price):
    units = int(body.quantity / market.UNIT)
    total = (body.quantity * price["price_paise"]).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    if not 1 <= total <= 1_000_000_000:
        raise HTTPException(422, "Trade value must be between ₹0.01 and ₹1 crore.")
    return {"symbol": body.symbol, "side": body.side, "quantity": str(body.quantity),
            "units": units, "amount_paise": int(total), "quote": price}


def execute_activity(store, activity_id, account, recipient, product, details, timestamp):
    amount = details["amount_paise"]
    if product == "TRANSFER":
        store.post_journal(account, recipient, amount, activity_id)
    else:
        buy = details["side"] == "BUY"
        units = units_held(store.conn, account, details["symbol"])
        units += details["units"] if buy else -details["units"]
        store.conn.execute(
            "INSERT INTO assets VALUES (?, ?, ?) ON CONFLICT(account_id, symbol) "
            "DO UPDATE SET units = excluded.units",
            (account, details["symbol"], units),
        )
        source, target = (account, "PAPER_MARKET") if buy else ("PAPER_MARKET", account)
        store.post_journal(source, target, amount, activity_id)

    fields = {key: details[key] for key in ("symbol", "side", "quantity", "quote") if key in details}
    store.append(product, {"activity_id": activity_id, "from_account": account, "to_account": recipient,
                           "amount_paise": amount, "executed_at": timestamp, **fields})


def record(store, explainer, account, recipient, body, product, details, fingerprint):
    db = store.conn
    previous = existing_request(db, account, str(body.request_id), fingerprint)
    if previous:
        return present(previous)

    require_verified(db, account)
    if recipient:
        if account == recipient:
            raise HTTPException(422, "Choose a different account as the recipient.")
        require_verified(db, recipient)
    check_funds(store, account, details)

    activity_id = uuid.uuid4().hex
    timestamp = now_iso()
    amount = details["amount_paise"] / 100
    beneficiary = recipient or details["symbol"]
    features = live_features.compute(store, account, beneficiary, amount, body.device_id, product)
    result = explainer.score(features)
    score = result["score"]
    action = policy.decide(score)
    status = {"ALLOW": "COMPLETED", "STEP_UP": "PENDING", "HOLD": "PENDING", "BLOCK": "DECLINED"}[action]
    narrative = narrator.narrate(action, result["reason_codes"], result["evidence"])
    decision = store.append("RISK_DECISION", {
        "activity_id": activity_id, "from_account": account, "to_account": beneficiary,
        "product": product, "amount_rupees": amount, "score": score, "action": action,
        "reason_codes": result["reason_codes"], "model_version": "xgb-synthetic-1",
    })
    store.append("EXPLANATION", {"activity_id": activity_id, "decision_hash": decision["entry_hash"],
                                 "evidence": result["evidence"], **narrative})
    details.update(action=action, risk_score=score, reason_codes=result["reason_codes"],
                   evidence=result["evidence"], ledger_entry_hash=decision["entry_hash"], **narrative)
    if status == "COMPLETED":
        execute_activity(store, activity_id, account, recipient, product, details, timestamp)
    store.record_device(account, body.device_id)
    db.execute(
        "INSERT INTO activity VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (activity_id, account, str(body.request_id), fingerprint, recipient, product,
         status, json.dumps(details), timestamp),
    )
    return present(get_activity(db, activity_id))


def review_activity(store, activity_id, body):
    row = get_activity(store.conn, activity_id)
    if row["status"] != "PENDING":
        raise HTTPException(409, "This activity has already been decided.")
    details = json.loads(row["details"])
    if body.approved:
        require_verified(store.conn, row["account_id"])
        if row["recipient"]:
            require_verified(store.conn, row["recipient"])
        check_funds(store, row["account_id"], details)

    status = "COMPLETED" if body.approved else "DECLINED"
    store.append("ACTIVITY_REVIEWED", {"activity_id": activity_id, "status": status})
    if body.approved:
        execute_activity(store, activity_id, row["account_id"], row["recipient"], row["product"], details, now_iso())
    details["customer_message"] = "Completed after review." if body.approved else "Declined after review."
    details["review_note"] = body.note
    store.conn.execute("UPDATE activity SET status = ?, details = ? WHERE activity_id = ?",
                       (status, json.dumps(details), activity_id))
    return present(get_activity(store.conn, activity_id), analyst=True)
