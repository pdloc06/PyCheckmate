"""The one place that decides how the engine's functions are compiled."""
from collections.abc import Callable
from typing import TypeVar, cast

from numba import njit

Function = TypeVar('Function', bound=Callable)


def compiled(function: Function) -> Function:
    """
    Compile a function to machine code on its first call.

    `nogil` lets the GUI and the UCI reader keep running during a search. Set
    `NUMBA_DISABLE_JIT=1` to run everything as plain Python with working
    breakpoints, or `NUMBA_BOUNDSCHECK=1` to check every array index.
    """
    return cast(Function, njit(cache=True, nogil=True, error_model='numpy')(function))
