"""
Texel tuning: fit the evaluation's constants to real game outcomes.

The evaluation carries ~34 hand-picked constants. This fits them to data
instead.

The method (Peter Osterlund's, hence "Texel") is one idea: take a large set of
positions whose games are known to have been won, drawn or lost, squash each
evaluation through a sigmoid to turn centipawns into a predicted win
probability, and choose the weights minimizing the squared error against what
actually happened. No chess knowledge is needed — the games are the ground
truth, and the fit decides what a bishop pair is worth.

    E = mean over positions of (result - sigmoid(-K * score / 400)) ** 2

`result` is 1.0, 0.5 or 0.0 and `score` is `evaluate()`, both from White's
perspective, so they agree on sign by construction. K sets how sharply
centipawns become probability, and is fitted once before any weight moves,
because every later comparison depends on it.

Where the positions come from
-----------------------------

Texel tuning wants hundreds of thousands of positions. Fitting ~30 parameters
on a small set learns the noise in it, and the numbers look like an
improvement while being worth nothing.

Two safeguards are built in rather than optional:

- *The split is by group, not by position.* Positions from one game are
  strongly correlated, so a position-level split leaks the answer across it
  and makes validation error meaninglessly optimistic. A group is one
  contiguous block of the input file.
- *A change is kept only if it improves error on groups the fit has never
  seen.* Training error always falls; that is what fitting is. Only the
  held-out number is evidence.

The scale requirement is not a rule of thumb, and getting it wrong is silent.
An earlier version read the bot's own PGNs: 127 games gave 3,231 positions,
~111 per parameter, and produced nonsense — held-out error *rose*, bishop
fitted below knight, outposts were penalized and every passed-pawn bonus went
negative.

The tempting fix is "collect more games", and it is the wrong one. Even 600
games would have been ~50x short, while public labeled sets have existed for
years — Texel's own paper used 8.8M positions. When a tool seems to need data
that does not exist, check what its loader can read before collecting any.

The default input is `quiet-labeled.epd`: 725,000 already-quiet labeled
positions, ~39 MB, unrelated to this engine's games. Not committed; fetch it
once with:

    curl -Lo ~/.local/share/pycheckmate/quiet-labeled.epd \\
      https://raw.githubusercontent.com/KierenP/ChessTrainingSets/master/quiet-labeled.epd

Treat the output as a hypothesis, not a result. Applying these values is a
behaviour change, and `PIECE_VALUES` is shared with the search's static
exchange evaluation, so it moves move ordering as well as scoring. That needs
an SPRT, not a held-out error number.

Reading the answer
------------------

One fit is a draw from a distribution. Run three or four `--seed` values: if
they disagree about *which way* a parameter should move, the fit is learning
noise however good the error looks.

    printf '%s\\n' 1 2 3 4 | xargs -P 2 -I{} sh -c \\
      'PYTHONPATH=. uv run --no-project -p pypy3.11 python -m engine.tools.tune \\
         --seed {} > /tmp/tune-seed{}.log 2>&1'

`-P 2` is capped by memory, not cores — see `DEFAULT_EPD_LIMIT`.

Usage
-----
    PYTHONPATH=. uv run --no-project -p pypy3.11 python -m engine.tools.tune

PyPy earns the flag: `evaluate()` is 2.25 us there against 20.1 us on CPython,
and this loop does nothing else.
"""
import argparse
import math
import os
import random
import sys
from collections.abc import Callable

from engine import eval as ev
from engine.board import GameState

# Kept beside the other generated data, not in the repo: 39 MB of someone
# else's positions.
DEFAULT_EPD = os.path.expanduser(
    '~/.local/share/pycheckmate/quiet-labeled.epd')

# EPD lines per group. Neighbouring lines come from the same game, so
# splitting whole blocks keeps a game's correlated positions on one side of
# the cut; only a block's two edge lines can straddle a game.
EPD_BLOCK_SIZE = 512

# The one number here worth getting right, and memory caps it, not time: a
# `GameState` is 5.6 KB under PyPy, so the full 725k file wants ~3.9 GB while
# 200,000 costs ~1.1 GB and still gives ~5,100 positions per parameter. On an
# 8 GB machine that caps parallel seeds at two.
#
# Swapping does not announce itself as a memory problem — it announces itself
# as whatever was being timed. The SPRT harness lost a whole run to it.
DEFAULT_EPD_LIMIT = 200_000

