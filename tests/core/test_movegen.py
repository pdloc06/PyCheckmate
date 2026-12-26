"""Legal moves of the compiled engine: perft, v1.0.0 as a second opinion, special moves."""
import random

import numpy as np
import pytest

from core.movegen import (
    MAX_MOVES,
    count_positions,
    generate_moves,
    is_checkmate,
    is_stalemate,
    keep_legal_moves,
    legal_moves,
    parse_uci_move,
    play_uci_move,
)
from core.perft import KNOWN_COUNTS
from core.position import (
    EMPTY,
    EN_PASSANT,
    MAX_MOVES_MADE,
    MOVES_MADE,
    from_fen,
    is_promotion,
    make_move,
    move_kind,
    move_target,
    move_to_uci,
    to_fen,
)
from engine.board import GameState, Move
from engine.movegen import generate_legal
from tests.core.random_games import random_positions

PERFT_FENS = {name: fen for name, fen, _, _ in KNOWN_COUNTS}


def uci_moves(fen):
    """Return the legal moves of a position as UCI text."""
    return {move_to_uci(move) for move in legal_moves(from_fen(fen))}


# Counts from https://www.chessprogramming.org/Perft_Results, at depths that
# stay fast. `python -m core.perft` goes deeper.
@pytest.mark.parametrize(('name', 'depth', 'expected'), [
    ('start', 1, 20),
    ('start', 2, 400),
    ('start', 3, 8_902),
    ('start', 4, 197_281),
    ('kiwipete', 3, 97_862),
    ('endgame', 5, 674_624),
    ('promotions', 4, 422_333),
    ('middlegame', 4, 2_103_487),
])
def test_perft(name, depth, expected):
    assert count_positions(from_fen(PERFT_FENS[name]), depth) == expected


def test_legal_moves_match_v1():
    """Two engines written separately agree on every position of random games."""
    rng = random.Random(1)
    for _ in range(20):
        position, v1 = from_fen(), GameState()
        for _ in range(120):
            moves = {move_to_uci(move): move for move in legal_moves(position)}
            v1_moves = {
                Move.from_ai_tuple(move, v1.board).get_uci_notation(): move
                for move in generate_legal(v1, for_ai=True)
            }
            assert set(moves) == set(v1_moves), to_fen(position)
            if not moves:
                break
            choice = rng.choice(sorted(moves))
            make_move(position, moves[choice])
            v1.make_ai_move(v1_moves[choice])


def test_noisy_moves_are_the_captures_and_promotions():
    buffer = np.zeros(MAX_MOVES, dtype=np.int64)
    for position in random_positions(games=10, plies=120, seed=2):
        count = keep_legal_moves(position, buffer, generate_moves(position, buffer, True))
        expected = {
            move for move in legal_moves(position)
            if position.board[move_target(move)] != EMPTY
            or is_promotion(move) or move_kind(move) == EN_PASSANT
        }
        assert {int(move) for move in buffer[:count]} == expected, to_fen(position)


@pytest.mark.parametrize(('fen', 'expected'), [
    pytest.param('4k3/8/8/8/8/8/8/R3K2R w KQ - 0 1', {'e1g1', 'e1c1'}, id='both sides'),
    pytest.param('4k3/8/8/8/8/8/8/R3K2R w - - 0 1', set(), id='no rights left'),
    pytest.param('4k3/8/8/8/8/8/8/RN2K2R w KQ - 0 1', {'e1g1'}, id='knight in the way'),
    pytest.param('3kr3/8/8/8/8/8/8/R3K2R w KQ - 0 1', set(), id='out of check'),
    pytest.param('4kr2/8/8/8/8/8/8/R3K2R w KQ - 0 1', {'e1c1'}, id='through check'),
    pytest.param('4k1r1/8/8/8/8/8/8/R3K2R w KQ - 0 1', {'e1c1'}, id='into check'),
    pytest.param('1r2k3/8/8/8/8/8/8/R3K2R w KQ - 0 1', {'e1g1', 'e1c1'}, id='only the rook crosses b1'),
    pytest.param('r3k2r/8/8/8/8/8/8/3RK3 b kq - 0 1', {'e8g8'}, id='Black, d8 attacked'),
])
def test_castling(fen, expected):
    assert uci_moves(fen) & {'e1g1', 'e1c1', 'e8g8', 'e8c8'} == expected


def test_en_passant_that_exposes_the_king_is_illegal():
    """Both pawns leave the fifth rank at once and open it for the rook."""
    assert 'e5d6' not in uci_moves('8/8/8/K2pP2r/8/8/8/7k w - d6 0 1')


def test_pinned_pawn_captures_en_passant_along_the_pin():
    """The pawn moves toward its king but stays on the bishop's diagonal."""
    assert 'e5d6' in uci_moves('8/2K5/8/3pP3/5b2/8/8/k7 w - d6 0 1')


def test_promotion_with_and_without_capture():
    moves = {move for move in uci_moves('1n5k/P7/8/8/8/8/8/K7 w - - 0 1') if move.startswith('a7')}
    assert moves == {target + piece for target in ('a7a8', 'a7b8') for piece in 'qrbn'}


@pytest.mark.parametrize(('fen', 'move', 'expected'), [
    pytest.param('r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1', 'e1g1',
                 'r3k2r/8/8/8/8/8/8/R4RK1 b kq - 1 1', id='short castling'),
    pytest.param('r3k2r/8/8/8/8/8/8/R3K2R b KQkq - 0 1', 'e8c8',
                 '2kr3r/8/8/8/8/8/8/R3K2R w KQ - 1 2', id='long castling'),
    pytest.param('r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1', 'a1a8',
                 'R3k2r/8/8/8/8/8/8/4K2R b Kk - 0 1', id='rook takes rook, both lose a right'),
    pytest.param('4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 1', 'e5d6',
                 '4k3/8/3P4/8/8/8/8/4K3 b - - 0 1', id='en passant'),
    pytest.param('1n5k/P7/8/8/8/8/8/K7 w - - 5 1', 'a7b8n',
                 '1N5k/8/8/8/8/8/8/K7 b - - 0 1', id='capture and underpromote'),
])
def test_special_moves_change_the_board(fen, move, expected):
    position = from_fen(fen)
    play_uci_move(position, move)
    assert to_fen(position) == expected


def test_checkmate_and_stalemate():
    mated = from_fen('rnb1kbnr/pppp1ppp/8/4p3/6Pq/5P2/PPPPP2P/RNBQKBNR w KQkq - 1 3')
    stuck = from_fen('7k/5Q2/6K1/8/8/8/8/8 b - - 0 1')
    assert is_checkmate(mated) and not is_stalemate(mated)
    assert is_stalemate(stuck) and not is_checkmate(stuck)


@pytest.mark.parametrize('text', ['e2e5', 'e7e5', 'e2e4q', 'hello', ''])
def test_illegal_uci_move_is_refused(text):
    with pytest.raises(ValueError, match='illegal move'):
        parse_uci_move(from_fen(), text)


def test_game_too_long_to_record_is_refused():
    """Compiled code would write past the end of the history without warning."""
    position = from_fen()
    position.state[MOVES_MADE] = MAX_MOVES_MADE // 2
    with pytest.raises(ValueError, match='too long'):
        play_uci_move(position, 'e2e4')
