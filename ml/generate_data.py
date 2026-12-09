"""Generate a reproducible set of synthetic payments for model training."""
import sys
import random
import datetime
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent.parent))
import pandas as pd
from feature_spec import build_features

random.seed(7)

FIRST_NAMES = ["Priya", "Rohit", "Ananya", "Karan", "Sneha", "Arjun", "Meera", "Vikram",
               "Divya", "Aman", "Neha", "Rahul", "Pooja", "Sanjay", "Kavya", "Rohan",
               "Isha", "Aditya", "Tanvi", "Yash", "Simran", "Dev", "Riya", "Nikhil"]

PERSONAS = {
    "salaried_regular":  dict(n=220, amount_mean=3500, amount_sd=1800, txns_per_day=0.9,  active_hours=(8, 22)),
    "small_merchant":    dict(n=90,  amount_mean=6500, amount_sd=4200, txns_per_day=2.4,  active_hours=(9, 21)),
    "student":           dict(n=130, amount_mean=900,  amount_sd=600,  txns_per_day=0.6,  active_hours=(10, 23)),
    "elderly_low_freq":  dict(n=70,  amount_mean=4200, amount_sd=2500, txns_per_day=0.15, active_hours=(9, 18)),
    "mule_account":      dict(n=25,  amount_mean=8000, amount_sd=5000, txns_per_day=0.1,  active_hours=(0, 23)),
}

SIM_DAYS = 45
START = datetime.datetime(2026, 6, 1)


def build_users():
    users, uid = [], 0
    for persona, cfg in PERSONAS.items():
        for _ in range(cfg["n"]):
            users.append({"user_id": f"U{uid:04d}", "name": f"{random.choice(FIRST_NAMES)}{uid}",
                          "persona": persona, **cfg})
            uid += 1
    return users


def simulate():
    users = build_users()
    by_id = {u["user_id"]: u for u in users}
    normal_users = [u for u in users if u["persona"] != "mule_account"]
    mule_users = [u for u in users if u["persona"] == "mule_account"]
    events = []

    # Legitimate background traffic
    for u in normal_users:
        t = START
        counterparties = random.sample(
            [x["user_id"] for x in normal_users if x["user_id"] != u["user_id"]],
            k=min(5, len(normal_users) - 1),
        )
        device = f"dev-{u['user_id']}-A"
        end = START + datetime.timedelta(days=SIM_DAYS)
        while t < end:
            gap_hours = random.expovariate(u["txns_per_day"] / 24) if u["txns_per_day"] > 0 else 9999
            t = t + datetime.timedelta(hours=gap_hours)
            if t >= end:
                break
            lo, hi = u["active_hours"]
            if not (lo <= t.hour <= hi):
                continue
            amt = max(50, round(random.gauss(u["amount_mean"], u["amount_sd"]), -1))
            receiver = random.choice(counterparties)
            events.append(dict(ts=t, sender=u["user_id"], receiver=receiver,
                                amount=amt, device=device, label=0, pattern=None))

    # APP fraud
    app_fraud_senders = random.sample(normal_users, k=70)
    for u in app_fraud_senders:
        t = START + datetime.timedelta(days=random.uniform(12, SIM_DAYS - 2))
        t = t.replace(hour=random.choice([22, 23, 0, 1]), minute=random.randint(0, 59))
        amt = round(u["amount_mean"] * random.uniform(8, 16), -1)
        receiver = f"NEW-{u['user_id']}"
        events.append(dict(ts=t, sender=u["user_id"], receiver=receiver,
                            amount=amt, device=f"dev-{u['user_id']}-A", label=1, pattern="app_fraud"))

    # Account takeover
    remaining = [u for u in normal_users if u not in app_fraud_senders]
    ato_senders = random.sample(remaining, k=45)
    for u in ato_senders:
        t0 = START + datetime.timedelta(days=random.uniform(5, SIM_DAYS - 2))
        new_device = f"dev-{u['user_id']}-ATO"
        for k in range(random.randint(2, 4)):
            t = t0 + datetime.timedelta(minutes=k * random.uniform(2, 6))
            amt = round(u["amount_mean"] * random.uniform(2, 5), -1)
            events.append(dict(ts=t, sender=u["user_id"], receiver=f"NEW-{u['user_id']}-{k}",
                                amount=amt, device=new_device, label=1, pattern="account_takeover"))

    # Mule ring
    for mule in mule_users:
        senders = random.sample(normal_users, k=random.randint(8, 14))
        t0 = START + datetime.timedelta(days=random.uniform(5, SIM_DAYS - 2))
        for s in senders:
            t = t0 + datetime.timedelta(minutes=random.uniform(0, 9))
            amt = round(random.uniform(2000, 9000), -1)
            events.append(dict(ts=t, sender=s["user_id"], receiver=mule["user_id"],
                                amount=amt, device=f"dev-{s['user_id']}-A", label=1, pattern="mule_ring"))

    # Structuring
    remaining2 = [u for u in remaining if u not in ato_senders]
    structuring_senders = random.sample(remaining2, k=40)
    for u in structuring_senders:
        t0 = START + datetime.timedelta(days=random.uniform(5, SIM_DAYS - 2))
        receiver = f"NEW-{u['user_id']}-STR"
        for k in range(random.randint(5, 8)):
            t = t0 + datetime.timedelta(minutes=k * random.uniform(20, 50))
            amt = round(random.uniform(8500, 9900), -1)  # just under a naive 10,000 rule
            events.append(dict(ts=t, sender=u["user_id"], receiver=receiver,
                                amount=amt, device=f"dev-{u['user_id']}-A", label=1, pattern="structuring"))

    events.sort(key=lambda e: e["ts"])
    return by_id, events


