"""
Transposition table: the shape of a stored search result.

The table is a plain dict on purpose — the probe runs at every node, so a
class would add a method call to the hottest path for nothing. What needs a
home is the contract.

An entry is `(depth, flag, score, best_move, generation)`:

- `depth`      how deep the search behind `score` was; a shallower entry
               cannot answer a deeper question, so probes compare this.
- `flag`       how to read `score`, one of the three constants below.
- `score`      the value found. Mate scores are never stored: they are
               relative to the root, so reusing one at another depth would
               claim the wrong distance.
- `best_move`  the move that caused the cutoff, still useful for ordering
               when the score itself is not.
- `generation` which search wrote the entry, so replacement can prefer
               evicting leftovers from earlier moves.

Zobrist keys identify positions absolutely, so a table may be kept across
searches — `engine.uci` holds a game-long one.
"""
from engine.movegen import MoveTuple

# zobrist_key -> (depth, flag, score, best_move, generation)
TTable = dict[int, tuple[int, int, int, MoveTuple | None, int]]

# Transposition table bound flags
TT_EXACT, TT_LOWER, TT_UPPER = 0, 1, 2
