"""
Move generation.

The compiled generator is *pseudo-legal*: every move obeys how the piece moves,
but it may leave the king attacked. Testing that after the move is made is
simpler than tracking pins, and the search never makes most moves anyway.
"""
import numpy as np

from core.attacks import KING_ATTACKS, KNIGHT_ATTACKS, PAWN_ATTACKS, bishop_attacks, rook_attacks
from core.bitboard import (
    NO_SQUARE,
    NO_SQUARES,
    contains,
    first_square,
    square_bit,
    without_first,
)
from core.jit import compiled
from core.position import (
    BISHOP,
    BLACK,
    CASTLE,
    CASTLING,
    EN_PASSANT,
    EN_PASSANT_SQUARE,
    KING,
    KNIGHT,
    MAX_MOVES_MADE,
    MOVES_MADE,
    NORMAL,
    PAWN,
    QUEEN,
    ROOK,
    SIDE_TO_MOVE,
    WHITE,
    Position,
    encode_move,
    in_check,
    is_attacked,
    is_king_attacked,
    make_move,
    move_to_uci,
    unmake_move,
)

# No legal position has more than 218 moves
MAX_MOVES = 256


@compiled
def _add_moves(moves: np.ndarray, count: int, origin: int, targets: np.uint64) -> int:
    """Append a normal move to every target square and return the new count."""
    while targets:
        moves[count] = encode_move(origin, first_square(targets), NORMAL)
        count += 1
        targets = without_first(targets)
    return count


@compiled
def _add_pawn_move(moves: np.ndarray, count: int, origin: int, target: int) -> int:
    """Append a pawn move, or its four promotions on the last rank."""
    if 8 <= target < 56:
        moves[count] = encode_move(origin, target, NORMAL)
        return count + 1
    for piece_type in range(QUEEN, PAWN, -1):
        moves[count] = encode_move(origin, target, piece_type)
        count += 1
    return count


@compiled
def _generate_pawn_moves(position: Position, moves: np.ndarray, count: int, noisy_only: bool) -> int:
    """Append pushes, captures, promotions and en passant."""
    color = position.state[SIDE_TO_MOVE]
    occupied = position.occupancy[WHITE] | position.occupancy[BLACK]
    enemies = position.occupancy[1 - color]
    en_passant_square = position.state[EN_PASSANT_SQUARE]
    forward = 8 if color == WHITE else -8
    start_rank = 1 if color == WHITE else 6
    rank_before_last = 6 if color == WHITE else 1

    pawns = position.pieces[color * 6 + PAWN]
    while pawns:
        origin = first_square(pawns)
        pawns = without_first(pawns)

        if not contains(occupied, origin + forward):
            if not noisy_only or origin // 8 == rank_before_last:
                count = _add_pawn_move(moves, count, origin, origin + forward)
            if not noisy_only and origin // 8 == start_rank and not contains(occupied, origin + 2 * forward):
                moves[count] = encode_move(origin, origin + 2 * forward, NORMAL)
                count += 1

        captures = PAWN_ATTACKS[color, origin] & enemies
        while captures:
            count = _add_pawn_move(moves, count, origin, first_square(captures))
            captures = without_first(captures)
        if en_passant_square != NO_SQUARE and contains(PAWN_ATTACKS[color, origin], en_passant_square):
            moves[count] = encode_move(origin, en_passant_square, EN_PASSANT)
            count += 1
    return count


@compiled
def piece_attacks(piece_type: int, square: int, occupied: np.uint64) -> np.uint64:
    """Return the squares attacked by any piece except a pawn."""
    if piece_type == KNIGHT:
        return KNIGHT_ATTACKS[square]
    if piece_type == BISHOP:
        return bishop_attacks(square, occupied)
    if piece_type == ROOK:
        return rook_attacks(square, occupied)
    if piece_type == QUEEN:
        return bishop_attacks(square, occupied) | rook_attacks(square, occupied)
    return KING_ATTACKS[square]


@compiled
def _generate_piece_moves(position: Position, moves: np.ndarray, count: int, noisy_only: bool) -> int:
    """Append the moves of knights, bishops, rooks, queens and the king."""
    color = position.state[SIDE_TO_MOVE]
    occupied = position.occupancy[WHITE] | position.occupancy[BLACK]
    allowed = position.occupancy[1 - color] if noisy_only else ~position.occupancy[color]
    for piece_type in range(KNIGHT, KING + 1):
        pieces = position.pieces[color * 6 + piece_type]
        while pieces:
            origin = first_square(pieces)
            pieces = without_first(pieces)
            count = _add_moves(moves, count, origin, piece_attacks(piece_type, origin, occupied) & allowed)
    return count


