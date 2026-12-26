"""
The transposition table: search results remembered by position key.

Different move orders reach the same position, so a stored result saves
searching it again. The table is one array with two words per entry: the full
key, then the packed result.

Bits of a packed result:

    0-15 move | 16-31 score + 32768 | 32-39 depth | 40-41 bound | 42-47 age
"""
from typing import NamedTuple

import numpy as np

from core.bitboard import to_int64
from core.jit import compiled

# A bound says what the stored score proves about the real one
NO_ENTRY, UPPER_BOUND, LOWER_BOUND, EXACT = range(4)

# Scores above this, or below its negative, mean "mate in N plies"
MATE = 30_000
MAX_PLY = 128
MATE_THRESHOLD = MATE - MAX_PLY

SCORE_OFFSET = 32_768
AGES = 64


class Entry(NamedTuple):
    """One unpacked result; `bound` is `NO_ENTRY` when the key was not found."""

    move: int
    score: int
    depth: int
    bound: int


def create_table(megabytes: int) -> np.ndarray:
    """Allocate the largest power-of-two table that fits in the given size."""
    entries = 1
    while entries * 2 * 16 <= megabytes * 1024 * 1024:
        entries *= 2
    return np.zeros(entries * 2, dtype=np.uint64)


@compiled
def _slot(table: np.ndarray, key: np.uint64) -> int:
    """Return where this key's entry starts."""
    return to_int64(key & np.uint64(len(table) // 2 - 1)) * 2


@compiled
def _bits(packed: np.uint64, shift: int, mask: int) -> int:
    """Read one field of a packed result."""
    return to_int64((packed >> np.uint64(shift)) & np.uint64(mask))


@compiled
def find_entry(table: np.ndarray, key: np.uint64, ply: int) -> Entry:
    """
    Look a position up.

    Mate scores are stored as a distance from the position itself, and turned
    back into a distance from the root here.
    """
    slot = _slot(table, key)
    packed = table[slot + 1]
    if table[slot] != key or packed == np.uint64(0):
        return Entry(0, 0, 0, NO_ENTRY)
    score = _bits(packed, 16, 0xFFFF) - SCORE_OFFSET
    if score >= MATE_THRESHOLD:
        score -= ply
    elif score <= -MATE_THRESHOLD:
        score += ply
    return Entry(_bits(packed, 0, 0xFFFF), score, _bits(packed, 32, 0xFF), _bits(packed, 40, 3))


@compiled
def store_entry(table: np.ndarray, key: np.uint64, ply: int, age: int, entry: Entry) -> None:
    """Save a result, unless a deeper one from the same search holds the slot."""
    slot = _slot(table, key)
    old = table[slot + 1]
    if old != np.uint64(0) and _bits(old, 42, 63) == age and _bits(old, 32, 0xFF) > entry.depth:
        return
    score = entry.score
    if score >= MATE_THRESHOLD:
        score += ply
    elif score <= -MATE_THRESHOLD:
        score -= ply
    table[slot] = key
    table[slot + 1] = np.uint64(
        entry.move | (score + SCORE_OFFSET) << 16 | entry.depth << 32 | entry.bound << 40 | age << 42
    )
