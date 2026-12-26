"""
Static evaluation: how good a position looks without searching it.

Material plus a bonus for each piece's square. The king has two tables, blended
by how much material is left: it hides in the middlegame and walks to the
center in the endgame.
"""
import numpy as np

from core.bitboard import NO_SQUARES, count_squares, first_square, without_first
from core.jit import compiled
from core.position import (
    BISHOP,
    BLACK,
    KING,
    KNIGHT,
    PAWN,
    QUEEN,
    ROOK,
    SIDE_TO_MOVE,
    WHITE,
    Position,
)

# --- Values, in hundredths of a pawn, copied from v1.0.0 ---
# Indexed by piece type; the king is never traded
PIECE_VALUES = np.array([100, 320, 330, 500, 900, 0], dtype=np.int64)

# Square bonuses as White sees the board, with rank 8 in the first row.
# From Michniewski's "Simplified Evaluation Function".
PAWN_SQUARES = (
    (0, 0, 0, 0, 0, 0, 0, 0),
    (50, 50, 50, 50, 50, 50, 50, 50),
    (10, 10, 20, 30, 30, 20, 10, 10),
    (5, 5, 10, 25, 25, 10, 5, 5),
    (0, 0, 0, 20, 20, 0, 0, 0),
    (5, -5, -10, 0, 0, -10, -5, 5),
    (5, 10, 10, -20, -20, 10, 10, 5),
    (0, 0, 0, 0, 0, 0, 0, 0),
)
KNIGHT_SQUARES = (
    (-50, -40, -30, -30, -30, -30, -40, -50),
    (-40, -20, 0, 0, 0, 0, -20, -40),
    (-30, 0, 10, 15, 15, 10, 0, -30),
    (-30, 5, 15, 20, 20, 15, 5, -30),
    (-30, 0, 15, 20, 20, 15, 0, -30),
    (-30, 5, 10, 15, 15, 10, 5, -30),
    (-40, -20, 0, 5, 5, 0, -20, -40),
    (-50, -40, -30, -30, -30, -30, -40, -50),
)
BISHOP_SQUARES = (
    (-20, -10, -10, -10, -10, -10, -10, -20),
    (-10, 0, 0, 0, 0, 0, 0, -10),
    (-10, 0, 5, 10, 10, 5, 0, -10),
    (-10, 5, 5, 10, 10, 5, 5, -10),
    (-10, 0, 10, 10, 10, 10, 0, -10),
    (-10, 10, 10, 10, 10, 10, 10, -10),
    (-10, 5, 0, 0, 0, 0, 5, -10),
    (-20, -10, -10, -10, -10, -10, -10, -20),
)
ROOK_SQUARES = (
    (0, 0, 0, 0, 0, 0, 0, 0),
    (5, 10, 10, 10, 10, 10, 10, 5),
    (-5, 0, 0, 0, 0, 0, 0, -5),
    (-5, 0, 0, 0, 0, 0, 0, -5),
    (-5, 0, 0, 0, 0, 0, 0, -5),
    (-5, 0, 0, 0, 0, 0, 0, -5),
    (-5, 0, 0, 0, 0, 0, 0, -5),
    (0, 0, 0, 5, 5, 0, 0, 0),
)
QUEEN_SQUARES = (
    (-20, -10, -10, -5, -5, -10, -10, -20),
    (-10, 0, 0, 0, 0, 0, 0, -10),
    (-10, 0, 5, 5, 5, 5, 0, -10),
    (-5, 0, 5, 5, 5, 5, 0, -5),
    (0, 0, 5, 5, 5, 5, 0, -5),
    (-10, 5, 5, 5, 5, 5, 0, -10),
    (-10, 0, 5, 0, 0, 0, 0, -10),
    (-20, -10, -10, -5, -5, -10, -10, -20),
)
KING_MIDDLEGAME_SQUARES = (
    (-30, -40, -40, -50, -50, -40, -40, -30),
    (-30, -40, -40, -50, -50, -40, -40, -30),
    (-30, -40, -40, -50, -50, -40, -40, -30),
    (-30, -40, -40, -50, -50, -40, -40, -30),
    (-20, -30, -30, -40, -40, -30, -30, -20),
    (-10, -20, -20, -20, -20, -20, -20, -10),
    (20, 20, 0, 0, 0, 0, 20, 20),
    (20, 30, 10, 0, 0, 10, 30, 20),
)
KING_ENDGAME_SQUARES = (
    (-50, -40, -30, -20, -20, -30, -40, -50),
    (-30, -20, -10, 0, 0, -10, -20, -30),
    (-30, -10, 20, 30, 30, 20, -10, -30),
    (-30, -10, 30, 40, 40, 30, -10, -30),
    (-30, -10, 30, 40, 40, 30, -10, -30),
    (-30, -10, 20, 30, 30, 20, -10, -30),
    (-30, -30, 0, 0, 0, 0, -30, -30),
    (-50, -30, -30, -30, -30, -30, -30, -50),
)

