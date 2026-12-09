"""Collect earlier attempts, including payments that were held or declined."""
import json
from datetime import datetime, timedelta, timezone

from feature_spec import build_features


def compute(store, sender_id, receiver_id, amount, device_id, product="TRANSFER"):
    now = datetime.now(timezone.utc)
    history = []
    first_payment = None
    recent_senders = {sender_id}

    decisions = store.conn.execute(
        "SELECT payload, ts FROM ledger WHERE event_type = 'RISK_DECISION' ORDER BY ts"
    )
    for row in decisions:
        payment = json.loads(row["payload"])
        if payment.get("product", "TRANSFER") != product:
            continue

        time = datetime.fromisoformat(row["ts"])
        sender = payment["from_account"]
        same_recipient = payment["to_account"] == receiver_id
        if sender == sender_id:
            history.append((time, payment["amount_rupees"]))
            if same_recipient and first_payment is None:
                first_payment = time
        if same_recipient and now - time <= timedelta(minutes=10):
            recent_senders.add(sender)

    device = store.conn.execute(
        "SELECT 1 FROM devices_seen WHERE account_id = ? AND device_id = ?",
        (sender_id, device_id),
    ).fetchone()
    return build_features(now, amount, history, first_payment, device is None, recent_senders)
