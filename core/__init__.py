"""
PyCheckmate's compiled chess engine.

Every module is Python, compiled to machine code by Numba on first use. Read
them in the order of the import chain:

    bitboard <- attacks <- position <- movegen <- evaluate <- search <- engine <- uci
                                                   table <-

The compiled code is cached on disk. Numba only notices edits to the file a
function lives in, not to the files it calls into, so `cache` keys the cache
folder on the source of the whole package.
"""
from core.cache import use_package_cache

use_package_cache()
