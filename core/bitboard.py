"""
Bitboards: sets of squares stored in one 64-bit integer.

Bit 0 is a1, bit 7 is h1 and bit 63 is h8, so `square = rank * 8 + file`.
Bitboards are always `uint64` and squares always `int64`: mixing the two in one
expression makes Numba fall back to floating point.
"""
from collections.abc import Callable
from typing import Any, cast

import numba
import numpy as np
from numba.cpython.unsafe import numbers

from core.jit import compiled

NO_SQUARES = np.uint64(0)
ONE = np.uint64(1)

NO_SQUARE = -1

# The casts only inform mypy. Numba's own types describe the two instructions as
# they look while compiling, and an int64 counts as a plain int in `core/`.
leading_zeros = cast(Callable[[np.uint64], int], numbers.leading_zeros)
trailing_zeros = cast(Callable[[np.uint64], int], numbers.trailing_zeros)
to_int64 = cast(Callable[[int], int], np.int64)


@compiled
def square_bit(square: int) -> np.uint64:
    """Return the bitboard holding only this square."""
    return ONE << np.uint64(square)


@compiled
def contains(bitboard: np.uint64, square: int) -> bool:
    """Tell whether the square is in the set."""
    return (bitboard >> np.uint64(square)) & ONE != NO_SQUARES


@compiled
def without_first(bitboard: np.uint64) -> np.uint64:
    """Remove the lowest square from a non-empty set."""
    return bitboard & (bitboard - ONE)


# Numba creates its settings at import time, where mypy cannot see them
if cast(Any, numba.config).DISABLE_JIT:
    # The processor instructions below exist only in compiled code
    def first_square(bitboard: np.uint64) -> int:
        """Return the lowest square of a non-empty set."""
        value = int(bitboard)
        return (value & -value).bit_length() - 1

    def last_square(bitboard: np.uint64) -> int:
        """Return the highest square of a non-empty set."""
        return int(bitboard).bit_length() - 1

    def count_squares(bitboard: np.uint64) -> int:
        """Return how many squares are in the set."""
        return int(bitboard).bit_count()
else:
    @compiled
    def first_square(bitboard: np.uint64) -> int:
        """Return the lowest square of a non-empty set."""
        return to_int64(trailing_zeros(bitboard))

    @compiled
    def last_square(bitboard: np.uint64) -> int:
        """Return the highest square of a non-empty set."""
        return 63 - to_int64(leading_zeros(bitboard))

    @compiled
    def count_squares(bitboard: np.uint64) -> int:
        """Return how many squares are in the set."""
        return to_int64(np.bitwise_count(bitboard))


def square_name(square: int) -> str:
    """Turn 28 into 'e4'."""
    return 'abcdefgh'[square % 8] + str(square // 8 + 1)


def parse_square(name: str) -> int:
    """
    Turn 'e4' into 28.

    Raises
    ------
    ValueError
        If the text is not a square name.
    """
    if len(name) != 2 or name[0] not in 'abcdefgh' or name[1] not in '12345678':
        raise ValueError(f'not a square: {name!r}')
    return (int(name[1]) - 1) * 8 + 'abcdefgh'.index(name[0])


def draw_bitboard(bitboard: int) -> str:
    """Draw a bitboard as text with rank 8 on top, for debugging."""
    value = int(bitboard)
    rows = []
    for rank in range(7, -1, -1):
        rows.append(' '.join('x' if value >> (rank * 8 + file) & 1 else '.' for file in range(8)))
    return '\n'.join(rows)
