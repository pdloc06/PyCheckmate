"""
Decide whether a change gains Elo, by SPRT rather than a fixed-size match.

A 100-game match resolves +-70 Elo and a 400-game match +-35, so judging a
5-20 Elo change that way is not a strict test but an undetectable one: the
answer sits inside the error bar before the first game is played.

A Sequential Probability Ratio Test fixes the *design* instead of the sample
size. Two hypotheses are stated up front — H0 "worth at most `elo0`" and H1
"worth at least `elo1`" — and the evidence is tested against both after every
game, stopping the moment one is decisively favoured. A real gain is confirmed
in far fewer games than a fixed match needs, a regression is caught early, and
a genuinely neutral change simply runs on instead of producing a fake verdict.
(https://www.chessprogramming.org/Sequential_Probability_Ratio_Test)

This is a thin wrapper over `fastchess`, which runs the tournament and the
statistics. What it adds is the setup that is easy to get subtly wrong:

- each side runs from *its own checkout*, so a baseline worktree really
  executes the baseline's code;
- games come in colour-reversed pairs (``-repeat``), so an unbalanced opening
  is handed to each engine once and cancels;
- the book is `books/uho_5000.epd`, a seeded sample of Stockfish's
  UHO_Lichess_4852_v1. Unbalanced human openings cut the draw rate, which
  raises the information per game; random opening walks do neither, and can
  start a game already lost.

    git worktree add /tmp/baseline master
    PYTHONPATH=. uv run --no-project python -m engine.tools.sprt /tmp/baseline
    ... -m engine.tools.sprt /tmp/baseline --tc 10+0.1 --elo1 5

Either side can be another engine, and `--games` plays a fixed match instead.
v2 against v1.0.0:

    ... -m engine.tools.sprt . --new-command ".venv/bin/python -m core.uci" --games 100

Read the verdict literally. "H1 accepted" means the change is probably worth
more than `elo1`; "H0 accepted" means it probably is not, which is *not* the
same as harmful. A run that stalls without a verdict is neutral in the range
tested, and a neutral change that simplifies the code is still worth keeping.
"""
import argparse
import os
import shutil
import subprocess
import sys

from engine.uci_client import PROJECT_ROOT, engine_command

# The book ships with the repo so a test is reproducible from a clean clone.
DEFAULT_BOOK = os.path.join(PROJECT_ROOT, 'books', 'uho_5000.epd')

# 60+0 is a faithful scale model of the deployed 5+0. The hoarding tiers are
# fractions of the starting clock, so they scale on their own, but
# `MOVE_OVERHEAD` + `CLOCK_RESERVE` (1.15s) are genuinely absolute — network
# latency does not shrink with the clock — and eat a growing share of a
# smaller one: 0.4% of 300s, 1.9% of 60s, 11.5% of 10s. 60s keeps that under
# 2% while running ~5x faster than the deployed control. Below it, the engine
# is measurably playing a different game.
DEFAULT_TC = '60+0'

# "Is this worth at least 5 Elo?", the customary bounds for an incremental
# change. alpha and beta are the false-positive and false-negative rates.
DEFAULT_ELO0 = 0.0
DEFAULT_ELO1 = 5.0
DEFAULT_ALPHA = 0.05
DEFAULT_BETA = 0.05

# Memory caps this, not cores — and getting it wrong does not look like a
# resource problem. At 4, both engines overran the 60s clock by 130-210s and
# forfeited, the overrun growing through each game, which reads exactly like a
# search bug. It is not one: each engine holds a 2M-entry transposition table
# plus a 1M-entry eval cache, 460-625 MB per process partway through one game
# and still climbing. Concurrency N runs 2N engines, so 4 put 8 processes on
# 8 GB, the machine swapped, and the clock is what noticed.
#
# 2 keeps four processes at ~2.5 GB. Raise it only for more RAM, not more
# cores; 3 already saturates this machine's performance cores.
DEFAULT_CONCURRENCY = 2

