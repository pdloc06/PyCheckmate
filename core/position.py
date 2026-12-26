"""
The position: where the pieces are, whose turn it is, and how a move changes it.

A move is one integer: `from | to << 6 | kind << 12`. The same make and unmake
functions serve the game, the search and the tests.
"""
import random
from typing import NamedTuple

import numpy as np

from core.attacks import (
    KING_ATTACKS,
    KNIGHT_ATTACKS,
    PAWN_ATTACKS,
    bishop_attacks,
    rook_attacks,
)
from core.bitboard import (
    NO_SQUARE,
    NO_SQUARES,
    first_square,
    parse_square,
    square_bit,
    square_name,
)
from core.jit import compiled

START_FEN = 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1'

WHITE, BLACK = 0, 1

# A piece is `color * 6 + piece type`
PAWN, KNIGHT, BISHOP, ROOK, QUEEN, KING = range(6)
EMPTY = 12
PIECE_LETTERS = 'PNBRQKpnbrqk'

# Move kinds. Promotions equal the piece type they create.
NORMAL = 0
PROMOTE_KNIGHT, PROMOTE_BISHOP, PROMOTE_ROOK, PROMOTE_QUEEN = KNIGHT, BISHOP, ROOK, QUEEN
EN_PASSANT = 5
CASTLE = 6
NO_MOVE = 0  # a1 to a1, which is never legal

# Castling rights are bits, so a set of rights is a number from 0 to 15
WHITE_SHORT, WHITE_LONG, BLACK_SHORT, BLACK_LONG = 1, 2, 4, 8
CASTLING_LETTERS = 'KQkq'
A1, E1, H1, A8, E8, H8 = 0, 4, 7, 56, 60, 63

# Slots of `Position.state`
SIDE_TO_MOVE, CASTLING, EN_PASSANT_SQUARE, HALFMOVE_CLOCK, MOVES_MADE, FIRST_PLY = range(6)

# Columns of `Position.history`: what a move destroys and unmake must restore
OLD_MOVE, OLD_CAPTURED, OLD_CASTLING, OLD_EN_PASSANT, OLD_HALFMOVE_CLOCK = range(5)
MAX_MOVES_MADE = 4096


class Position(NamedTuple):
    """
    A chess position as a group of arrays.

    Numba passes the arrays by reference, so functions change the position in
    place. Single values live in arrays too, because a tuple's own fields
    cannot be reassigned.

    Attributes
    ----------
    pieces : uint64[12]
        One bitboard per piece.
    occupancy : uint64[2]
        One bitboard per color.
    board : int64[64]
        The piece on each square, or `EMPTY`.
    state : int64[6]
        Side to move, castling rights, en passant square, halfmove clock, moves
        made, and the ply number the game started from.
    key : uint64[1]
        The Zobrist key, a fingerprint of the position.
    history : int64[MAX_MOVES_MADE, 5]
        One row of undo information per move made.
    key_history : uint64[MAX_MOVES_MADE]
        The key before each move, for spotting repetitions.
    """

    pieces: np.ndarray
    occupancy: np.ndarray
    board: np.ndarray
    state: np.ndarray
    key: np.ndarray
    history: np.ndarray
    key_history: np.ndarray


# --- Zobrist keys ---
# XOR of one random number per fact about the position. Moving a piece changes
# two facts, so the key is updated with two XORs instead of being recomputed.
_random = random.Random(20261226)


def _random_keys(*shape: int) -> np.ndarray:
    count = int(np.prod(shape))
    return np.array([_random.getrandbits(64) for _ in range(count)], dtype=np.uint64).reshape(shape)


PIECE_KEYS = _random_keys(12, 64)
CASTLING_KEYS = _random_keys(16)
EN_PASSANT_FILE_KEYS = _random_keys(8)
BLACK_TO_MOVE_KEY = _random_keys(1)[0]