# Non-pawn material of both sides at the start of a game
FULL_MATERIAL = 2 * (2 * 320 + 2 * 330 + 2 * 500 + 900)


def _flat_table(rows: tuple[tuple[int, ...], ...], value: int = 0) -> np.ndarray:
    """Turn a drawn table into one indexed by square (a1 = 0), adding a base value."""
    return np.array(rows[::-1], dtype=np.int64).reshape(64) + value


# Indexed [piece type, square] from White's side, piece value included
PIECE_SCORES = np.stack([
    _flat_table(rows, int(value))
    for rows, value in zip(
        (PAWN_SQUARES, KNIGHT_SQUARES, BISHOP_SQUARES, ROOK_SQUARES, QUEEN_SQUARES),
        PIECE_VALUES[:KING], strict=True,
    )
])
KING_MIDDLEGAME_SCORES = _flat_table(KING_MIDDLEGAME_SQUARES)
KING_ENDGAME_SCORES = _flat_table(KING_ENDGAME_SQUARES)


@compiled
def _middlegame_share(position: Position) -> int:
    """Return how much non-pawn material is left, from 0 to `FULL_MATERIAL`."""
    material = 0
    for piece_type in range(KNIGHT, KING):
        both = position.pieces[piece_type] | position.pieces[6 + piece_type]
        material += PIECE_VALUES[piece_type] * count_squares(both)
    return min(material, FULL_MATERIAL)


@compiled
def _side_score(position: Position, color: int, middlegame: int) -> int:
    """Add up one side's pieces."""
    # Flipping the rank lets Black use White's tables
    flip = 0 if color == WHITE else 56
    score = 0
    for piece_type in range(PAWN, KING):
        pieces = position.pieces[color * 6 + piece_type]
        while pieces:
            score += PIECE_SCORES[piece_type, first_square(pieces) ^ flip]
            pieces = without_first(pieces)
    king_square = first_square(position.pieces[color * 6 + KING]) ^ flip
    king = (
        KING_MIDDLEGAME_SCORES[king_square] * middlegame
        + KING_ENDGAME_SCORES[king_square] * (FULL_MATERIAL - middlegame)
    )
    return score + king // FULL_MATERIAL


@compiled
def is_hopeless_draw(position: Position) -> bool:
    """
    Tell whether nobody can force mate, although one may be possible.

    True for at most one minor piece each, and for two knights against a bare
    king. The rules end fewer games: see `has_insufficient_material`.
    """
    pieces = position.pieces
    for piece_type in (PAWN, ROOK, QUEEN):
        if pieces[piece_type] | pieces[6 + piece_type] != NO_SQUARES:
            return False
    white_knights, black_knights = count_squares(pieces[KNIGHT]), count_squares(pieces[6 + KNIGHT])
    white_minors = white_knights + count_squares(pieces[BISHOP])
    black_minors = black_knights + count_squares(pieces[6 + BISHOP])
    if white_minors <= 1 and black_minors <= 1:
        return True
    return (
        (white_minors == 2 and white_knights == 2 and black_minors == 0)
        or (black_minors == 2 and black_knights == 2 and white_minors == 0)
    )


@compiled
def evaluate(position: Position) -> int:
    """Score the position for the side to move, in hundredths of a pawn."""
    if is_hopeless_draw(position):
        return 0
    middlegame = _middlegame_share(position)
    score = _side_score(position, WHITE, middlegame) - _side_score(position, BLACK, middlegame)
    return score if position.state[SIDE_TO_MOVE] == WHITE else -score