# A backstop against a bug that leaves two engines shuffling forever
MAX_MOVES = 300


def find_fastchess() -> str:
    """
    Locate the fastchess binary.

    Raises
    ------
    SystemExit
        With build instructions when it is missing.
    """
    found = shutil.which('fastchess')
    if found:
        return found
    local = os.path.expanduser('~/.local/bin/fastchess')
    if os.path.exists(local):
        return local
    sys.exit('fastchess not found. Build it with:\n'
             '  git clone --depth 1 https://github.com/Disservin/fastchess\n'
             '  cd fastchess && make -j8 && cp fastchess ~/.local/bin/')


def engine_args(name: str, checkout: str, engine: str | None = None) -> list[str]:
    """
    The fastchess arguments that run one checkout as a UCI engine.

    `dir` is set to that checkout, which is what makes a baseline worktree
    execute the baseline's code rather than the working tree's.

    Parameters
    ----------
    name : str
        Label for this engine in the output.
    checkout : str
        The repo checkout to run.
    engine : str, optional
        Its command, see `engine_command`.
    """
    interpreter, *module_args = engine_command(engine, checkout)
    return ['-engine', f'cmd={interpreter}', f'name={name}',
            f'dir={checkout}', f'args={" ".join(module_args)}']


def main() -> None:
    """Run an SPRT of the working tree against a baseline checkout."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline', help='path to the baseline checkout')
    parser.add_argument('--new', default=str(PROJECT_ROOT),
                        help='checkout under test (default: this repo)')
    parser.add_argument('--new-command', help='engine command for the new side (default: engine.uci)')
    parser.add_argument('--base-command', help='engine command for the baseline (default: engine.uci)')
    parser.add_argument('--games', type=int, help='play exactly this many games, without an SPRT')
    parser.add_argument('--tc', default=DEFAULT_TC)
    parser.add_argument('--book', default=DEFAULT_BOOK)
    parser.add_argument('--elo0', type=float, default=DEFAULT_ELO0)
    parser.add_argument('--elo1', type=float, default=DEFAULT_ELO1)
    parser.add_argument('--alpha', type=float, default=DEFAULT_ALPHA)
    parser.add_argument('--beta', type=float, default=DEFAULT_BETA)
    parser.add_argument('--concurrency', type=int, default=DEFAULT_CONCURRENCY)
    parser.add_argument('--rounds', type=int, default=20000,
                        help='upper bound; SPRT normally stops long before')
    parser.add_argument('--pgnout', default='')
    args = parser.parse_args()

    if not os.path.isdir(args.baseline):
        sys.exit(f'baseline checkout not found: {args.baseline}')
    if not os.path.exists(args.book):
        sys.exit(f'opening book not found: {args.book}')

    command = [
        find_fastchess(),
        *engine_args('new', os.path.abspath(args.new), args.new_command),
        *engine_args('base', os.path.abspath(args.baseline), args.base_command),
        '-each', f'tc={args.tc}',
        '-openings', f'file={args.book}', 'format=epd', 'order=random',
        # Colour-reversed pairs, so an opening's advantage cancels
        '-repeat',
        '-rounds', str(args.games // 2 if args.games else args.rounds), '-games', '2',
        '-concurrency', str(args.concurrency),
        '-maxmoves', str(MAX_MOVES),
        '-recover',
    ]
    if not args.games:
        command += ['-sprt', f'elo0={args.elo0}', f'elo1={args.elo1}',
                    f'alpha={args.alpha}', f'beta={args.beta}', 'model=normalized']
    if args.pgnout:
        command += ['-pgnout', f'file={args.pgnout}']

    print(f'new:      {args.new}\nbaseline: {args.baseline}')
    design = (f'{args.games} games' if args.games else
              f'SPRT elo0={args.elo0} elo1={args.elo1} alpha={args.alpha} beta={args.beta}')
    print(f'tc {args.tc}, {design}\n')
    sys.exit(subprocess.call(command))


if __name__ == '__main__':
    main()
