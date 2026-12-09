from uuid import uuid4

from fastapi import HTTPException

from api import activity, identity
from api.schemas import DepositIn, DisputeIn, TransferIn


def verified_demo_account(store, name):
    account = store.create_account(name)
    identity.submit_application(store, account, {"sample": True})
    identity.review_application(store, account, True, "Fictional identity for the reviewer demo.")
    return account


def setup_demo(store, explainer, request_id):
    previous = store.conn.execute(
        "SELECT * FROM demo_runs WHERE request_id = ?", (request_id,)
    ).fetchone()
    if previous:
        return dict(previous)

    sender = verified_demo_account(store, "Demo Sender")
    first_recipient = verified_demo_account(store, "Demo Recipient A")
    second_recipient = verified_demo_account(store, "Demo Recipient B")
    activity.add_funds(store, sender, DepositIn(amount_rupees=200_000, request_id=uuid4()))

    payments = []
    for recipient, amount in [(first_recipient, 1_200), (second_recipient, 38_000)]:
        body = TransferIn(from_account=sender, to_account=recipient, amount_rupees=amount,
                          device_id="reviewer-demo", request_id=uuid4())
        payments.append(activity.record(
            store, explainer, sender, recipient, body, "TRANSFER", {"amount_paise": amount * 100},
            activity.request_fingerprint("TRANSFER", body),
        ))

    completed, held = payments
    if completed["status"] != "COMPLETED" or held["action"] != "HOLD":
        raise HTTPException(409, "The current model produced different results for the demo payments.")

    dispute = activity.open_dispute(store, sender, DisputeIn(
        activity_id=completed["activity_id"],
        description="I recognize the recipient, but I would like the reviewer to check the amount on this sample payment.",
    ))
    result = {
        "request_id": request_id,
        "completed_payment_id": completed["activity_id"],
        "held_payment_id": held["activity_id"],
        "dispute_id": dispute["dispute_id"],
        "balance_at_setup_paise": store.get_balance(sender),
    }
    store.conn.execute(
        """INSERT INTO demo_runs
           (request_id, completed_payment_id, held_payment_id, dispute_id, balance_at_setup_paise)
           VALUES (:request_id, :completed_payment_id, :held_payment_id, :dispute_id, :balance_at_setup_paise)""",
        result,
    )
    return result
