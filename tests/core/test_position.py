"""The compiled engine's position: make and unmake, keys, FEN and draws."""
import random

import numpy as np
import pytest

from core.movegen import legal_moves, play_uci_move
from core.position import (
    HALFMOVE_CLOCK,
    Position,
    copy_position,
    count_repetitions,
    from_fen,
    has_insufficient_material,
    make_move,
    to_fen,
    unmake_move,
)
from tests.core.random_games import random_positions


def current_arrays(position):
    """Return the arrays that describe the position now, without its history."""
    return position.pieces, position.occupancy, position.board, position.state, position.key


def assert_same(position, expected):
    for actual, wanted in zip(current_arrays(position), current_arrays(expected), strict=True):
        np.testing.assert_array_equal(actual, wanted)


# --- Make and unmake ---
def test_unmake_restores_every_legal_move():
    for position in random_positions(games=5, plies=100, seed=3):
        before = copy_position(position)
        for move in legal_moves(position):
            make_move(position, move)
            unmake_move(position)
            assert_same(position, before)


def test_whole_game_can_be_taken_back():
    rng = random.Random(4)
    position = from_fen()
    earlier: list[Position] = []
    while len(earlier) < 200 and (moves := legal_moves(position)):
        earlier.append(copy_position(position))
        make_move(position, rng.choice(moves))
    while earlier:
        unmake_move(position)
        assert_same(position, earlier.pop())


def test_board_bitboards_and_key_agree():
    """FEN is written from `board` alone, so reading it back rebuilds the rest."""
    for position in random_positions(games=20, plies=150, seed=5):
        rebuilt = from_fen(to_fen(position))
        np.testing.assert_array_equal(position.pieces, rebuilt.pieces)
        np.testing.assert_array_equal(position.occupancy, rebuilt.occupancy)
        assert position.key[0] == rebuilt.key[0], to_fen(position)


def test_copy_is_independent():
    position = from_fen()
    copy = copy_position(position)
    play_uci_move(copy, 'e2e4')
    assert_same(position, from_fen())


# --- FEN ---
@pytest.mark.parametrize('fen', [
    'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1',
    'r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w Kq - 12 34',
    '4k3/8/8/8/3pP3/8/8/4K3 b - e3 0 40',
])
def test_fen_round_trip(fen):
    assert to_fen(from_fen(fen)) == fen


def test_fen_counters_may_be_missing():
    assert to_fen(from_fen('4k3/8/8/8/8/8/8/4K3 b - -')) == '4k3/8/8/8/8/8/8/4K3 b - - 0 1'


@pytest.mark.parametrize(('claimed', 'kept'), [
    pytest.param('r3k2r/8/8/8/8/8/8/4K2R w KQkq - 0 1',
                 'r3k2r/8/8/8/8/8/8/4K2R w Kkq - 0 1', id='castling without a rook'),
    pytest.param('4k3/8/8/8/8/8/4K3/R6R w KQ - 0 1',
                 '4k3/8/8/8/8/8/4K3/R6R w - - 0 1', id='castling with a moved king'),
    pytest.param('4k3/8/8/8/4P3/8/8/4K3 b - e3 0 1',
                 '4k3/8/8/8/4P3/8/8/4K3 b - - 0 1', id='no pawn can capture en passant'),
    pytest.param('4k3/8/8/4P3/8/8/8/4K3 w - d6 0 1',
                 '4k3/8/8/4P3/8/8/8/4K3 w - - 0 1', id='no pawn to capture en passant'),
])
def test_fen_drops_claims_the_board_contradicts(claimed, kept):
    assert to_fen(from_fen(claimed)) == kept


