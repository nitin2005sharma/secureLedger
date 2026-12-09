"""Merkle roots and inclusion proofs for ledger checkpoints."""
import hashlib

GENESIS = "0" * 64


def _pair_hash(left: str, right: str) -> str:
    return hashlib.sha256(bytes.fromhex(left) + bytes.fromhex(right)).hexdigest()


def merkle_root(leaf_hashes: list) -> str:
    if not leaf_hashes:
        return GENESIS
    level = list(leaf_hashes)
    while len(level) > 1:
        nxt = []
        for i in range(0, len(level), 2):
            left = level[i]
            right = level[i + 1] if i + 1 < len(level) else level[i]
            nxt.append(_pair_hash(left, right))
        level = nxt
    return level[0]


def merkle_proof(leaf_hashes: list, index: int) -> list:
    """Sibling hashes needed to recompute the root from leaf `index`,
    each tagged with which side the sibling sits on relative to the
    hash being carried up."""
    proof = []
    level = list(leaf_hashes)
    idx = index
    while len(level) > 1:
        nxt = []
        for i in range(0, len(level), 2):
            left = level[i]
            right = level[i + 1] if i + 1 < len(level) else level[i]
            if i == idx:
                proof.append({"side": "right", "hash": right})
                idx = len(nxt)
            elif i + 1 == idx:
                proof.append({"side": "left", "hash": left})
                idx = len(nxt)
            nxt.append(_pair_hash(left, right))
        level = nxt
    return proof


def verify_proof(leaf_hash: str, proof: list, root: str) -> bool:
    h = leaf_hash
    for step in proof:
        if step["side"] == "left":
            h = _pair_hash(step["hash"], h)
        else:
            h = _pair_hash(h, step["hash"])
    return h == root
