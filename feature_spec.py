"""Use the same inputs for training and live scoring."""
import math
import statistics
from datetime import timedelta

FEATURE_NAMES = [
    "amount",
    "log1p_amount",
    "is_new_beneficiary",
    "beneficiary_age_hours",
    "sender_txn_count_1h",
    "sender_txn_count_24h",
    "sender_cumulative_amount_24h",
    "amount_zscore_sender_hist",
    "device_is_new",
    "beneficiary_fan_in_10min",
]


def build_features(now, amount, history, first_payment, new_device, recent_senders):
    hourly_count = sum(now - time <= timedelta(hours=1) for time, _ in history)
    daily_amounts = [value for time, value in history if now - time <= timedelta(days=1)]

    deviation = 0.0
    if len(history) >= 5:
        amounts = [value for _, value in history]
        spread = statistics.pstdev(amounts) or 1.0
        deviation = (amount - statistics.mean(amounts)) / spread

    # The trained model uses one year for both new recipients and older relationships.
    age_hours = 8760.0
    if first_payment is not None:
        age_hours = min(age_hours, (now - first_payment).total_seconds() / 3600)

    return {
        "amount": amount,
        "log1p_amount": math.log1p(amount),
        "is_new_beneficiary": int(first_payment is None),
        "beneficiary_age_hours": age_hours,
        "sender_txn_count_1h": hourly_count,
        "sender_txn_count_24h": len(daily_amounts),
        "sender_cumulative_amount_24h": sum(daily_amounts),
        "amount_zscore_sender_hist": deviation,
        "device_is_new": int(new_device),
        "beneficiary_fan_in_10min": len(recent_senders),
    }