def featurize(by_id, events):
    """Add each payment to the history only after calculating its features."""
    sender_hist = {}
    sender_devices = {}
    pair_first_seen = {}
    beneficiary_inbound = {}
    rows = []

    for index, event in enumerate(events):
        time = event["ts"]
        sender = event["sender"]
        receiver = event["receiver"]
        amount = event["amount"]
        device = event["device"]

        inbound = beneficiary_inbound.get(receiver, [])
        recent_senders = {account for timestamp, account in inbound
                          if time - timestamp <= datetime.timedelta(minutes=10)}
        recent_senders.add(sender)
        features = build_features(
            time, amount, sender_hist.get(sender, []), pair_first_seen.get((sender, receiver)),
            device not in sender_devices.get(sender, set()), recent_senders,
        )
        rows.append({
            "transaction_id": f"T{index:06d}",
            "timestamp": time.isoformat(),
            "sender_id": sender,
            "receiver_id": receiver,
            "sender_persona": by_id.get(sender, {}).get("persona", "external"),
            **features,
            "would_rule_flag": int(amount > 10000),
            "fraud_pattern": event["pattern"],
            "is_fraud": event["label"],
        })

        sender_hist.setdefault(sender, []).append((time, amount))
        sender_devices.setdefault(sender, set()).add(device)
        pair_first_seen.setdefault((sender, receiver), time)
        beneficiary_inbound.setdefault(receiver, []).append((time, sender))

    return pd.DataFrame(rows)


if __name__ == "__main__":
    by_id, events = simulate()
    df = featurize(by_id, events)
    out = Path(__file__).parent / "data"
    out.mkdir(exist_ok=True)
    df.to_csv(out / "transactions.csv", index=False)
    print(f"generated {len(df)} transactions, {int(df['is_fraud'].sum())} labelled fraud "
          f"({df['is_fraud'].mean()*100:.2f}%)")
    print(df["fraud_pattern"].value_counts(dropna=True).to_string())
    print(f"\nwritten to {out / 'transactions.csv'}")
