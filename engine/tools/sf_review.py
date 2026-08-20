"""
Grade the bot's real games with Stockfish rather than with this engine.

An engine cannot grade itself. Its own search has a structural blind spot: it
misjudges a position identically when playing and when grading, so the move
looks fine both times.

Stockfish is independent and far stronger, so its verdict is the one worth
trusting. This drives a Stockfish subprocess over plain UCI — reusing
`UciEngineClient`, no new dependency — replays every PGN in the record
directory, and reports what Lichess reports: average centipawn loss, and
counts of inaccuracies, mistakes and blunders.

The point is splitting those by engine version. Records written before version
stamping carry no marker, so games are bucketed by file mtime against `--cut`.

    PYTHONPATH=. uv run --no-project python -m engine.tools.sf_review
    ... -m engine.tools.sf_review --depth 16 --cut "2026-07-19 14:45:10"
    ... -m engine.tools.sf_review --limit 2          # smoke run

Never run a full pass while the bot is playing: Stockfish competes with the
live engine for CPU and degrades the very games being collected.
"""
import argparse
import datetime
import math
import glob
import os
import re
import shutil
import sys

from engine import pgn
from engine.board import GameState
from engine.uci_client import EngineClientError, UciEngineClient

# Where lichess-bot drops its PGNs (config.yml: pgn_directory)
DEFAULT_RECORDS = os.path.expanduser(
    '~/PycharmProjects/lichess-bot/game_records')
OUR_NAME = 'PyCheckmate'

# Fixed depth, not movetime: reproducible across runs and machines. 16 is deep
# enough to be stable and shallow enough to finish in minutes.
DEFAULT_DEPTH = 16

# One thread keeps a batch run from monopolising the machine
SF_THREADS = 1
SF_HASH_MB = 256

# A mate is not a centipawn score; map it to something large but finite
MATE_SCORE = 10_000

# Clamped *before* differencing, which is what makes the numbers agree with
# Lichess. Without it, every move in an already-lost position keeps scoring
# huge losses against a -2000 baseline and one bad game inflates the average.
# Past a rook up, +900 versus +2500 is nobody's mistake.
EVAL_CLAMP = 1_000
MAX_CPL = 1_000

# Lichess's ladder, in centipawns of loss
INACCURACY = 50
MISTAKE = 100
BLUNDER = 300

# Lichess's win% and accuracy curves, so the numbers line up with the site
WIN_PERCENT_SLOPE = 0.00368208
ACCURACY_SCALE = 103.1668
ACCURACY_DECAY = 0.04354
ACCURACY_OFFSET = 3.1669


def find_stockfish() -> str:
    """
    Locate a Stockfish binary.

    Raises
    ------
    SystemExit
        With an install hint; a clear message beats a spawn traceback.
    """
    found = shutil.which('stockfish')
    if found:
        return found
    for path in ('/opt/homebrew/bin/stockfish', '/usr/local/bin/stockfish'):
        if os.path.exists(path):
            return path
    sys.exit('stockfish not found — install it with:  brew install stockfish')


def white_pov(score: int, is_mate: bool, white_to_move: bool) -> int:
    """
    A UCI score -> centipawns from White's point of view.

    UCI reports from the side to move's perspective, which flips every ply.
    Comparing consecutive positions only means something once both sit in the
    same frame.

    Parameters
    ----------
    score : int
        Raw UCI value: centipawns, or moves-to-mate when `is_mate`.
    is_mate : bool
    white_to_move : bool
        Side to move in the position that produced the score.

    Returns
    -------
    int
        Positive favours White, clamped to +-`EVAL_CLAMP`.
    """
    if is_mate:
        # Nearer mates score higher: mate in 1 beats mate in 5
        value = MATE_SCORE - abs(score)
        value = value if score > 0 else -value
    else:
        value = score
    signed = value if white_to_move else -value
    return min(max(signed, -EVAL_CLAMP), EVAL_CLAMP)


def win_percent(centipawns: int) -> float:
    """
    Centipawns -> expected score, 0-100, for the side they favour.

    Centipawns are not linear in practical value: +100 to +200 changes a game
    far more than +900 to +1000. Lichess maps them through a logistic curve
    before grading, and matching it is what makes these numbers comparable.
    """
    return 50 + 50 * (2 / (1 + math.exp(-WIN_PERCENT_SLOPE * centipawns)) - 1)


def move_accuracy(before: float, after: float) -> float:
    """
    Grade one move on Lichess's 0-100 accuracy scale.

    Accuracy follows how much *winning chance* a move gave away, not how many
    centipawns, so a blunder in an already-lost position costs little — which
    is how players actually judge moves.

    Parameters
    ----------
    before, after : float
        Win percentage for the mover, before and after the move.

    Notes
    -----
    Lichess also weights each move by the position's local volatility and
    blends a harmonic mean into the game total. This is the per-move curve
    only, so an average of it runs slightly high on sharp games — fine for
    comparing games against each other, which is what it is for.
    """
    loss = max(0.0, before - after)
    raw = ACCURACY_SCALE * math.exp(-ACCURACY_DECAY * loss) - ACCURACY_OFFSET
    return min(100.0, max(0.0, raw))


