"""
The headless chess engine package: rules, search, and UCI plumbing.

Nothing here imports pygame, so the package runs under any bare interpreter —
including PyPy, whose JIT makes the search about twice as fast. The GUI talks
to it through GameState/Move, or over UCI when PyPy is available.

Modules
-------
board      : board state, make/unmake, attack detection, FEN, Zobrist keys
movegen    : legal and capture generation, as free functions over a GameState
eval       : static evaluation — material, piece-square tables, positional terms
search     : negamax with alpha-beta, TT, quiescence, ordering, time management
tt         : transposition table entry layout and flags
pgn        : PGN/SAN import
book       : opening book lookup
analysis   : chess.com-style game review
uci        : UCI protocol adapter (run with `python -m engine.uci`)
uci_client : host-side client that spawns `engine.uci` as a subprocess

Dependencies run strictly one way, and must keep doing so:

    board <- movegen <- eval <- search

`board` imports none of the others, so a cycle can only appear by adding an
import that points backwards along that chain.

Tooling lives in `engine.tools`, which imports from here but is never imported
by the engine.
"""
