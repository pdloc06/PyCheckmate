"""The static evaluation of the compiled engine."""
import pytest

from core.bitboard import count_squares
from core.evaluate import evaluate, is_hopeless_draw
from core.position import from_fen, to_fen
from tests.core.random_games import random_positions


def mirrored(fen):
    """Swap the colors: flip the ranks, the letters' case and the side to move."""
    placement, side, *_ = fen.split()
    return f"{'/'.join(reversed(placement.split('/'))).swapcase()} {'b' if side == 'w' else 'w'} - - 0 1"


def test_colors_are_treated_alike():
    for position in random_positions(games=10, plies=120, seed=6):
        assert evaluate(position) == evaluate(from_fen(mirrored(to_fen(position))))


def test_score_is_for_the_side_to_move():
    assert evaluate(from_fen('4k3/8/8/8/8/8/8/Q3K3 w - - 0 1')) > 800
    assert evaluate(from_fen('4k3/8/8/8/8/8/8/Q3K3 b - - 0 1')) < -800


def test_known_score():
    """Pawn 100 + 20 on e4; the bare kings stand on mirrored squares."""
    assert evaluate(from_fen('4k3/8/8/8/4P3/8/8/4K3 w - - 0 1')) == 120


def test_count_squares():
    for position in random_positions(games=2, plies=60, seed=7):
        for bitboard in position.pieces:
            assert count_squares(bitboard) == int(bitboard).bit_count()


@pytest.mark.parametrize(('fen', 'expected'), [
    pytest.param('4k3/8/8/8/8/8/8/4K3 w - - 0 1', True, id='bare kings'),
    pytest.param('4kb2/8/8/8/8/8/8/1N2K3 w - - 0 1', True, id='one minor each'),
    pytest.param('4k3/8/8/8/8/8/8/1N2K1N1 w - - 0 1', True, id='two knights'),
    pytest.param('4kb2/8/8/8/8/8/8/1N2K1N1 w - - 0 1', False, id='two knights against a bishop'),
    pytest.param('4k3/8/8/8/8/8/8/2B1KB2 w - - 0 1', False, id='two bishops'),
    pytest.param('4k3/8/8/8/8/8/8/1N2KB2 w - - 0 1', False, id='bishop and knight'),
    pytest.param('4k3/8/8/8/8/8/P7/4K3 w - - 0 1', False, id='a pawn'),
])
def test_hopeless_draws(fen, expected):
    position = from_fen(fen)
    assert is_hopeless_draw(position) == expected
    if expected:
        assert evaluate(position) == 0
