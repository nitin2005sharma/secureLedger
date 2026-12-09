import hashlib
import hmac
import json
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles

from api import activity, demo_setup, identity, market
from api.schemas import (
    AccountIn, ActivityId, DemoSetupIn, DepositIn, DisputeIn, DisputeReviewIn, ReviewIn, TradeIn, TransferIn,
)
from ledger import merkle
from ledger.store import LedgerStore, now_iso
from ml import narrator
from ml.explain import Explainer


ROOT = Path(__file__).resolve().parent.parent
bearer = HTTPBearer(auto_error=False)
Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def store_for(request: Request):
    return request.app.state.store


Store = Annotated[LedgerStore, Depends(store_for)]


def account_for(store: Store, credentials: Credentials):
    if credentials:
        with store.transaction():
            row = store.conn.execute(
                "SELECT account_id FROM access_keys WHERE token_hash = ?",
                (digest(credentials.credentials),),
            ).fetchone()
        if row:
            return row["account_id"]
    raise HTTPException(401, "Enter your account access key.", headers={"WWW-Authenticate": "Bearer"})


Account = Annotated[str, Depends(account_for)]


def admin_for(request: Request, credentials: Credentials):
    if not credentials or not hmac.compare_digest(digest(credentials.credentials), request.app.state.admin_hash):
        raise HTTPException(401, "Enter the reviewer access key.", headers={"WWW-Authenticate": "Bearer"})


def require_owner(current, requested):
    if current != requested:
        raise HTTPException(403, "This account belongs to a different user.")


def load_admin_key(directory):
    configured = os.getenv("SECURELEDGER_ADMIN_KEY")
    if configured:
        if len(configured) < 24:
            raise RuntimeError("SECURELEDGER_ADMIN_KEY must be at least 24 characters.")
        return configured
    path = directory / "reviewer-key.txt"
    if not path.exists():
        path.write_text(secrets.token_urlsafe(32), encoding="utf-8")
    return path.read_text(encoding="utf-8").strip()


@asynccontextmanager
async def lifespan(app):
    directory = Path(os.getenv("SECURELEDGER_DATA_DIR", str(ROOT / "data")))
    directory.mkdir(parents=True, exist_ok=True)
    model_path = ROOT / "ml" / "models" / "xgb_model.json"
    if not model_path.is_file():
        raise RuntimeError("Run python ml/generate_data.py and python ml/train.py before starting the app.")

    db_path, key_path = directory / "secure_ledger.db", directory / "signing_key.hex"
    # Keep a prototype database and its signing key paired when using the old default location.
    if "SECURELEDGER_DATA_DIR" not in os.environ and not db_path.exists() and (ROOT / db_path.name).exists():
        db_path, key_path = ROOT / db_path.name, ROOT / key_path.name
    store = LedgerStore(str(db_path), str(key_path))
    try:
        store.conn.executescript(activity.SCHEMA)
        app.state.store = store
        app.state.explainer = Explainer(str(model_path))
        app.state.admin_hash = digest(load_admin_key(directory))
        yield
    finally:
        store.conn.close()


