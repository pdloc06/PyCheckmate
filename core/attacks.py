"""
Which squares each piece attacks.

Knight, king and pawn attacks depend only on the square, so they are looked up.
Sliding pieces stop at the first blocker, which is found by intersecting a
precomputed ray with the occupied squares.
"""
import numpy as np

from core.bitboard import ONE, first_square, last_square
from core.jit import compiled

KNIGHT_STEPS = [(1, 2), (2, 1), (-1, 2), (-2, 1), (1, -2), (2, -1), (-1, -2), (-2, -1)]
KING_STEPS = [(1, -1), (1, 0), (1, 1), (0, -1), (0, 1), (-1, -1), (-1, 0), (-1, 1)]
WHITE_PAWN_STEPS = [(1, -1), (1, 1)]
BLACK_PAWN_STEPS = [(-1, -1), (-1, 1)]

# The first four directions climb to higher squares, the last four descend.
# Each direction's opposite is four places later.
NORTH, EAST, NORTH_EAST, NORTH_WEST, SOUTH, WEST, SOUTH_WEST, SOUTH_EAST = range(8)
RAY_STEPS = [(1, 0), (0, 1), (1, 1), (1, -1), (-1, 0), (0, -1), (-1, -1), (-1, 1)]

HIGHEST_SQUARE = ONE << np.uint64(63)
LOWEST_SQUARE = ONE


def _step_table(steps: list[tuple[int, int]]) -> np.ndarray:
    """Build the attacks of a piece that takes one (rank, file) step."""
    table = np.zeros(64, dtype=np.uint64)
    for square in range(64):
        targets = 0
        for rank_step, file_step in steps:
            rank, file = square // 8 + rank_step, square % 8 + file_step
            if 0 <= rank < 8 and 0 <= file < 8:
                targets |= 1 << (rank * 8 + file)
        table[square] = targets
    return table


def _ray_table() -> np.ndarray:
    """Build `RAYS[direction, square]`: all squares that way on an empty board."""
    table = np.zeros((8, 64), dtype=np.uint64)
    for direction, (rank_step, file_step) in enumerate(RAY_STEPS):
        for square in range(64):
            targets = 0
            rank, file = square // 8 + rank_step, square % 8 + file_step
            while 0 <= rank < 8 and 0 <= file < 8:
                targets |= 1 << (rank * 8 + file)
                rank += rank_step
                file += file_step
            table[direction, square] = targets
    return table


KNIGHT_ATTACKS = _step_table(KNIGHT_STEPS)
KING_ATTACKS = _step_table(KING_STEPS)
# Indexed [color, square]
PAWN_ATTACKS = np.stack([_step_table(WHITE_PAWN_STEPS), _step_table(BLACK_PAWN_STEPS)])
RAYS = _ray_table()


@compiled
def _climbing_ray(direction: int, square: int, occupied: np.uint64) -> np.uint64:
    """
    Follow a ray towards higher squares, up to and including the first blocker.

    Everything behind the blocker is that blocker's own ray, so XOR removes it.
    Adding h8 as a fallback blocker avoids a branch: h8 has no squares behind it.
    """
    ray = RAYS[direction, square]
    blocker = first_square((ray & occupied) | HIGHEST_SQUARE)
    return ray ^ RAYS[direction, blocker]


@compiled
def _descending_ray(direction: int, square: int, occupied: np.uint64) -> np.uint64:
    """Follow a ray towards lower squares; the mirror image of `_climbing_ray`."""
    ray = RAYS[direction, square]
    blocker = last_square((ray & occupied) | LOWEST_SQUARE)
    return ray ^ RAYS[direction, blocker]


@compiled
def rook_attacks(square: int, occupied: np.uint64) -> np.uint64:
    """Return the squares a rook attacks, including the first piece each way."""
    return (
        _climbing_ray(NORTH, square, occupied)
        | _climbing_ray(EAST, square, occupied)
        | _descending_ray(SOUTH, square, occupied)
        | _descending_ray(WEST, square, occupied)
    )


@compiled
def bishop_attacks(square: int, occupied: np.uint64) -> np.uint64:
    """Return the squares a bishop attacks, including the first piece each way."""
    return (
        _climbing_ray(NORTH_EAST, square, occupied)
        | _climbing_ray(NORTH_WEST, square, occupied)
        | _descending_ray(SOUTH_WEST, square, occupied)
        | _descending_ray(SOUTH_EAST, square, occupied)
    )
