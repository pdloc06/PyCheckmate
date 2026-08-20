"""Shared pytest fixtures; pytest discovers this file automatically."""
import pytest
from engine.board import CODE_TO_INT, GameState


@pytest.fixture
def gs():
    """A fresh GameState at the standard start position."""
    return GameState()


@pytest.fixture
def custom_gs():
    """
    Factory for a GameState with a hand-built board, with every derived cache
    rebuilt for you:

        gs = custom_gs(board_array, white_turn=True)
    """

    def _setup(board_array: list[list], white_turn: bool = True) -> GameState:
        game_state = GameState()
        # Tests write boards with the readable 'wP'/'--' codes; this is the
        # one choke point where they become the engine's integers.
        game_state.board = [
            [CODE_TO_INT[cell] if isinstance(cell, str) else cell for cell in row]
            for row in board_array
        ]
        game_state.white_to_move = white_turn
        game_state.halfmove_clock = 0

        # Piece sets, king locations, Zobrist key, repetition logs
        game_state.refresh_derived_state()

        return game_state

    return _setup


@pytest.fixture
def empty_kings_gs(custom_gs):
    """An empty board holding only the two kings, for edge-case setups."""
    empty_board = [['--' for _ in range(8)] for _ in range(8)]
    empty_board[7][4] = 'wK'
    empty_board[0][4] = 'bK'
    return custom_gs(empty_board)
