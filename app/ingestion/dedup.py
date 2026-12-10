"""Fingerprints for duplicate detection.

- sha256 of the file bytes: the exact same file (re-upload, or same file under another name).
- content hash of the normalised text: same content saved in a different file.
- 64-bit SimHash of word 3-grams: near-duplicates (a few words changed).
"""

import hashlib
import re

_WORD = re.compile(r"\w+")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def normalise(text: str) -> str:
    return " ".join(_WORD.findall(text.lower()))


def content_hash(text: str) -> str:
    return hashlib.sha256(normalise(text).encode()).hexdigest()


def simhash(text: str, ngram: int = 3) -> int:
    """64-bit SimHash, returned as a signed int so it fits a Postgres BIGINT."""
    words = _WORD.findall(text.lower())
    if not words:
        return 0
    grams = [" ".join(words[i : i + ngram]) for i in range(max(len(words) - ngram + 1, 1))]
    weights = [0] * 64
    for gram in grams:
        h = int.from_bytes(hashlib.blake2b(gram.encode(), digest_size=8).digest(), "big")
        for bit in range(64):
            weights[bit] += 1 if h >> bit & 1 else -1
    value = sum(1 << bit for bit in range(64) if weights[bit] > 0)
    return value - (1 << 64) if value >= 1 << 63 else value


def hamming(a: int, b: int) -> int:
    return ((a ^ b) & ((1 << 64) - 1)).bit_count()