def analyse_game(path: str, engine: UciEngineClient, depth: int
                 ) -> tuple[str, list[tuple[bool, int]]] | None:
    """
    Replay one PGN and measure the centipawn loss of every move.

    Each position is evaluated once and reused as the "after" of one move and
    the "before" of the next, halving the Stockfish calls.

    Parameters
    ----------
    path : str
        The PGN file.
    engine : UciEngineClient
        A ready Stockfish client.
    depth : int
        Fixed depth per position.

    Returns
    -------
    tuple of (str, list of (bool, int)), or None
        `(our_colour, moves)`, each move being `(is_ours, centipawn_loss)`.
        None when the file will not parse or the bot did not play in it.
    """
    with open(path, encoding='utf-8', errors='replace') as handle:
        text = handle.read()
    white = (re.search(r'\[White "([^"]*)"', text) or [None, ''])[1]
    black = (re.search(r'\[Black "([^"]*)"', text) or [None, ''])[1]
    if OUR_NAME not in (white, black):
        return None
    our_colour = 'w' if white == OUR_NAME else 'b'

    try:
        _fen, sans = pgn.parse_pgn(text)
    except pgn.PgnError:
        return None

    # Replay into UCI notation, which is what Stockfish speaks
    gs = GameState()
    uci_moves: list[str] = []
    movers: list[bool] = []          # True where White moved
    for san in sans:
        try:
            move = pgn.san_to_move(gs, san)
        except pgn.PgnError:
            break
        movers.append(gs.white_to_move)
        uci_moves.append(move.get_uci_notation())
        gs.make_move(move, annotate=False)

    if len(uci_moves) < 2:
        return None

    # evals[i] is the position *before* move i
    evals: list[int] = []
    for i in range(len(uci_moves) + 1):
        _best, score, is_mate = engine.analyse(uci_moves[:i], depth)
        # The side to move alternates from White at the start
        evals.append(white_pov(score, is_mate, i % 2 == 0))

    moves: list[tuple[bool, int]] = []
    for i, by_white in enumerate(movers):
        # A move is bad if it moves the White-POV score against its own side.
        # Clamped at zero: beating Stockfish's expectation is not a negative
        # loss, only a different plan.
        swing = evals[i] - evals[i + 1] if by_white else evals[i + 1] - evals[i]
        loss = min(max(swing, 0), MAX_CPL)
        moves.append((by_white == (our_colour == 'w'), loss))
    return our_colour, moves


def summarise(label: str, losses: list[int]) -> None:
    """Print one Lichess-style statistics row for a set of moves."""
    if not losses:
        print(f'  {label:<28} (no moves)')
        return
    acpl = sum(losses) / len(losses)
    inacc = sum(1 for c in losses if INACCURACY <= c < MISTAKE)
    mist = sum(1 for c in losses if MISTAKE <= c < BLUNDER)
    blun = sum(1 for c in losses if c >= BLUNDER)
    print(f'  {label:<28} ACPL {acpl:6.1f}   '
          f'inacc {inacc:3d}  mistakes {mist:3d}  blunders {blun:3d}   '
          f'({len(losses)} moves)')


def main() -> None:
    """Analyse the game records with Stockfish, reported by engine version."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--records', default=DEFAULT_RECORDS)
    parser.add_argument('--depth', type=int, default=DEFAULT_DEPTH)
    parser.add_argument('--cut', default='2026-07-19 14:45:10',
                        help='version cut "YYYY-MM-DD HH:MM:SS"; games before '
                             'it are the old engine, from it the new one')
    parser.add_argument('--limit', type=int, default=0,
                        help='analyse only the newest N games (smoke runs)')
    args = parser.parse_args()

    cut = datetime.datetime.strptime(args.cut, '%Y-%m-%d %H:%M:%S').timestamp()
    files = sorted(glob.glob(os.path.join(args.records, '*.pgn')),
                   key=os.path.getmtime)
    if args.limit:
        files = files[-args.limit:]
    if not files:
        sys.exit(f'no PGNs under {args.records}')

    engine = UciEngineClient([find_stockfish()])
    engine.set_option('Threads', SF_THREADS)
    engine.set_option('Hash', SF_HASH_MB)
    print(f'Stockfish depth {args.depth}, {len(files)} game(s), '
          f'cut at {args.cut}\n')

    buckets: dict[str, list[int]] = {'old': [], 'new': [], 'opp': []}
    games = {'old': 0, 'new': 0}
    try:
        for path in files:
            got = analyse_game(path, engine, args.depth)
            if got is None:
                continue
            _colour, moves = got
            era = 'new' if os.path.getmtime(path) >= cut else 'old'
            games[era] += 1
            ours = [loss for is_ours, loss in moves if is_ours]
            theirs = [loss for is_ours, loss in moves if not is_ours]
            buckets[era].extend(ours)
            buckets['opp'].extend(theirs)
            # Per-game ACPL, so this line can be checked against the site's
            # analysis of the same game
            print(f'  {os.path.basename(path)[:44]:<44} [{era}] '
                  f'engine {sum(ours) / max(len(ours), 1):5.1f}  '
                  f'opponent {sum(theirs) / max(len(theirs), 1):5.1f}',
                  flush=True)
    except (EngineClientError, KeyboardInterrupt) as exc:
        print(f'\nstopped early: {exc}')
    finally:
        engine.close()

    print(f'\n=== Stockfish {args.depth}-ply verdict ===')
    summarise(f'engine, before cut ({games["old"]} games)', buckets['old'])
    summarise(f'engine, after cut  ({games["new"]} games)', buckets['new'])
    summarise('opponents (all games)', buckets['opp'])
    print('\nLower ACPL is better. Comparing the two engine rows is the '
          'change under test,\njudged by a referee with no stake in this '
          "engine's evaluation being right.")


if __name__ == '__main__':
    main()
