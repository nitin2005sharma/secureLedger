"""Run the project demo against a fresh database, without starting a server."""

import io
import os
from concurrent.futures import ThreadPoolExecutor
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from PIL import Image

from api.main import app


def result(response, expected=200):
    if response.status_code != expected:
        raise AssertionError(f"Expected HTTP {expected}, got {response.status_code}: {response.text}")
    return response.json()


def ensure(condition, message):
    if not condition:
        raise AssertionError(message)


def new_account(client, name):
    body = result(client.post("/accounts", json={"owner_name": name}), 201)
    return body["account_id"], {"Authorization": f"Bearer {body['access_key']}"}


def verify_account(client, account_id, reviewer):
    result(client.post(f"/review/kyc/{account_id}", headers=reviewer,
                       json={"approved": True, "note": "Sample identity reviewed."}))


def check_reviewer_demo(client, reviewer):
    payload = {"request_id": str(uuid4())}
    result(client.post("/review/demo", json=payload), 401)
    with ThreadPoolExecutor(max_workers=2) as workers:
        runs = list(workers.map(
            lambda _: result(client.post("/review/demo", headers=reviewer, json=payload), 201), range(2)
        ))
    setup = runs[0]
    ensure(setup == runs[1] and setup["balance_at_setup_paise"] == 19_880_000,
           "Demo retries should return the same scenario with the expected starting balance.")
    completed = result(client.get(f"/ledger/activity/{setup['completed_payment_id']}", headers=reviewer))
    held = result(client.get(f"/ledger/activity/{setup['held_payment_id']}", headers=reviewer))
    ensure(completed["activity"]["status"] == "COMPLETED" and held["activity"]["status"] == "PENDING",
           "The demo should produce one completed payment and one held payment.")
    ensure(completed["integrity"]["ok"] and completed["integrity"] == held["integrity"],
           "The demo's signed ledger should verify.")
    ensure(held["events"][0]["payload"]["action"] == "HOLD" and len(held["events"]) == 2,
           "The held payment must be screened without posting funds.")
    disputes = result(client.get("/review/disputes", headers=reviewer))
    related = next(row for row in disputes if row["dispute_id"] == setup["dispute_id"])
    ensure(related["status"] == "OPEN" and related["activity_id"] == setup["completed_payment_id"],
           "The demo dispute should be open and linked to the completed payment.")
    fresh, owner = new_account(client, "Demo Sender")
    for queue in ("activity", "disputes"):
        path = f"/review/{queue}?account_id={fresh}"
        result(client.get(path, headers=owner), 401)
        ensure(result(client.get(path, headers=reviewer)) == [], "Another account's cases appeared.")
    identities = result(client.get(f"/review/kyc?include_all=true&account_id={fresh}", headers=reviewer))
    ensure([row["account_id"] for row in identities] == [fresh], "Wrong identity in account view.")
    sender = related["account_id"]
    flags = result(client.get(f"/review/activity?account_id={sender}", headers=reviewer))
    ensure(any(row["activity_id"] == setup["held_payment_id"] for row in flags), "Missing sender flag.")
    print("One-click reviewer demo created the expected cases and handled concurrent retries.")


