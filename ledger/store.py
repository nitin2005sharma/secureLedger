"""The SQLite cash journal and its Ed25519-signed audit log."""
import sqlite3
import json
import datetime
import uuid
from contextlib import contextmanager
from pathlib import Path
from threading import RLock

from nacl.exceptions import BadSignatureError
from nacl.signing import SigningKey
from nacl.encoding import HexEncoder

from ledger import hashing

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    account_id   TEXT PRIMARY KEY,
    owner_name   TEXT NOT NULL,
    kyc_tier     INTEGER NOT NULL DEFAULT 1,
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS journal_entries (
    entry_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id   TEXT NOT NULL,
    direction    TEXT NOT NULL CHECK(direction IN ('DR','CR')),
    amount_paise INTEGER NOT NULL CHECK(amount_paise > 0),
    transfer_id  TEXT NOT NULL,
    ts           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS devices_seen (
    account_id   TEXT NOT NULL,
    device_id    TEXT NOT NULL,
    first_seen   TEXT NOT NULL,
    PRIMARY KEY (account_id, device_id)
);

CREATE TABLE IF NOT EXISTS ledger (
    seq          INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type   TEXT NOT NULL,
    payload      TEXT NOT NULL,
    ts           TEXT NOT NULL,
    prev_hash    TEXT NOT NULL,
    entry_hash   TEXT NOT NULL,
    signature    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS checkpoints (
    checkpoint_id INTEGER PRIMARY KEY AUTOINCREMENT,
    from_seq      INTEGER NOT NULL,
    to_seq        INTEGER NOT NULL,
    merkle_root   TEXT NOT NULL,
    ts            TEXT NOT NULL
);

CREATE TRIGGER IF NOT EXISTS trg_journal_no_update
BEFORE UPDATE ON journal_entries
BEGIN
    SELECT RAISE(ABORT, 'journal entries are append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_journal_no_delete
BEFORE DELETE ON journal_entries
BEGIN
    SELECT RAISE(ABORT, 'journal entries are append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_ledger_no_update
BEFORE UPDATE ON ledger
BEGIN
    SELECT RAISE(ABORT, 'ledger is append-only: UPDATE is blocked by trg_ledger_no_update');
END;

CREATE TRIGGER IF NOT EXISTS trg_ledger_no_delete
BEFORE DELETE ON ledger
BEGIN
    SELECT RAISE(ABORT, 'ledger is append-only: DELETE is blocked by trg_ledger_no_delete');
END;
"""


def now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


class LedgerStore:
    def __init__(self, db_path: str = "secure_ledger.db", key_path: str = "signing_key.hex"):
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.lock = RLock()
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA secure_delete = ON")
        self.conn.executescript(SCHEMA)
        self.conn.commit()
        if not Path(key_path).exists() and self.conn.execute("SELECT 1 FROM ledger LIMIT 1").fetchone():
            self.conn.close()
            raise RuntimeError("The existing ledger needs its original signing key.")
        self.signing_key = self._load_or_create_key(key_path)
        self.verify_key = self.signing_key.verify_key

    @contextmanager
    def transaction(self, *, write=False):
        # Hold the lock until the journal and its audit events commit together.
        with self.lock, self.conn:
            self.conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield

    @staticmethod
    def _load_or_create_key(key_path: str) -> SigningKey:
        p = Path(key_path)
        if p.exists():
            return SigningKey(p.read_text().strip(), encoder=HexEncoder)
        sk = SigningKey.generate()
        p.write_text(sk.encode(encoder=HexEncoder).decode())
        return sk

    def create_account(self, owner_name: str, kyc_tier: int = 0) -> str:
        account_id = uuid.uuid4().hex
        self.conn.execute(
            "INSERT INTO accounts (account_id, owner_name, kyc_tier, created_at) VALUES (?,?,?,?)",
            (account_id, owner_name, kyc_tier, now_iso()),
        )
        self.append("ACCOUNT_CREATED", {"account_id": account_id})
        return account_id

    def get_balance(self, account_id: str) -> int:
        row = self.conn.execute(
            "SELECT COALESCE(SUM(CASE WHEN direction='CR' THEN amount_paise ELSE -amount_paise END), 0) AS bal "
            "FROM journal_entries WHERE account_id = ?",
            (account_id,),
        ).fetchone()
        return row["bal"]

    def post_journal(self, from_id: str, to_id: str, amount_paise: int, transfer_id: str):
        ts = now_iso()
        self.conn.execute(
            "INSERT INTO journal_entries (account_id, direction, amount_paise, transfer_id, ts) VALUES (?,?,?,?,?)",
            (from_id, "DR", amount_paise, transfer_id, ts),
        )
        self.conn.execute(
            "INSERT INTO journal_entries (account_id, direction, amount_paise, transfer_id, ts) VALUES (?,?,?,?,?)",
            (to_id, "CR", amount_paise, transfer_id, ts),
        )

    def record_device(self, account_id: str, device_id: str):
        self.conn.execute(
            "INSERT OR IGNORE INTO devices_seen (account_id, device_id, first_seen) VALUES (?,?,?)",
            (account_id, device_id, now_iso()),
        )

    def append(self, event_type: str, payload: dict) -> dict:
        cur = self.conn.execute("SELECT seq, entry_hash FROM ledger ORDER BY seq DESC LIMIT 1")
        row = cur.fetchone()
        prev_seq, prev_hash = (row["seq"], row["entry_hash"]) if row else (0, hashing.GENESIS)

        ts = now_iso()
        entry_wo_hash = {
            "seq": prev_seq + 1,
            "event_type": event_type,
            "payload": payload,
            "ts": ts,
            "prev_hash": prev_hash,
        }
        h = hashing.entry_hash(prev_hash, entry_wo_hash)
        sig = self.signing_key.sign(bytes.fromhex(h)).signature.hex()

        self.conn.execute(
            "INSERT INTO ledger (seq, event_type, payload, ts, prev_hash, entry_hash, signature) "
            "VALUES (?,?,?,?,?,?,?)",
            (prev_seq + 1, event_type, json.dumps(payload), ts, prev_hash, h, sig),
        )
        return {"seq": prev_seq + 1, "entry_hash": h}

    def all_entries(self):
        return self.conn.execute("SELECT * FROM ledger ORDER BY seq ASC").fetchall()

    def verify_chain(self) -> dict:
        prev = hashing.GENESIS
        count = 0
        for row in self.all_entries():
            try:
                payload = json.loads(row["payload"])
            except (ValueError, TypeError):
                return {"ok": False, "broken_at": row["seq"], "reason": "invalid_payload"}
            entry_wo_hash = {
                "seq": row["seq"],
                "event_type": row["event_type"],
                "payload": payload,
                "ts": row["ts"],
                "prev_hash": prev,
            }
            if row["prev_hash"] != prev:
                return {"ok": False, "broken_at": row["seq"],
                        "reason": "link_mismatch: stored prev_hash does not match the preceding entry's hash"}
            recomputed = hashing.entry_hash(prev, entry_wo_hash)
            if recomputed != row["entry_hash"]:
                return {"ok": False, "broken_at": row["seq"],
                        "reason": "hash_mismatch: this row's content does not match its stored hash — payload was altered"}
            try:
                self.verify_key.verify(bytes.fromhex(row["entry_hash"]), bytes.fromhex(row["signature"]))
            except (BadSignatureError, ValueError):
                return {"ok": False, "broken_at": row["seq"], "reason": "bad_signature"}
            prev = row["entry_hash"]
            count += 1
        return {"ok": True, "entries": count, "head_hash": prev}