def _kept_castling_rights() -> np.ndarray:
    """Build the rights that survive a move from or to each square."""
    kept = np.full(64, 15, dtype=np.int64)
    kept[E1] &= ~(WHITE_SHORT | WHITE_LONG)
    kept[H1] &= ~WHITE_SHORT
    kept[A1] &= ~WHITE_LONG
    kept[E8] &= ~(BLACK_SHORT | BLACK_LONG)
    kept[H8] &= ~BLACK_SHORT
    kept[A8] &= ~BLACK_LONG
    return kept


KEPT_CASTLING_RIGHTS = _kept_castling_rights()


# --- Moves as integers ---
@compiled
def encode_move(origin: int, target: int, kind: int) -> int:
    """Pack a move into one integer."""
    return origin | target << 6 | kind << 12


@compiled
def move_origin(move: int) -> int:
    """Return the square the move starts from."""
    return move & 63


@compiled
def move_target(move: int) -> int:
    """Return the square the move ends on."""
    return (move >> 6) & 63


@compiled
def move_kind(move: int) -> int:
    """Return `NORMAL`, a promotion piece type, `EN_PASSANT` or `CASTLE`."""
    return move >> 12


@compiled
def is_promotion(move: int) -> bool:
    """Tell whether the move promotes a pawn."""
    return KNIGHT <= move_kind(move) <= QUEEN


def move_to_uci(move: int) -> str:
    """Write a move the way UCI does, such as 'e2e4' or 'a7a8q'."""
    text = square_name(move_origin(move)) + square_name(move_target(move))
    if is_promotion(move):
        text += PIECE_LETTERS[move_kind(move)].lower()
    return text


# --- Attacks and checks ---
@compiled
def is_attacked(position: Position, square: int, attacker: int) -> bool:
    """
    Tell whether a color attacks a square.

    Looks outward from the square: if a knight standing there would hit an
    enemy knight, that knight hits the square too. A pawn needs the attack
    pattern of the opposite color.
    """
    pieces = position.pieces
    first_piece = attacker * 6
    if PAWN_ATTACKS[1 - attacker, square] & pieces[first_piece + PAWN]:
        return True
    if KNIGHT_ATTACKS[square] & pieces[first_piece + KNIGHT]:
        return True
    if KING_ATTACKS[square] & pieces[first_piece + KING]:
        return True
    occupied = position.occupancy[WHITE] | position.occupancy[BLACK]
    queens = pieces[first_piece + QUEEN]
    if bishop_attacks(square, occupied) & (pieces[first_piece + BISHOP] | queens):
        return True
    return rook_attacks(square, occupied) & (pieces[first_piece + ROOK] | queens) != NO_SQUARES


@compiled
def is_king_attacked(position: Position, color: int) -> bool:
    """Tell whether this color's king is attacked."""
    king_square = first_square(position.pieces[color * 6 + KING])
    return is_attacked(position, king_square, 1 - color)


@compiled
def in_check(position: Position) -> bool:
    """Tell whether the side to move is in check."""
    return is_king_attacked(position, position.state[SIDE_TO_MOVE])


