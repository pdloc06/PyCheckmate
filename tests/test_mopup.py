"""
The mop-up evaluation: the term that converts won pawnless endgames.

Without it, material plus piece-square tables is flat in K+Q vs K — every safe
queen move scores the same, so the search shuffles until the 50-move rule
takes the win away.

Two kinds of check. The gradient tests are exact and instant: does `evaluate()`
have an opinion, and does it keep quiet where it should? The playout test is
the one that matters, and asserts the mate actually arrives in time.
"""
import pytest

from engine import search
from engine.board import GameState, Move
from engine.eval import MOPUP_MIN_ADVANTAGE, _KBNK_PULL, evaluate
from engine.movegen import generate_legal
from engine.search import find_best_move


def _board(pieces: dict[str, str]) -> list[list[str]]:
    """Build a board array from a {square: piece} map, e.g. {'e1': 'wK'}."""
    board = [['--' for _ in range(8)] for _ in range(8)]
    for square, code in pieces.items():
        col = ord(square[0]) - ord('a')
        row = 8 - int(square[1])
        board[row][col] = code
    return board


def test_mopup_drives_the_losing_king_towards_the_edge(custom_gs):
    """
    In K+Q vs K, a Black king on the rim must score worse for Black than the
    same position with the king centralized.
    """
    centre = custom_gs(_board({'a1': 'wK', 'h8': 'wQ', 'd4': 'bK'}))
    rim = custom_gs(_board({'a1': 'wK', 'h8': 'wQ', 'd8': 'bK'}))
    assert evaluate(rim) > evaluate(centre)


def test_mopup_walks_the_winning_king_in(custom_gs):
    """
    With the losing king fixed, White should prefer its own king nearer to it.
    """
    far = custom_gs(_board({'a1': 'wK', 'h8': 'wQ', 'd8': 'bK'}))
    near = custom_gs(_board({'d6': 'wK', 'h8': 'wQ', 'd8': 'bK'}))
    assert evaluate(near) > evaluate(far)


def test_mopup_stays_quiet_without_a_mateable_advantage(custom_gs):
    """
    Bishop against knight is dead drawn, so the term must not fire: moving the
    losing king to the rim may change nothing but the king tables.
    """
    centre = custom_gs(_board({'a1': 'wK', 'c3': 'wB', 'g7': 'bN', 'd4': 'bK'}))
    rim = custom_gs(_board({'a1': 'wK', 'c3': 'wB', 'g7': 'bN', 'd8': 'bK'}))
    # A lone bishop is 330, well under the rook-sized floor the gate requires.
    assert MOPUP_MIN_ADVANTAGE > 330
    king_table_only = evaluate(rim) - evaluate(centre)
    # Same position with the bishop swapped for a rook *does* cross the floor,
    # so the difference there must be strictly larger than the tables alone.
    centre_r = custom_gs(_board({'a1': 'wK', 'c3': 'wR', 'd4': 'bK'}))
    rim_r = custom_gs(_board({'a1': 'wK', 'c3': 'wR', 'd8': 'bK'}))
    assert evaluate(rim_r) - evaluate(centre_r) > king_table_only


def test_mopup_stays_quiet_while_pawns_remain(custom_gs):
    """
    With pawns on, material and the passed-pawn terms already give the search
    a gradient; chasing the king would compete with pushing. The gate is
    pawnless positions only.
    """
    centre = custom_gs(_board({'a1': 'wK', 'c3': 'wR', 'h2': 'wP', 'd4': 'bK'}))
    rim = custom_gs(_board({'a1': 'wK', 'c3': 'wR', 'h2': 'wP', 'd8': 'bK'}))
    pawnless_centre = custom_gs(_board({'a1': 'wK', 'c3': 'wR', 'd4': 'bK'}))
    pawnless_rim = custom_gs(_board({'a1': 'wK', 'c3': 'wR', 'd8': 'bK'}))
    assert (evaluate(pawnless_rim) - evaluate(pawnless_centre)
            > evaluate(rim) - evaluate(centre))


def test_bishop_knight_corners_match_the_bishop_color():
    """
    The K+B+N table aims at corners the bishop can cover.

    A bishop controls one square colour, so the mate exists in exactly two
    corners; the wrong corner is not a slower win but no win at all.
    """
    dark, light = _KBNK_PULL[1], _KBNK_PULL[0]
    # (row, col) with row 0 = rank 8: a8=(0,0) h8=(0,7) a1=(7,0) h1=(7,7).
    a8, h8, a1, h1 = (0, 0), (0, 7), (7, 0), (7, 7)
    for corner in (a1, h8):
        assert dark[corner[0]][corner[1]] > dark[a8[0]][a8[1]]
        assert dark[corner[0]][corner[1]] > dark[h1[0]][h1[1]]
    for corner in (a8, h1):
        assert light[corner[0]][corner[1]] > light[a1[0]][a1[1]]
        assert light[corner[0]][corner[1]] > light[h8[0]][h8[1]]


def _play_out(gs: GameState, move_limit: int, depth: int = 4) -> tuple[bool, int]:
    """
    Play both sides with the search until mate, stalemate or a move cap.

    Parameters
    ----------
    gs : GameState
        Mutated in place.
    move_limit : int
        Plies to play before giving up.
    depth : int, optional
        Search depth per move; 4 converts every endgame here.

    Returns
    -------
    tuple of (bool, int)
        Whether mate was reached, and in how many plies.
    """
    # Seed the root shuffle, for the same reason `engine/tools/bench.py` does: it
    # changes how much the search prunes, so an unseeded playout is a
    # different game every run. Without this the test is exactly as much of a
    # coin flip as the bug it is checking for — measured over 20 seeds, K+R
    # vs K converted 0/20 times before this term and 20/20 after, so an
    # unseeded single run would pass or fail more or less at random.
    #
    # Seeded *in place* through the module, exactly as `bench.py` does it.
    # Two ways to get this wrong, both of which happened here: assigning a
    # bare `_root_rng = ...` creates a local and leaves the real generator
    # untouched, while rebinding `search._root_rng = Random(...)` swaps the
    # object out from under any test holding a `from engine.search import
    # _root_rng` reference. Mutating the shared object avoids both.
    search._root_rng.seed(20240719)
    for ply in range(move_limit):
        moves = generate_legal(gs)
        if not moves:
            return gs.is_checkmate, ply
        # Depth-bounded, not clock-bounded: a time limit would make the test
        # search shallower on a loaded machine and convert differently there.
        # Depth 4 in a three-piece endgame finishes far inside this.
        best = find_best_move(gs, max_depth=depth, time_limit=60.0)
        if best is None:
            return gs.is_checkmate, ply
        gs.make_move(Move.from_ai_tuple(best, gs.board))
    return False, move_limit


@pytest.mark.parametrize('piece, name', [('wQ', 'queen'), ('wR', 'rook')])
def test_lone_piece_forces_mate_inside_the_fifty_move_limit(custom_gs, piece, name):
    """
    The behaviour the term exists for: K+Q vs K and K+R vs K are converted,
    not shuffled into a draw. 100 plies is the limit the rules impose.
    """
    gs = custom_gs(_board({'e1': 'wK', 'a1': piece, 'e8': 'bK'}))
    mated, plies = _play_out(gs, move_limit=100)
    assert mated, f'K+{name} vs K was not converted in 50 moves ({plies} plies)'
    assert gs.halfmove_clock < 100