def run(client, reviewer):
    priya, priya_key = new_account(client, "Priya")
    rohit, rohit_key = new_account(client, "Rohit")
    kabir, kabir_key = new_account(client, "Kabir")
    result(client.get("/me"), 401)
    result(client.get("/review/kyc", headers=priya_key), 401)

    directory = "/review/kyc?include_all=true"
    result(client.get(directory, headers=priya_key), 401)
    users = result(client.get(directory, headers=reviewer))
    ensure(any(row["account_id"] == kabir and row["status"] == "UNSUBMITTED" for row in users),
           "Accounts must be visible before identity submission.")

    deposit = {"amount_rupees": "200000.00", "request_id": str(uuid4())}
    deposit_path = f"/accounts/{priya}/deposit"
    result(client.post(deposit_path, headers=priya_key, json=deposit), 409)
    for account, headers in [(priya, priya_key), (rohit, rohit_key)]:
        result(client.post("/kyc/sample", headers=headers))
        verify_account(client, account, reviewer)

    photo = io.BytesIO()
    Image.new("RGB", (120, 120), "#779783").save(photo, format="PNG")
    files = {name: (f"{name}.png", photo.getvalue(), "image/png") for name in ("document", "selfie")}
    result(client.post("/kyc", headers=kabir_key, files=files))
    photo_path = f"/review/kyc/{kabir}/document"
    result(client.get(photo_path, headers=priya_key), 401)
    response = client.get(photo_path, headers=reviewer)
    ensure(response.status_code == 200 and response.headers["content-type"] == "image/jpeg",
           "Reviewer could not open the sample document.")
    verify_account(client, kabir, reviewer)
    result(client.get(photo_path, headers=reviewer), 404)
    users = result(client.get(directory, headers=reviewer))
    reviewed = next(row for row in users if row["account_id"] == kabir)
    ensure(reviewed["status"] == "VERIFIED" and reviewed["note"], "Review details disappeared.")
    ensure(not result(client.get("/review/kyc", headers=reviewer)), "Pending queue includes reviewed users.")
    print("KYC gate, reviewer access, and sample image review passed.")

    with ThreadPoolExecutor(max_workers=2) as workers:
        funding = list(workers.map(lambda _: result(client.post(deposit_path, headers=priya_key, json=deposit)),
                                   range(2)))
    ensure(funding[0]["activity_id"] == funding[1]["activity_id"], "Retry created a second deposit.")
    ensure(result(client.get("/me", headers=priya_key))["balance_paise"] == 20_000_000,
           "Duplicate funding changed the balance.")

    _, fresh_key = new_account(client, "Priya")
    ensure(result(client.get("/activity", headers=fresh_key)) == [],
           "A new account with the same name inherited transactions.")
    ensure(result(client.get("/disputes", headers=fresh_key)) == [],
           "A new account inherited disputes.")
    ensure(result(client.get("/activity", headers=priya_key)),
           "The original account lost its transaction history.")
    result(client.post(deposit_path, headers=priya_key, json={**deposit, "amount_rupees": "100"}), 409)
    result(client.post(deposit_path, headers=rohit_key, json=deposit), 403)
    print("Concurrent funding retries and account authorization passed.")

    for n in range(8):
        payment = {
            "from_account": priya, "to_account": rohit, "amount_rupees": str(1020 + 30 * n),
            "device_id": "demo-browser", "request_id": str(uuid4()),
        }
        ordinary = result(client.post("/transfers", headers=priya_key, json=payment))
        if n == 0:
            payment_id = ordinary["activity_id"]
            ensure(ordinary["status"] == "COMPLETED", f"Expected ordinary payment to complete: {ordinary}")
            ensure(result(client.post("/transfers", headers=priya_key, json=payment))["activity_id"] == payment_id,
                   "Repeated payment used a different reference.")

    balance = result(client.get("/me", headers=priya_key))["balance_paise"]
    unusual = {**payment, "to_account": kabir, "amount_rupees": "38000", "request_id": str(uuid4())}
    flagged = result(client.post("/transfers", headers=priya_key, json=unusual))
    ensure(flagged["status"] == "PENDING", f"Expected the model to hold this sample payment: {flagged}")
    ensure(result(client.get("/me", headers=priya_key))["balance_paise"] == balance,
           "A flagged payment moved money before review.")
    audit_path = f"/ledger/activity/{flagged['activity_id']}"
    result(client.get(audit_path, headers=priya_key), 401)
    result(client.get(f"/ledger/activity/{uuid4().hex}", headers=reviewer), 404)
    pending_audit = result(client.get(audit_path, headers=reviewer))
    ensure(pending_audit["integrity"]["ok"] and pending_audit["activity"]["status"] == "PENDING",
           "Pending payment audit should have a valid ledger and a pending status.")
    expected = ["RISK_DECISION", "EXPLANATION"]
    ensure([event["event_type"] for event in pending_audit["events"]] == expected,
           "A held payment should have a decision and explanation before any posting.")
    queue = result(client.get("/review/activity", headers=reviewer))
    evidence = next(row for row in queue if row["activity_id"] == flagged["activity_id"])
    ensure(bool(evidence["analyst_summary"] and evidence["evidence"]), "Flagged activity has no evidence.")
    summary = result(client.post(f"/review/activity/{flagged['activity_id']}/summary", headers=reviewer))
    ensure(bool(summary["summary"]), "Investigation did not return a summary.")
    path = f"/review/activity/{flagged['activity_id']}"
    review = {"approved": True, "note": "Sample payment confirmed by reviewer."}
    ensure(result(client.post(path, headers=reviewer, json=review))["status"] == "COMPLETED",
           "Reviewer could not release the payment.")
    result(client.post(path, headers=reviewer, json=review), 409)
    ensure(result(client.get("/me", headers=priya_key))["balance_paise"] == balance - 3_800_000,
           "The reviewed payment did not debit the expected amount exactly once.")
    completed_audit = result(client.get(audit_path, headers=reviewer))
    expected.extend(["ACTIVITY_REVIEWED", "TRANSFER"])
    ensure([event["event_type"] for event in completed_audit["events"]] == expected,
           "The audit should show reviewer approval before a single posting.")
    print("Fraud screening held a payment, explained the decision, and released it once after approval.")

    for symbol, quantity in [("RELIANCE", "1"), ("ETH", "0.001")]:
        quote = result(client.get(f"/market/{symbol}"))
        ensure(quote["price_paise"] > 0, f"Missing sample quote for {symbol}.")
        for side in ("BUY", "SELL"):
            order = result(client.post("/trades", headers=priya_key, json={
                "symbol": symbol, "side": side, "quantity": quantity,
                "device_id": "demo-browser", "request_id": str(uuid4()),
            }))
            if order["status"] == "PENDING":
                path = f"/review/activity/{order['activity_id']}"
                review = {"approved": True, "note": "Sample order reviewed."}
                order = result(client.post(path, headers=reviewer, json=review))
                result(client.post(path, headers=reviewer, json=review), 409)
            ensure(order["status"] == "COMPLETED", f"Expected {side} order for {symbol} to complete: {order}")
        ensure(result(client.get("/portfolio", headers=priya_key)) == [], f"Unexpected {symbol} holdings remain.")
    print("Stock and crypto positions opened and closed.")

    incoming = result(client.get("/activity", headers=rohit_key))
    ensure(any(row["activity_id"] == payment_id for row in incoming), "Recipient could not see the payment.")
    dispute = result(client.post("/disputes", headers=rohit_key, json={
        "activity_id": payment_id, "description": "Please review this demo payment.",
    }), 201)
    dispute_id = dispute["dispute_id"]
    draft_path = f"/disputes/{dispute_id}/draft"
    result(client.get(draft_path, headers=kabir_key), 404)
    draft = result(client.get(draft_path, headers=rohit_key))["draft"]
    ensure(payment_id in draft and priya not in draft, "Complaint draft disclosed the full counterparty ID.")
    result(client.post(f"/review/disputes/{dispute_id}", headers=reviewer,
                       json={"status": "RESOLVED", "note": "The sample dispute was investigated."}))
    ensure(result(client.get("/disputes", headers=rohit_key))[0]["status"] == "RESOLVED",
           "User could not see the dispute decision.")
    original_audit = result(client.get(f"/ledger/activity/{payment_id}", headers=reviewer))
    ensure([event["event_type"] for event in original_audit["events"]] ==
           ["RISK_DECISION", "EXPLANATION", "TRANSFER", "DISPUTE_OPENED", "DISPUTE_UPDATED"],
           "The original payment audit should also show its dispute history in order.")
    print("Recipient dispute, redacted complaint draft, and resolution passed.")

    verification = result(client.get("/ledger/verify", headers=reviewer))
    ensure(verification["ok"], f"Ledger verification failed: {verification}")
    block = result(client.post("/ledger/checkpoint", headers=reviewer))
    proof = result(client.get(f"/ledger/proof/{block['to_seq']}", headers=reviewer))
    ensure(proof["verifies"], "Merkle proof did not verify.")
    print(f"Verified {verification['entries']} signed ledger entries and a Merkle inclusion proof.")
    check_reviewer_demo(client, reviewer)


if __name__ == "__main__":
    with TemporaryDirectory(prefix="secureledger-demo-") as directory, patch.dict(os.environ, {
        "SECURELEDGER_DATA_DIR": directory,
        "SECURELEDGER_ADMIN_KEY": uuid4().hex,
        "SECURELEDGER_LIVE_QUOTES": "0",
        "SECURELEDGER_OLLAMA_MODEL": "off",
        "SECURELEDGER_TESSERACT": "",
        "SECURELEDGER_FACE_DETECTOR": "",
        "SECURELEDGER_FACE_RECOGNIZER": "",
    }):
        reviewer = {"Authorization": f"Bearer {os.environ['SECURELEDGER_ADMIN_KEY']}"}
        with TestClient(app) as client:
            run(client, reviewer)
