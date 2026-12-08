"""Refereeing in engine.tools.selfplay."""
from typing import Any, cast

from engine.tools import selfplay


class _Shuffler:
    """A fake engine client that only ever shuffles a knight out and back."""

    def __init__(self, out: str, back: str) -> None:
        self.out, self.back = out, back

    def new_game(self) -> None:
        pass

    def search_from_moves(self, moves, depth, movetime):
        return self.out if len(moves) % 4 < 2 else self.back


def test_threefold_ends_the_game_as_a_draw():
    """A repetition is a draw at the repetition, not at the ply cap."""
    white = cast(Any, _Shuffler('g1f3', 'f3g1'))
    black = cast(Any, _Shuffler('g8f6', 'f6g8'))
    result, plies, _ = selfplay.play_game(white, black)
    assert result == 'draw/stalemate'
    assert plies == 8