# Fraction of *groups* held out — groups, not positions; see the docstring
VALIDATION_FRACTION = 0.25

# Seeded, so a run is reproducible and two runs compare
SPLIT_SEED = 20260722

RESULT_SCORE = {'1-0': 1.0, '0-1': 0.0, '1/2-1/2': 0.5}

# One unit of the split: positions that belong together, with the result each
# is labeled with. Results are per position because EPD labels every line
# separately — a block is a proxy for "same game", not a guarantee.
Group = tuple[list[GameState], list[float]]


def sigmoid(score: float, k: float) -> float:
    """
    Centipawns -> predicted win probability for White, in [0, 1].

    Larger `k` turns centipawns into certainty faster.
    """
    return 1.0 / (1.0 + math.pow(10.0, -k * score / 400.0))


def load_epd(path: str, limit: int | None = DEFAULT_EPD_LIMIT,
             block_size: int = EPD_BLOCK_SIZE) -> list[Group]:
    """
    Read a labeled EPD file into position groups.

    Each line is a FEN plus the game result in EPD's `c9` field:

        rn2kb1r/ppp1pp1p/... b KQkq - c9 "0-1";

    These files carry only four FEN fields, which `GameState.from_fen` accepts;
    the defaulted half-move clock does not matter, since `evaluate()` is a pure
    function of the position.

    Sampling takes every Nth *block*, not every Nth line, which keeps blocks
    contiguous — so a game is not split across the cut — while spreading the
    sample over the whole file rather than a prefix.

    Parameters
    ----------
    path : str
    limit : int or None, optional
        Approximate cap on positions. None reads the whole file, ~4.6 GB for
        a 725k-line set.
    block_size : int, optional
        Lines per group.
    """
    with open(path, encoding='utf-8') as handle:
        lines = [line for line in handle if ' c9 ' in line]

    blocks = [lines[i:i + block_size]
              for i in range(0, len(lines), block_size)]
    if limit is not None and limit < len(lines):
        # Index the wanted blocks directly rather than striding then
        # truncating. `blocks[::step][:wanted]` looks equivalent and is not:
        # integer division over-strides, so the cut discards the tail the
        # stride was there to reach — at the default limit, the last 17.6% of
        # the file, unreachable at *every* seed.
        wanted = max(1, limit // block_size)
        blocks = [blocks[i * len(blocks) // wanted] for i in range(wanted)]

    groups: list[Group] = []
    for block in blocks:
        positions: list[GameState] = []
        results: list[float] = []
        for line in block:
            fen, _, tail = line.partition(' c9 ')
            result = tail.strip().rstrip(';').strip('"')
            if result not in RESULT_SCORE:
                continue
            try:
                position = GameState.from_fen(fen)
            except (ValueError, KeyError, IndexError):
                continue          # a malformed line is skipped
            positions.append(position)
            results.append(RESULT_SCORE[result])
        if positions:
            groups.append((positions, results))
    return groups


def mean_squared_error(positions: list[GameState], results: list[float],
                       k: float) -> float:
    """
    Mean squared error of the current evaluation over a position set.

    Parameters
    ----------
    positions : list of GameState
    results : list of float
        Game results aligned with `positions`, from White's perspective.
    k : float
        Sigmoid scale.
    """
    # The cache is keyed on the position and knows nothing about the weights,
    # so it must be dropped whenever they change
    ev._EVAL_CACHE.clear()
    total = 0.0
    for position, result in zip(positions, results, strict=True):
        diff = result - sigmoid(ev.evaluate(position), k)
        total += diff * diff
    return total / len(positions)


def fit_k(positions: list[GameState], results: list[float]) -> float:
    """
    Fit the sigmoid scale to the *current* weights, by a coarse-then-fine scan.

    Done once, before any weight is tuned: re-fitting K mid-run would move the
    target the weights are being fitted against.
    """
    best_k, best_error = 1.0, float('inf')
    for k in [x / 100.0 for x in range(20, 300, 10)]:
        error = mean_squared_error(positions, results, k)
        if error < best_error:
            best_k, best_error = k, error
    for k in [best_k - 0.09 + x / 100.0 for x in range(19)]:
        if k <= 0:
            continue
        error = mean_squared_error(positions, results, k)
        if error < best_error:
            best_k, best_error = k, error
    return best_k


class Parameter:
    """
    One tunable number, with the plumbing to read and write it.

    Some constants are module-level ints and some live inside tuples; a
    uniform getter/setter pair keeps the descent from caring which.

    Attributes
    ----------
    name : str
        Label used in the report.
    get, set : callable
    step : int
        Initial step size for the descent.
    """

    def __init__(self, name: str, get: Callable[[], int],
                 set_: Callable[[int], None], step: int = 8) -> None:
        self.name = name
        self.get = get
        self.set = set_
        self.step = step


def _scalar(name: str, step: int = 8) -> Parameter:
    """Wrap a plain module-level constant of `engine.eval`."""
    return Parameter(name,
                     lambda: getattr(ev, name),
                     lambda v: setattr(ev, name, v),
                     step)


def _element(name: str, index: int, step: int = 8) -> Parameter:
    """Wrap one slot of a tuple constant of `engine.eval`."""
    def get() -> int:
        return getattr(ev, name)[index]

    def set_(value: int) -> None:
        current = list(getattr(ev, name))
        current[index] = value
        setattr(ev, name, tuple(current))

    return Parameter(f'{name}[{index}]', get, set_, step)


def parameters() -> list[Parameter]:
    """
    The constants this tool fits, in a stable order.

    Piece-square tables are excluded: 384 more numbers that a set this size
    would only memorize. What is left are the terms that were guessed outright.

    `PIECE_VALUES` is included for the four pieces, and is shared with the
    search's static exchange evaluation — changing it moves move ordering as
    well as scoring.
    """
    params = [
        _element('PIECE_VALUES', 2, step=10),   # knight
        _element('PIECE_VALUES', 3, step=10),   # bishop
        _element('PIECE_VALUES', 4, step=15),   # rook
        _element('PIECE_VALUES', 5, step=25),   # queen
        _scalar('BISHOP_PAIR_BONUS'),
        _scalar('BAD_BISHOP_PENALTY', step=2),
        _scalar('KNIGHT_OUTPOST_BONUS'),
        _scalar('ROOK_SEMI_OPEN_FILE_BONUS', step=4),
        _scalar('ROOK_OPEN_FILE_BONUS', step=4),
        _scalar('ROOK_ON_SEVENTH_BONUS', step=4),
        _scalar('DOUBLED_PAWN_PENALTY', step=4),
        _scalar('ISOLATED_PAWN_PENALTY', step=4),
        _scalar('KING_SHIELD_BONUS', step=4),
        _scalar('KING_ATTACKER_WEIGHT', step=1),
    ]
    params += [_element('MOBILITY_BONUS', i, step=1) for i in (2, 3, 4, 5)]
    params += [_element('PASSED_PAWN_BONUS', r, step=8) for r in range(1, 7)]
    params += [_element('PASSED_PAWN_BONUS_END', r, step=8) for r in range(1, 7)]
    return params


def tune(train: tuple[list[GameState], list[float]],
         valid: tuple[list[GameState], list[float]],
         k: float, max_rounds: int,
         only: str | None = None) -> list[tuple[str, int, int]]:
    """
    Coordinate descent over the parameter set.

    Each round tries every parameter up and down by its step, keeping a move
    only if it lowers *training* error. A round that changes nothing halves
    the steps; at zero the fit is done.

    Validation error is measured and reported every round but never steers the
    search, which is what makes it evidence rather than another thing fitted.

    Parameters
    ----------
    train, valid : tuple
        Training and held-out positions with their results.
    k : float
        Sigmoid scale, already fitted.
    max_rounds : int
        Safety cap.

    Returns
    -------
    list of (str, int, int)
        Name, original and fitted value, for every parameter that moved.
    """
    params = parameters()
    if only is not None:
        # Fit one parameter, holding the rest at their already-validated
        # values, so a new term can be fitted without re-opening settled ones
        params = [p for p in params if p.name == only]
        if not params:
            raise SystemExit(f'--only {only!r} matches no parameter')
    original = {p.name: p.get() for p in params}
    steps = {p.name: p.step for p in params}

    best = mean_squared_error(*train, k)
    best_valid = mean_squared_error(*valid, k)
    # Early stopping. Training error falls forever, so the fit is kept at its
    # best *held-out* point, not its last one — on this dataset that
    # distinction is the whole result.
    best_snapshot = {p.name: p.get() for p in params}
    print(f'  start   train {best:.6f}   valid {best_valid:.6f}')

    for round_index in range(1, max_rounds + 1):
        improved = False
        for param in params:
            step = steps[param.name]
            if step == 0:
                continue
            base = param.get()
            for candidate in (base + step, base - step):
                param.set(candidate)
                error = mean_squared_error(*train, k)
                if error < best:
                    best, improved = error, True
                    break
                param.set(base)
        valid_error = mean_squared_error(*valid, k)
        marker = ''
        if valid_error < best_valid:
            best_valid = valid_error
            best_snapshot = {p.name: p.get() for p in params}
            marker = '  <- best held-out'
        print(f'  round {round_index:2}  train {best:.6f}   '
              f'valid {valid_error:.6f}{marker}')
        if not improved:
            if all(s == 0 for s in steps.values()):
                break
            steps = {name: s // 2 for name, s in steps.items()}

    # Roll back to the best held-out point
    for param in params:
        param.set(best_snapshot[param.name])
    print(f'  kept the round with valid {best_valid:.6f} '
          f'(start was {mean_squared_error(*valid, k):.6f} after rollback)')

    return [(p.name, original[p.name], p.get())
            for p in params if p.get() != original[p.name]]


def main() -> None:
    """Load positions, fit K, run the descent, and report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--epd', default=DEFAULT_EPD,
                        help='labeled EPD file to fit on (the default input)')
    parser.add_argument('--limit', type=int, default=DEFAULT_EPD_LIMIT,
                        help='cap the positions sampled; 0 reads the whole '
                             f'file (default {DEFAULT_EPD_LIMIT:,})')
    parser.add_argument('--rounds', type=int, default=12)
    parser.add_argument('--seed', type=int, default=SPLIT_SEED)
    parser.add_argument('--only', default=None,
                        help='fit only this named parameter, holding the rest '
                             'at their current values')
    args = parser.parse_args()

    if not os.path.exists(args.epd):
        print(f'no EPD file at {args.epd}\n'
              'fetch it once with:\n'
              '  curl -Lo ' + args.epd + ' \\\n'
              '    https://raw.githubusercontent.com/KierenP/'
              'ChessTrainingSets/master/quiet-labeled.epd',
              file=sys.stderr)
        raise SystemExit(1)
    print(f'reading positions from {args.epd}')
    # 0 means no cap, the only way the command line reaches limit=None. Read
    # the memory note on DEFAULT_EPD_LIMIT first.
    groups = load_epd(args.epd, args.limit or None)
    if not groups:
        print('no usable positions found', file=sys.stderr)
        raise SystemExit(1)

    rng = random.Random(args.seed)
    shuffled = groups[:]
    rng.shuffle(shuffled)
    cut = int(len(shuffled) * (1.0 - VALIDATION_FRACTION))

    def flatten(subset: list[Group]) -> tuple[list[GameState], list[float]]:
        positions: list[GameState] = []
        results: list[float] = []
        for group_positions, group_results in subset:
            positions.extend(group_positions)
            results.extend(group_results)
        return positions, results

    train = flatten(shuffled[:cut])
    valid = flatten(shuffled[cut:])
    # One group puts every position on one side of the cut, and the empty side
    # divides by zero inside `mean_squared_error`. A smoke run asks for exactly
    # that, so say what to change instead of raising from three frames in.
    if not train[0] or not valid[0]:
        print(f'only {len(groups)} group(s) — too few to split; raise --limit',
              file=sys.stderr)
        raise SystemExit(1)
    print(f'{len(groups)} groups -> {len(train[0]):,} training positions '
          f'from {cut} groups, {len(valid[0]):,} validation positions '
          f'from {len(shuffled) - cut} groups')
    print(f'{len(train[0]) / max(1, len(parameters())):,.0f} training '
          f'positions per parameter')

    k = fit_k(*train)
    print(f'fitted K = {k:.2f}')

    changed = tune(train, valid, k, args.rounds, only=args.only)
    print()
    if not changed:
        print('no parameter moved: the data does not support a fit')
        return
    print(f'{len(changed)} parameters moved:')
    for name, before, after in changed:
        print(f'  {name:28} {before:6} -> {after:6}   ({after - before:+})')


if __name__ == '__main__':
    main()
