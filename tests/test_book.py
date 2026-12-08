"""Tests for the opening book: corpus tallying, pruning, and runtime probe."""
import random
from collections import Counter

import engine.book as book_mod
from engine.board import GameState
from engine.book import book_move
from engine.tools.build_book import prune, tally


def test_tally_counts_moves_from_each_opening_position(tmp_path):
    """Each game's opening moves are tallied under the position they were played from."""
    pgn = tmp_path / 'mini.pgn'
    pgn.write_text(
        '[Event "a"]\n\n1. e4 e5 2. Nf3 *\n\n'
        '[Event "b"]\n\n1. e4 c5 *\n\n'
        '[Event "c"]\n\n1. d4 d5 *\n'
    )
    counts = tally(pgn, max_games=10)
    start_key = GameState().zobrist_key
    assert counts[start_key]['e2e4'] == 2   # games a and b opened 1.e4
    assert counts[start_key]['d2d4'] == 1   # game c opened 1.d4


def test_prune_drops_rare_positions_and_noise_moves():
    """MIN_POS filters thin positions; MIN_MOVE filters rare moves within a kept one."""
    counts = {
        100: Counter({'e2e4': 10, 'g1h3': 1}),  # kept (11 games); g1h3 is noise
        200: Counter({'a2a3': 3}),               # dropped: only 3 < MIN_POS games
    }
    book = prune(counts)
    assert book['100'] == [('e2e4', 10)]         # g1h3 (1 < MIN_MOVE) removed
    assert '200' not in book


def test_book_move_picks_from_the_entry_and_is_none_off_book(monkeypatch):
    """A booked key yields one of its moves; an unknown key returns None."""
    monkeypatch.setattr(book_mod, '_load', lambda: {42: [('e2e4', 3), ('d2d4', 1)]})
    rng = random.Random(0)
    picks = {book_move(42, rng) for _ in range(20)}
    assert picks and picks <= {'e2e4', 'd2d4'}
    assert book_move(999, rng) is None
