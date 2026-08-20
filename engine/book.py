"""
Opening book: a Zobrist-keyed lookup of moves strong games actually played.

Built offline by `engine/tools/build_book.py` and shipped as `books/book.json`.
At runtime this is one dict probe on the key the search already keeps: return a
move to play *without searching*, or None once the game leaves known theory.

Each book move carries the weight (times played in the corpus) it was tallied
with, and `book_move` picks among them weighted at random — favouring the
mainline while still varying openings, so a repeat opponent cannot memorise
the reply.

The book file is optional: without it, `book_move` always returns None and the
engine searches from move one.

Pure stdlib, like the rest of `engine/`.
"""
import json
import random
from pathlib import Path

# books/book.json sits at the repo root, beside the engine package
_BOOK_PATH = Path(__file__).resolve().parent.parent / 'books' / 'book.json'

# Loaded on the first probe. None means "not loaded"; an empty dict means
# "loaded, no book" and is a valid cached result — no reload storms.
_book: dict[int, list[tuple[str, int]]] | None = None


def _load() -> dict[int, list[tuple[str, int]]]:
    """
    Read `books/book.json` into a Zobrist key -> [(uci, weight)] dict.

    JSON keys are strings, so they are parsed back to the int keys the search
    uses. A missing file gives an empty book.
    """
    if not _BOOK_PATH.exists():
        return {}
    with _BOOK_PATH.open(encoding='utf-8') as fh:
        raw = json.load(fh)
    return {int(key): [(uci, weight) for uci, weight in moves]
            for key, moves in raw.items()}


def in_book(zobrist_key: int) -> bool:
    """
    Is this position still inside known theory?

    The same probe `book_move` makes, without drawing a move. `engine.analysis`
    uses it to tag reviewed moves as theory — one book, one source of truth,
    rather than a second hand-written table of openings.

    Returns
    -------
    bool
        False for every position when no book file is present.
    """
    global _book
    if _book is None:
        _book = _load()
    return zobrist_key in _book


def book_move(zobrist_key: int, rng: random.Random) -> str | None:
    """
    A weighted-random book move, or None when the position is off-book.

    Parameters
    ----------
    zobrist_key : int
        The position's key (`gs.zobrist_key`).
    rng : random.Random
        Generator for the weighted choice. Passed in so tests can seed it and
        each playing process stays independent.

    Returns
    -------
    str or None
        UCI notation, drawn in proportion to how often the corpus played it.
    """
    global _book
    if _book is None:
        _book = _load()
    entry = _book.get(zobrist_key)
    if not entry:
        return None
    moves = [uci for uci, _ in entry]
    weights = [weight for _, weight in entry]
    return rng.choices(moves, weights=weights, k=1)[0]