@pytest.mark.parametrize('fen', [
    pytest.param('', id='empty'),
    pytest.param('hello world', id='not a FEN'),
    pytest.param('4k3/8/8/8/8/8/8/4K3 x - - 0 1', id='unknown side'),
    pytest.param('4k3/8/8/8/8/8/4K3 w - - 0 1', id='seven ranks'),
    pytest.param('4k4/8/8/8/8/8/8/4K3 w - - 0 1', id='nine files'),
    pytest.param('4k2/8/8/8/8/8/8/4K3 w - - 0 1', id='seven files'),
    pytest.param('4k3/8/8/8/8/8/8/4X3 w - - 0 1', id='unknown piece'),
    pytest.param('8/8/8/8/8/8/8/4K3 w - - 0 1', id='missing king'),
    pytest.param('4k3/8/8/8/8/8/8/3KK3 w - - 0 1', id='two kings'),
    pytest.param('4k2P/8/8/8/8/8/8/4K3 w - - 0 1', id='pawn on the last rank'),
    pytest.param('4k3/8/8/8/8/8/8/4RK2 w - - 0 1', id='king could be captured'),
    pytest.param('4k3/8/8/8/8/8/8/4K3 w - z9 0 1', id='bad en passant square'),
    pytest.param('4k3/8/8/8/8/8/8/4K3 w - - -1 1', id='negative clock'),
    pytest.param('4k3/8/8/8/8/8/8/4K3 w - - x 1', id='clock is not a number'),
])
def test_bad_fen_is_refused(fen):
    with pytest.raises(ValueError):
        from_fen(fen)


# --- Draws ---
def play(position, moves):
    for move in moves.split():
        play_uci_move(position, move)


def test_repetitions_are_counted():
    position = from_fen()
    assert count_repetitions(position) == 0
    play(position, 'g1f3 g8f6 f3g1 f6g8')
    assert count_repetitions(position) == 1
    play(position, 'g1f3 g8f6 f3g1 f6g8')
    assert count_repetitions(position) == 2  # the third time on the board
    play(position, 'e2e4')
    assert count_repetitions(position) == 0


def test_lost_castling_rights_make_a_new_position():
    position = from_fen('r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1')
    play(position, 'e1e2 e8e7 e2e1 e7e8')
    assert count_repetitions(position) == 0
    play(position, 'e1e2 e8e7 e2e1 e7e8')
    assert count_repetitions(position) == 1


def test_halfmove_clock():
    position = from_fen()
    clocks = []
    for move in ['g1f3', 'd7d5', 'b1c3', 'd5d4', 'f3d4', 'g8f6']:
        play_uci_move(position, move)
        clocks.append(int(position.state[HALFMOVE_CLOCK]))
    assert clocks == [1, 0, 1, 0, 0, 1]  # pawn moves and the capture reset it


@pytest.mark.parametrize(('fen', 'expected'), [
    pytest.param('4k3/8/8/8/8/8/8/4K3 w - - 0 1', True, id='bare kings'),
    pytest.param('4k3/8/8/8/8/8/8/1N2K3 w - - 0 1', True, id='one knight'),
    pytest.param('4kb2/8/8/8/8/8/8/4K3 w - - 0 1', True, id='one bishop'),
    pytest.param('4kb2/8/8/8/8/8/8/2B1K3 w - - 0 1', True, id='bishops on the same color'),
    pytest.param('2b1k3/8/8/8/8/8/8/2B1K3 w - - 0 1', False, id='bishops on opposite colors'),
    pytest.param('4k3/8/8/8/8/8/8/1N2K1N1 w - - 0 1', False, id='two knights'),
    pytest.param('4kb2/8/8/8/8/8/8/1N2K3 w - - 0 1', False, id='knight against bishop'),
    pytest.param('4k3/8/8/8/8/8/P7/4K3 w - - 0 1', False, id='a pawn'),
    pytest.param('4k3/8/8/8/8/8/8/R3K3 w - - 0 1', False, id='a rook'),
    pytest.param('3qk3/8/8/8/8/8/8/4K3 w - - 0 1', False, id='a queen'),
])
def test_insufficient_material(fen, expected):
    """Only positions where no mate can exist count, unlike in v1.0.0."""
    assert has_insufficient_material(from_fen(fen)) == expected