app = FastAPI(title="SecureLedger", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")


@app.middleware("http")
async def response_headers(request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    if not request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/", include_in_schema=False)
def home():
    return FileResponse(ROOT / "static" / "index.html", headers={
        "Content-Security-Policy": "default-src 'self'; img-src 'self' blob:; object-src 'none'; base-uri 'none'"
    })


@app.post("/accounts", status_code=201)
def create_account(body: AccountIn, store: Store):
    token = secrets.token_urlsafe(32)
    with store.transaction(write=True):
        account_id = store.create_account(body.owner_name)
        store.conn.execute("INSERT INTO access_keys VALUES (?, ?)", (digest(token), account_id))
    return {"account_id": account_id, "access_key": token}


@app.get("/me")
def profile(account: Account, store: Store):
    with store.transaction():
        row = store.conn.execute(
            "SELECT a.owner_name, i.status, i.note FROM accounts a LEFT JOIN identities i "
            "ON a.account_id = i.account_id WHERE a.account_id = ?", (account,),
        ).fetchone()
        return {"account_id": account, "owner_name": row["owner_name"],
                "balance_paise": store.get_balance(account), "kyc_status": row["status"] or "UNSUBMITTED",
                "kyc_note": row["note"]}


@app.get("/accounts/{account_id}/balance")
def balance(account_id: str, account: Account, store: Store):
    require_owner(account, account_id)
    with store.transaction():
        return {"account_id": account, "balance_rupees": store.get_balance(account) / 100}


@app.post("/kyc/sample")
def submit_sample(account: Account, store: Store):
    with store.transaction(write=True):
        return identity.submit_application(store, account, {"sample": True})


@app.post("/kyc")
def submit_identity(account: Account, store: Store,
                    document: Annotated[UploadFile, File()], selfie: Annotated[UploadFile, File()]):
    try:
        document_image = identity.clean_photo(document.file.read(identity.MAX_UPLOAD + 1))
        selfie_image = identity.clean_photo(selfie.file.read(identity.MAX_UPLOAD + 1))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    with store.transaction():
        owner = store.conn.execute("SELECT owner_name FROM accounts WHERE account_id = ?", (account,)).fetchone()
    checks = identity.check_identity(document_image, selfie_image, owner["owner_name"])
    with store.transaction(write=True):
        return identity.submit_application(store, account, checks, document_image, selfie_image)


@app.get("/review/kyc", dependencies=[Depends(admin_for)])
def identity_queue(store: Store, include_all: bool = False, account_id: str | None = None):
    with store.transaction():
        rows = store.conn.execute(
            """
            SELECT a.account_id, a.owner_name, a.created_at,
                   COALESCE(i.status, 'UNSUBMITTED') AS status,
                   i.checks, i.updated_at, i.note
            FROM accounts a
            LEFT JOIN identities i ON i.account_id = a.account_id
            WHERE (? OR i.status = 'PENDING') AND (? IS NULL OR a.account_id = ?)
            ORDER BY CASE WHEN i.status = 'PENDING' THEN 0 ELSE 1 END,
                     CASE WHEN i.status = 'PENDING' THEN i.updated_at END,
                     COALESCE(i.updated_at, a.created_at) DESC
            """, (include_all, account_id, account_id),
        )
        return [{**dict(row), "checks": json.loads(row["checks"] or "{}")} for row in rows]


@app.get("/review/kyc/{account_id}/{image_type}", dependencies=[Depends(admin_for)])
def identity_photo(account_id: str, image_type: str, store: Store):
    if image_type not in {"document", "selfie"}:
        raise HTTPException(404, "Image not found.")
    with store.transaction():
        row = store.conn.execute(
            "SELECT document, selfie FROM identities WHERE account_id = ? AND status = 'PENDING'", (account_id,),
        ).fetchone()
        if row is None or row[image_type] is None:
            raise HTTPException(404, "Image not found.")
        return Response(content=row[image_type], media_type="image/jpeg")


@app.post("/review/kyc/{account_id}", dependencies=[Depends(admin_for)])
def review_identity(account_id: str, body: ReviewIn, store: Store):
    with store.transaction(write=True):
        return identity.review_application(store, account_id, body.approved, body.note)


@app.post("/accounts/{account_id}/deposit")
def deposit(account_id: str, account: Account, body: DepositIn, store: Store):
    require_owner(account, account_id)
    with store.transaction(write=True):
        return activity.add_funds(store, account, body)


@app.post("/transfers")
def transfer(body: TransferIn, account: Account, store: Store, request: Request):
    require_owner(account, body.from_account)
    with store.transaction(write=True):
        return activity.record(
            store, request.app.state.explainer, account, body.to_account, body, "TRANSFER",
            {"amount_paise": int(body.amount_rupees * 100)}, activity.request_fingerprint("TRANSFER", body),
        )


@app.get("/market")
def market_assets():
    return [{"symbol": symbol, "name": asset[0], "market": asset[1]} for symbol, asset in market.ASSETS.items()]


@app.get("/market/{symbol}")
def market_quote(symbol: str):
    if symbol not in market.ASSETS:
        raise HTTPException(404, "Unknown asset.")
    return market.quote(symbol)


@app.get("/portfolio")
def portfolio(account: Account, store: Store):
    with store.transaction():
        rows = store.conn.execute("SELECT symbol, units FROM assets WHERE account_id = ? AND units > 0 ORDER BY symbol",
                                  (account,))
        return [{"symbol": row["symbol"], "quantity": str(row["units"] * market.UNIT)} for row in rows]


@app.post("/trades")
def trade(body: TradeIn, account: Account, store: Store, request: Request):
    request_json = activity.request_fingerprint("TRADE", body)
    with store.transaction():
        previous = activity.existing_request(store.conn, account, str(body.request_id), request_json)
        if previous:
            return activity.present(previous)
        activity.require_verified(store.conn, account)
    price = market.quote(body.symbol)
    if price["price_paise"] is None:
        raise HTTPException(503, "This quote is unavailable. Try again shortly.")
    with store.transaction(write=True):
        return activity.record(
            store, request.app.state.explainer, account, None, body, "TRADE",
            activity.trade_details(body, price), request_json,
        )


@app.get("/activity")
def history(account: Account, store: Store):
    with store.transaction():
        rows = store.conn.execute(
            "SELECT * FROM activity WHERE account_id = ? OR (recipient = ? AND status = 'COMPLETED') "
            "ORDER BY created_at DESC LIMIT 100", (account, account),
        )
        return [activity.present(row) for row in rows]


@app.get("/review/activity", dependencies=[Depends(admin_for)])
def flagged_activity(store: Store, account_id: str | None = None):
    with store.transaction():
        rows = store.conn.execute(
            "SELECT * FROM activity WHERE product != 'DEPOSIT' AND json_extract(details, '$.action') != 'ALLOW' "
            "AND (? IS NULL OR account_id = ? OR (product = 'TRANSFER' AND recipient = ?)) "
            "ORDER BY (status = 'PENDING') DESC, created_at DESC LIMIT 100",
            (account_id, account_id, account_id),
        )
        return [activity.present(row, analyst=True) for row in rows]


@app.post("/review/demo", status_code=201, dependencies=[Depends(admin_for)])
def create_reviewer_demo(body: DemoSetupIn, store: Store, request: Request):
    with store.transaction(write=True):
        return demo_setup.setup_demo(store, request.app.state.explainer, str(body.request_id))


@app.post("/review/activity/{activity_id}", dependencies=[Depends(admin_for)])
def decide_activity(activity_id: str, body: ReviewIn, store: Store):
    with store.transaction(write=True):
        return activity.review_activity(store, activity_id, body)


@app.post("/review/activity/{activity_id}/summary", dependencies=[Depends(admin_for)])
def activity_summary(activity_id: ActivityId, store: Store):
    with store.transaction():
        report = activity.present(activity.get_activity(store.conn, activity_id), analyst=True)
        if report.get("action", "ALLOW") == "ALLOW":
            raise HTTPException(409, "Only flagged activity has an investigation summary.")
        if "generated_summary" in report:
            return report["generated_summary"]
    summary = narrator.generate_summary(report)
    if summary is None:
        return {"summary": report["analyst_summary"], "source": "template", "case_ids": []}
    summary["source"] = "Ollama"
    with store.transaction(write=True):
        row = activity.get_activity(store.conn, activity_id)
        details = json.loads(row["details"])
        if "generated_summary" in details:
            return details["generated_summary"]
        details["generated_summary"] = summary
        store.conn.execute("UPDATE activity SET details = ? WHERE activity_id = ?", (json.dumps(details), activity_id))
        store.append("INVESTIGATION_SUMMARY", {"activity_id": activity_id, **summary})
    return summary


@app.post("/disputes", status_code=201)
def open_dispute(body: DisputeIn, account: Account, store: Store):
    with store.transaction(write=True):
        return activity.open_dispute(store, account, body)


@app.get("/disputes")
def disputes(account: Account, store: Store):
    with store.transaction():
        return [dict(row) for row in store.conn.execute(
            "SELECT * FROM disputes WHERE account_id = ? ORDER BY created_at DESC", (account,)
        )]


@app.get("/review/disputes", dependencies=[Depends(admin_for)])
def dispute_queue(store: Store, account_id: str | None = None):
    with store.transaction():
        rows = store.conn.execute(
            "SELECT * FROM disputes WHERE (? IS NULL OR account_id = ?) "
            "ORDER BY (status IN ('OPEN', 'IN_REVIEW')) DESC, created_at DESC LIMIT 100",
            (account_id, account_id),
        )
        return [dict(row) for row in rows]


@app.post("/review/disputes/{dispute_id}", dependencies=[Depends(admin_for)])
def review_dispute(dispute_id: str, body: DisputeReviewIn, store: Store):
    with store.transaction(write=True):
        updated = store.conn.execute(
            "UPDATE disputes SET status = ?, note = ? WHERE dispute_id = ? "
            "AND status IN ('OPEN', 'IN_REVIEW') AND status != ?", (body.status, body.note, dispute_id, body.status),
        )
        if not updated.rowcount:
            raise HTTPException(409, "This dispute cannot move to that status.")
        store.append("DISPUTE_UPDATED", {"dispute_id": dispute_id, "status": body.status})
        return {"status": body.status}


@app.get("/disputes/{dispute_id}/draft")
def complaint_draft(dispute_id: str, account: Account, store: Store):
    with store.transaction():
        dispute = store.conn.execute(
            "SELECT * FROM disputes WHERE dispute_id = ? AND account_id = ?", (dispute_id, account)
        ).fetchone()
        if dispute is None:
            raise HTTPException(404, "Dispute not found.")
        row = activity.get_activity(store.conn, dispute["activity_id"])
        item = activity.present(row)
        counterparty = item["recipient"] if item["account_id"] == account else item["account_id"]
        reference = f"ending in {counterparty[-4:]}" if counterparty else "paper market"
        if counterparty:
            verified = store.conn.execute(
                "SELECT 1 FROM identities WHERE account_id = ? AND status = 'VERIFIED'", (counterparty,)
            ).fetchone()
            if verified:
                reference = f"verified practice account {reference}"
        draft = (
            f"Subject: Request to review SecureLedger activity {item['activity_id']}\n\n"
            f"I am requesting a review of the {item['product'].lower()} recorded on {item['created_at']}. "
            f"The recorded amount is INR {item['amount_paise'] // 100}.{item['amount_paise'] % 100:02d} "
            f"and the current activity status is {item['status'].lower()}. "
            f"Counterparty reference: {reference}.\n\n"
            f"My account of the incident:\n{dispute['description']}\n\n"
            f"Dispute reference: {dispute_id}\nLedger decision: {item['ledger_entry_hash']}\n"
        )
        return {"draft": draft}


@app.get("/ledger/verify", dependencies=[Depends(admin_for)])
def verify(store: Store):
    with store.transaction():
        return store.verify_chain()


@app.get("/ledger", dependencies=[Depends(admin_for)])
def list_ledger(store: Store, limit: Annotated[int, Query(ge=1, le=200)] = 50):
    with store.transaction():
        rows = store.conn.execute("SELECT * FROM ledger ORDER BY seq DESC LIMIT ?", (limit,)).fetchall()
        return [dict(row) for row in reversed(rows)]


@app.get("/ledger/activity/{activity_id}", dependencies=[Depends(admin_for)])
def activity_audit(activity_id: ActivityId, store: Store):
    with store.transaction():
        record = activity.present(activity.get_activity(store.conn, activity_id))
        rows = store.conn.execute(
            """
            SELECT seq, event_type, ts, payload, entry_hash
            FROM ledger
            WHERE CASE WHEN json_valid(payload) THEN
                json_extract(payload, '$.activity_id') = ?
                OR (event_type = 'DISPUTE_UPDATED' AND json_extract(payload, '$.dispute_id') IN (
                    SELECT dispute_id FROM disputes WHERE activity_id = ?
                ))
            END
            ORDER BY seq
            """,
            (activity_id, activity_id),
        ).fetchall()
        integrity = store.verify_chain()
        if not integrity["ok"]:
            rows = [row for row in rows if row["seq"] < integrity["broken_at"]]
        return {
            "activity": {key: record[key] for key in (
                "activity_id", "product", "status", "amount_paise", "side", "quantity", "symbol",
            ) if key in record},
            "events": [{**dict(row), "payload": json.loads(row["payload"])} for row in rows],
            "integrity": integrity,
        }


@app.post("/ledger/checkpoint", dependencies=[Depends(admin_for)])
def checkpoint(store: Store):
    with store.transaction(write=True):
        last = store.conn.execute("SELECT COALESCE(MAX(to_seq), 0) FROM checkpoints").fetchone()[0]
        rows = store.conn.execute("SELECT seq, entry_hash FROM ledger WHERE seq > ? ORDER BY seq", (last,)).fetchall()
        if not rows:
            return {"message": "The current ledger is already checkpointed."}
        start, end = rows[0]["seq"], rows[-1]["seq"]
        root = merkle.merkle_root([row["entry_hash"] for row in rows])
        store.conn.execute(
            "INSERT INTO checkpoints (from_seq, to_seq, merkle_root, ts) VALUES (?, ?, ?, ?)",
            (start, end, root, now_iso()),
        )
        return {"from_seq": start, "to_seq": end, "merkle_root": root}


@app.get("/ledger/proof/{seq}", dependencies=[Depends(admin_for)])
def proof(seq: int, store: Store):
    with store.transaction():
        block = store.conn.execute(
            "SELECT * FROM checkpoints WHERE from_seq <= ? AND to_seq >= ? ORDER BY checkpoint_id DESC LIMIT 1",
            (seq, seq),
        ).fetchone()
        if not block:
            raise HTTPException(404, "No checkpoint covers this sequence.")
        rows = store.conn.execute(
            "SELECT seq, entry_hash FROM ledger WHERE seq BETWEEN ? AND ? ORDER BY seq",
            (block["from_seq"], block["to_seq"]),
        ).fetchall()
        leaves = [row["entry_hash"] for row in rows]
        index = next((index for index, row in enumerate(rows) if row["seq"] == seq), None)
        if index is None:
            raise HTTPException(404, "Sequence not found.")
        steps = merkle.merkle_proof(leaves, index)
        return {"seq": seq, "merkle_root": block["merkle_root"], "proof": steps,
                "verifies": merkle.verify_proof(leaves[index], steps, block["merkle_root"])}