@compiled
def _generate_castling(position: Position, moves: np.ndarray, count: int) -> int:
    """
    Append castling moves.

    The king may not start on, cross or land on an attacked square. Landing is
    checked like any other king move, after the move is made.
    """
    color = position.state[SIDE_TO_MOVE]
    rights = position.state[CASTLING] >> (2 * color)
    if rights & 3 == 0:
        return count
    king = 4 + 56 * color
    enemy = 1 - color
    if is_attacked(position, king, enemy):
        return count
    occupied = position.occupancy[WHITE] | position.occupancy[BLACK]
    short_path = square_bit(king + 1) | square_bit(king + 2)
    long_path = square_bit(king - 1) | square_bit(king - 2) | square_bit(king - 3)
    if rights & 1 and occupied & short_path == NO_SQUARES and not is_attacked(position, king + 1, enemy):
        moves[count] = encode_move(king, king + 2, CASTLE)
        count += 1
    if rights & 2 and occupied & long_path == NO_SQUARES and not is_attacked(position, king - 1, enemy):
        moves[count] = encode_move(king, king - 2, CASTLE)
        count += 1
    return count


@compiled
def generate_moves(position: Position, moves: np.ndarray, noisy_only: bool) -> int:
    """
    Fill a buffer with pseudo-legal moves.

    Parameters
    ----------
    position : Position
    moves : int64[MAX_MOVES]
        Overwritten from the start.
    noisy_only : bool
        Generate only captures and promotions.

    Returns
    -------
    int
        How many moves were written.
    """
    count = _generate_pawn_moves(position, moves, 0, noisy_only)
    count = _generate_piece_moves(position, moves, count, noisy_only)
    if not noisy_only:
        count = _generate_castling(position, moves, count)
    return count


@compiled
def keep_legal_moves(position: Position, moves: np.ndarray, count: int) -> int:
    """Drop the moves that leave the king attacked and return the new count."""
    mover = position.state[SIDE_TO_MOVE]
    kept = 0
    for index in range(count):
        move = moves[index]
        make_move(position, move)
        if not is_king_attacked(position, mover):
            moves[kept] = move
            kept += 1
        unmake_move(position)
    return kept


@compiled
def perft(position: Position, buffers: np.ndarray, depth: int) -> int:
    """
    Count the positions reachable in exactly `depth` plies.

    The counts are known for many positions, so one wrong rule shows up as a
    wrong total.

    Parameters
    ----------
    position : Position
    buffers : int64[depth + 1, MAX_MOVES]
        One move list per remaining depth.
    depth : int
    """
    if depth == 0:
        return 1
    mover = position.state[SIDE_TO_MOVE]
    moves = buffers[depth]
    total = 0
    for index in range(generate_moves(position, moves, False)):
        make_move(position, moves[index])
        if not is_king_attacked(position, mover):
            total += perft(position, buffers, depth - 1)
        unmake_move(position)
    return total


# --- For Python callers ---
def legal_moves(position: Position) -> list[int]:
    """Return every legal move."""
    buffer = np.zeros(MAX_MOVES, dtype=np.int64)
    count = keep_legal_moves(position, buffer, generate_moves(position, buffer, False))
    return [int(move) for move in buffer[:count]]


def count_positions(position: Position, depth: int) -> int:
    """Run `perft`, allocating its buffers."""
    return int(perft(position, np.zeros((depth + 1, MAX_MOVES), dtype=np.int64), depth))


def parse_uci_move(position: Position, text: str) -> int:
    """
    Find the legal move written as text, such as 'e2e4'.

    Raises
    ------
    ValueError
        If no legal move matches.
    """
    for move in legal_moves(position):
        if move_to_uci(move) == text:
            return move
    raise ValueError(f'illegal move: {text!r}')


def play_uci_move(position: Position, text: str) -> int:
    """
    Play the legal move written as text and return it.

    Raises
    ------
    ValueError
        If the move is illegal or the game is too long to record.
    """
    # Half the rows stay free for the search, which plays moves on top
    if position.state[MOVES_MADE] >= MAX_MOVES_MADE // 2:
        raise ValueError('the game is too long')
    move = parse_uci_move(position, text)
    make_move(position, move)
    return move


def is_checkmate(position: Position) -> bool:
    """Tell whether the side to move has been mated."""
    return in_check(position) and not legal_moves(position)


def is_stalemate(position: Position) -> bool:
    """Tell whether the side to move has no legal move but is not in check."""
    return not in_check(position) and not legal_moves(position)
