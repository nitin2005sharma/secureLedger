"""Canonical hashing for signed ledger entries."""
import json
import hashlib

GENESIS = "0" * 64


def canonical(entry: dict) -> bytes:
    """Use a stable key order so equivalent entries produce the same bytes."""
    return json.dumps(
        entry,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    ).encode("utf-8")


def entry_hash(prev_hash: str, entry_without_hash: dict) -> str:
    h = hashlib.sha256()
    h.update(bytes.fromhex(prev_hash))
    h.update(canonical(entry_without_hash))
    return h.hexdigest()