# --- Changing the board ---
@compiled
def _put_piece(position: Position, piece: int, square: int) -> None:
    """Place a piece on an empty square."""
    bit = square_bit(square)
    position.pieces[piece] |= bit
    position.occupancy[piece // 6] |= bit
    position.board[square] = piece
    position.key[0] ^= PIECE_KEYS[piece, square]


@compiled
def _take_piece(position: Position, square: int) -> int:
    """Lift the piece off an occupied square and return it."""
    piece = position.board[square]
    bit = square_bit(square)
    position.pieces[piece] ^= bit
    position.occupancy[piece // 6] ^= bit
    position.board[square] = EMPTY
    position.key[0] ^= PIECE_KEYS[piece, square]
    return piece


@compiled
def _castling_rook_squares(king_target: int) -> tuple[int, int]:
    """Return where the rook starts and ends when the king castles."""
    if king_target % 8 == 6:
        return king_target + 1, king_target - 1
    return king_target - 2, king_target + 1


@compiled
def _set_castling(position: Position, rights: int) -> None:
    """Replace the castling rights and update the key."""
    position.key[0] ^= CASTLING_KEYS[position.state[CASTLING]] ^ CASTLING_KEYS[rights]
    position.state[CASTLING] = rights


@compiled
def _set_en_passant(position: Position, square: int) -> None:
    """Replace the en passant square and update the key."""
    old_square = position.state[EN_PASSANT_SQUARE]
    if old_square != NO_SQUARE:
        position.key[0] ^= EN_PASSANT_FILE_KEYS[old_square % 8]
    if square != NO_SQUARE:
        position.key[0] ^= EN_PASSANT_FILE_KEYS[square % 8]
    position.state[EN_PASSANT_SQUARE] = square


@compiled
def _capturable_en_passant(position: Position, square: int, mover: int) -> int:
    """
    Return the en passant square if an enemy pawn stands ready to use it.

    Recording it only then gives equal positions equal keys, which repetition
    counting depends on.
    """
    if PAWN_ATTACKS[mover, square] & position.pieces[(1 - mover) * 6 + PAWN]:
        return square
    return NO_SQUARE


@compiled
def _remember(position: Position, move: int, captured: int) -> None:
    """Save what `unmake_move` cannot work out by itself."""
    state = position.state
    moves_made = state[MOVES_MADE]
    row = position.history[moves_made]
    row[OLD_MOVE] = move
    row[OLD_CAPTURED] = captured
    row[OLD_CASTLING] = state[CASTLING]
    row[OLD_EN_PASSANT] = state[EN_PASSANT_SQUARE]
    row[OLD_HALFMOVE_CLOCK] = state[HALFMOVE_CLOCK]
    position.key_history[moves_made] = position.key[0]
    state[MOVES_MADE] = moves_made + 1


@compiled
def _pass_turn(position: Position) -> None:
    """Hand the move to the other side."""
    position.state[SIDE_TO_MOVE] = 1 - position.state[SIDE_TO_MOVE]
    position.key[0] ^= BLACK_TO_MOVE_KEY


@compiled
def make_move(position: Position, move: int) -> None:
    """
    Play a move on the board.

    The move may leave the mover's own king attacked. Callers check that
    afterwards with `is_king_attacked` and take the move back if so.
    """
    state = position.state
    mover = state[SIDE_TO_MOVE]
    origin, target, kind = move_origin(move), move_target(move), move_kind(move)

    captured_square = target
    if kind == EN_PASSANT:
        captured_square = target - 8 if mover == WHITE else target + 8
    captured = position.board[captured_square]
    _remember(position, move, captured)

    if captured != EMPTY:
        _take_piece(position, captured_square)
    piece = _take_piece(position, origin)
    is_pawn_move = piece % 6 == PAWN
    _put_piece(position, mover * 6 + kind if is_promotion(move) else piece, target)
    if kind == CASTLE:
        rook_origin, rook_target = _castling_rook_squares(target)
        _put_piece(position, _take_piece(position, rook_origin), rook_target)

    _set_castling(position, state[CASTLING] & KEPT_CASTLING_RIGHTS[origin] & KEPT_CASTLING_RIGHTS[target])
    if is_pawn_move and abs(target - origin) == 16:
        _set_en_passant(position, _capturable_en_passant(position, (origin + target) // 2, mover))
    else:
        _set_en_passant(position, NO_SQUARE)
    state[HALFMOVE_CLOCK] = 0 if is_pawn_move or captured != EMPTY else state[HALFMOVE_CLOCK] + 1
    _pass_turn(position)


@compiled
def unmake_move(position: Position) -> None:
    """Take back the last move."""
    state = position.state
    state[MOVES_MADE] -= 1
    row = position.history[state[MOVES_MADE]]
    move, captured = row[OLD_MOVE], row[OLD_CAPTURED]
    origin, target, kind = move_origin(move), move_target(move), move_kind(move)
    mover = 1 - state[SIDE_TO_MOVE]

    if kind == CASTLE:
        rook_origin, rook_target = _castling_rook_squares(target)
        _put_piece(position, _take_piece(position, rook_target), rook_origin)
    piece = _take_piece(position, target)
    _put_piece(position, mover * 6 + PAWN if is_promotion(move) else piece, origin)
    if captured != EMPTY:
        captured_square = target
        if kind == EN_PASSANT:
            captured_square = target - 8 if mover == WHITE else target + 8
        _put_piece(position, captured, captured_square)

    state[SIDE_TO_MOVE] = mover
    state[CASTLING] = row[OLD_CASTLING]
    state[EN_PASSANT_SQUARE] = row[OLD_EN_PASSANT]
    state[HALFMOVE_CLOCK] = row[OLD_HALFMOVE_CLOCK]
    # Saved whole, so none of the key updates above need to be exact inverses
    position.key[0] = position.key_history[state[MOVES_MADE]]


# --- Draws that need no search ---
@compiled
def count_repetitions(position: Position) -> int:
    """Count how often this position occurred earlier in the game."""
    state = position.state
    oldest = max(0, state[MOVES_MADE] - state[HALFMOVE_CLOCK])
    count = 0
    # Only every second position has the same side to move, and a position
    # cannot come back in fewer than four plies
    for index in range(state[MOVES_MADE] - 4, oldest - 1, -2):
        if position.key_history[index] == position.key[0]:
            count += 1
    return count


@compiled
def has_insufficient_material(position: Position) -> bool:
    """
    Tell whether neither side has the pieces to give checkmate.

    True for bare kings, a single minor piece, and bishops that all stand on
    one square color.
    """
    pieces = position.pieces
    heavy_or_pawn = (
        pieces[PAWN] | pieces[ROOK] | pieces[QUEEN]
        | pieces[6 + PAWN] | pieces[6 + ROOK] | pieces[6 + QUEEN]
    )
    if heavy_or_pawn:
        return False
    knights = pieces[KNIGHT] | pieces[6 + KNIGHT]
    bishops = pieces[BISHOP] | pieces[6 + BISHOP]
    if knights:
        only_one_minor = (knights | bishops) & ((knights | bishops) - np.uint64(1)) == NO_SQUARES
        return only_one_minor
    dark_squares = np.uint64(0xAA55AA55AA55AA55)
    return bishops & dark_squares == NO_SQUARES or bishops & ~dark_squares == NO_SQUARES


# --- Creating positions and FEN ---
def empty_position() -> Position:
    """Allocate a position with no pieces on it."""
    position = Position(
        pieces=np.zeros(12, dtype=np.uint64),
        occupancy=np.zeros(2, dtype=np.uint64),
        board=np.full(64, EMPTY, dtype=np.int64),
        state=np.zeros(6, dtype=np.int64),
        key=np.zeros(1, dtype=np.uint64),
        history=np.zeros((MAX_MOVES_MADE, 5), dtype=np.int64),
        key_history=np.zeros(MAX_MOVES_MADE, dtype=np.uint64),
    )
    position.state[EN_PASSANT_SQUARE] = NO_SQUARE
    return position


def copy_position(position: Position) -> Position:
    """Copy a position, so the original stays untouched."""
    return Position(*(array.copy() for array in position))


def _read_placement(position: Position, placement: str) -> None:
    """Put the pieces of a FEN's first field on the board."""
    rows = placement.split('/')
    if len(rows) != 8:
        raise ValueError(f'expected 8 ranks: {placement!r}')
    for row_number, row in enumerate(rows):
        rank, file = 7 - row_number, 0
        for letter in row:
            if letter in PIECE_LETTERS and file < 8:
                _put_piece(position, PIECE_LETTERS.index(letter), rank * 8 + file)
                file += 1
            elif letter in '12345678':
                file += int(letter)
            else:
                raise ValueError(f'bad rank {row!r}')
        if file != 8:
            raise ValueError(f'rank {row!r} does not have 8 files')
    for king in (KING, 6 + KING):
        if int(position.pieces[king]).bit_count() != 1:
            raise ValueError('each side needs exactly one king')
    pawns = int(position.pieces[PAWN] | position.pieces[6 + PAWN])
    if pawns & 0xFF000000000000FF:
        raise ValueError('pawns cannot stand on the first or last rank')


def _usable_castling_rights(position: Position, letters: str) -> int:
    """Keep the claimed rights whose king and rook are still at home."""
    homes = {
        'K': (E1, KING, H1, ROOK), 'Q': (E1, KING, A1, ROOK),
        'k': (E8, 6 + KING, H8, 6 + ROOK), 'q': (E8, 6 + KING, A8, 6 + ROOK),
    }
    rights = 0
    for index, letter in enumerate(CASTLING_LETTERS):
        king_square, king, rook_square, rook = homes[letter]
        if letter in letters and position.board[king_square] == king and position.board[rook_square] == rook:
            rights |= 1 << index
    return rights


def _usable_en_passant(position: Position, name: str) -> int:
    """Keep the claimed en passant square if a pawn really can capture there."""
    if name == '-':
        return NO_SQUARE
    square = parse_square(name)
    mover = 1 - position.state[SIDE_TO_MOVE]
    pawn_square = square + 8 if mover == WHITE else square - 8
    if square // 8 != (2 if mover == WHITE else 5) or position.board[square] != EMPTY:
        return NO_SQUARE
    if position.board[pawn_square] != mover * 6 + PAWN:
        return NO_SQUARE
    return _capturable_en_passant(position, square, mover)


def from_fen(fen: str = START_FEN) -> Position:
    """
    Read a position from FEN; the two move counters may be missing.

    Castling and en passant claims that the board contradicts are dropped.

    Raises
    ------
    ValueError
        If the text is not a playable position.
    """
    fields = fen.split()
    if len(fields) < 2 or fields[1] not in ('w', 'b'):
        raise ValueError(f'bad FEN: {fen!r}')
    fields += ['-', '-', '0', '1'][len(fields) - 2:]
    position = empty_position()
    _read_placement(position, fields[0])
    state = position.state
    if fields[1] == 'b':
        _pass_turn(position)
    if is_king_attacked(position, 1 - state[SIDE_TO_MOVE]):
        raise ValueError('the side that just moved is in check')
    position.key[0] ^= CASTLING_KEYS[0]
    _set_castling(position, _usable_castling_rights(position, fields[2]))
    _set_en_passant(position, _usable_en_passant(position, fields[3]))
    halfmove_clock, move_number = int(fields[4]), int(fields[5])
    if halfmove_clock < 0:
        raise ValueError('the halfmove clock cannot be negative')
    state[HALFMOVE_CLOCK] = halfmove_clock
    state[FIRST_PLY] = 2 * (max(move_number, 1) - 1) + state[SIDE_TO_MOVE]
    return position


def to_fen(position: Position) -> str:
    """Write the position as FEN."""
    rows = []
    for rank in range(7, -1, -1):
        row = ''.join(
            '1' if piece == EMPTY else PIECE_LETTERS[piece]
            for piece in position.board[rank * 8:rank * 8 + 8]
        )
        for run in range(8, 1, -1):
            row = row.replace('1' * run, str(run))
        rows.append(row)
    state = position.state
    rights = ''.join(letter for index, letter in enumerate(CASTLING_LETTERS) if state[CASTLING] >> index & 1)
    en_passant = '-' if state[EN_PASSANT_SQUARE] == NO_SQUARE else square_name(state[EN_PASSANT_SQUARE])
    move_number = (state[FIRST_PLY] + state[MOVES_MADE]) // 2 + 1
    return ' '.join([
        '/'.join(rows), 'wb'[state[SIDE_TO_MOVE]], rights or '-', en_passant,
        str(state[HALFMOVE_CLOCK]), str(move_number),
    ])
