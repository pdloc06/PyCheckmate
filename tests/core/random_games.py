"""Random games, for checking facts that must hold in every position."""
import random
from collections.abc import Iterator

from core.movegen import legal_moves
from core.position import Position, from_fen, make_move


def random_positions(games: int, plies: int, seed: int) -> Iterator[Position]:
    """
    Yield each position of some random games.

    The same object is yielded every time, so callers must leave it unchanged.
    """
    rng = random.Random(seed)
    for _ in range(games):
        position = from_fen()
        for _ in range(plies):
            yield position
            moves = legal_moves(position)
            if not moves:
                break
            make_move(position, rng.choice(moves))
