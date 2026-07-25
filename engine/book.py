"""
Opening book: a Zobrist-keyed lookup of moves that strong games actually played.

Built offline by `engine/tools/build_book.py` from a corpus of 2400+ rated
games and shipped as `books/book.json`. At runtime this module is a single dict
probe: given the position's Zobrist key — the same key the search already keeps
— return a move to play *without searching at all*, or None to fall through to
the search once we leave known theory.

A position's book moves carry the weight (times played in the corpus) they were
tallied with, and `book_move` picks among them weighted at random. That favours
the mainline while still varying our openings from game to game, so a repeat
opponent cannot simply memorise our reply.

The book file is optional: with no `books/book.json` present, `book_move` always
returns None and the engine just searches from move one, exactly as before.

Pure stdlib, like the rest of `engine/` — it must load under PyPi too.
"""
import json
import random
from pathlib import Path

# books/book.json sits beside the engine package, at the repo root.
_BOOK_PATH = Path(__file__).resolve().parent.parent / 'books' / 'book.json'

# Loaded once on the first probe. None = "not loaded yet"; an empty dict means
# "loaded, but there is no book" and is a valid cached result (no reload storms).
_book: dict[int, list[tuple[str, int]]] | None = None


def _load() -> dict[int, list[tuple[str, int]]]:
    """
    Read `books/book.json` into a Zobrist-key -> weighted-moves dict.

    JSON object keys are strings, so the stored decimal keys are parsed back to
    the int Zobrist keys the search uses. A missing file yields an empty book.

    Returns
    -------
    dict of int to list of (str, int)
        Zobrist key -> list of (uci move, weight), or empty if no book exists.
    """
    if not _BOOK_PATH.exists():
        return {}
    with _BOOK_PATH.open(encoding='utf-8') as fh:
        raw = json.load(fh)
    return {int(key): [(uci, weight) for uci, weight in moves]
            for key, moves in raw.items()}


def in_book(zobrist_key: int) -> bool:
    """
    Check whether a position is still inside the book's known theory.

    The same probe `book_move` makes, without drawing a move: a position is
    "book" exactly when the corpus recorded a reply for it. Used by
    `engine.analysis` to tag reviewed moves as opening theory, which is why it
    is a membership test rather than a second copy of the opening lines.

    Parameters
    ----------
    zobrist_key : int
        The position's Zobrist key (`gs.zobrist_key`).

    Returns
    -------
    bool
        True when the book holds at least one move for this position. Always
        False when no `books/book.json` is present.
    """
    global _book
    if _book is None:
        _book = _load()
    return zobrist_key in _book


def book_move(zobrist_key: int, rng: random.Random) -> str | None:
    """
    Return a weighted-random book move for a position, or None if it is off-book.

    Parameters
    ----------
    zobrist_key : int
        The position's Zobrist key (`gs.zobrist_key`).
    rng : random.Random
        Seeded generator for the weighted choice; passing it in keeps the pick
        reproducible in tests and independent per process in play.

    Returns
    -------
    str or None
        A move in UCI notation drawn in proportion to how often the corpus
        played it, or None when the position is not in the book.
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
