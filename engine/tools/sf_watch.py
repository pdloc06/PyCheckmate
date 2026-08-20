"""
Grade each finished bot game with Stockfish, automatically, as it arrives.

Grading by hand means running the bot for a day, stopping it, then running
`engine.tools.sf_review` over the whole directory — which wastes the idle time
between games and only happens when someone is around to start it.

This daemon watches the record directory and, whenever a game finishes *and the
bot is not playing*, grades that game and appends the result to a JSON Lines
file outside the repo. Over a multi-day run the analysis keeps pace with the
games instead of needing hours of catch-up.

Two properties matter for an unattended run:

- *It never competes with a live game.* A game in progress means lichess-bot
  has the engine spawned; the watcher waits for that to clear. CPU contention
  degrades the very games being recorded.
- *It is resumable and idempotent.* What is done is derived from the output
  file itself, so a crash, a reboot, or a second copy costs at most one
  repeated game. No state file can fall out of sync.

Per game it stores every move's centipawn loss, accuracy and seconds actually
spent (Lichess writes `%clk` into the PGN, so the clock is free), plus the
headers. Deliberately raw: ACPL, the inaccuracy/mistake/blunder ladder,
per-phase breakdowns and whether the clock went where the errors did are all
recoverable later without re-running a search.

    PYTHONPATH=. uv run --no-project python -m engine.tools.sf_watch
    ... -m engine.tools.sf_watch --once          # drain the backlog and exit
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time

from engine import pgn
from engine.board import GameState
from engine.tools.sf_review import (
    BLUNDER, DEFAULT_RECORDS, INACCURACY, MAX_CPL, MISTAKE, OUR_NAME,
    SF_HASH_MB, SF_THREADS, find_stockfish, move_accuracy, white_pov,
    win_percent,
)
from engine.uci_client import EngineClientError, UciEngineClient

# Outside the repo on purpose: generated data about a running deployment, not
# source, and it grows without bound.
DEFAULT_OUTPUT = os.path.expanduser(
    '~/.local/share/pycheckmate/game_analysis.jsonl')
DEFAULT_LOG = os.path.expanduser('~/.local/share/pycheckmate/sf_watch.log')

# When each build was first deployed, so `--since auto` cuts at the *version
# change* rather than at process start — a restart must not orphan a game that
# finished just before the last shutdown.
DEFAULT_CUTS = os.path.expanduser('~/.local/share/pycheckmate/version_cuts.json')

# 14 rather than sf_review's 16: this runs between games, where finishing
# before the next one starts matters more than the last of the precision.
# Checked against Lichess's own numbers on two games.
DEFAULT_DEPTH = 14

POLL_SECONDS = 30

# A live game means lichess-bot spawned the engine. The module path is
# specific enough not to catch this watcher or an editor.
ENGINE_PROCESS_PATTERN = 'engine.uci'

# Wait after the bot goes idle: a new game usually follows quickly, and being
# mid-search when it does is the contention this exists to avoid.
IDLE_GRACE_SECONDS = 20

CLOCK_PATTERN = re.compile(r'\[%clk\s+(\d+):(\d+):(\d+(?:\.\d+)?)\]')


def engine_version() -> str:
    """
    Identify the deployed engine build.

    Every record carries this. Without it the file silently mixes versions,
    and an average over two engines describes neither. PGNs carry no version
    marker, so it must be stamped at analysis time by a watcher started
    alongside the bot it grades.

    Returns
    -------
    str
        Short git revision, ``-dirty`` when the tree has uncommitted changes,
        ``'unknown'`` outside a checkout.
    """
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        rev = subprocess.run(['git', '-C', root, 'rev-parse', '--short', 'HEAD'],
                             capture_output=True, text=True, timeout=10, check=False)
        if rev.returncode != 0:
            return 'unknown'
        dirty = subprocess.run(['git', '-C', root, 'status', '--porcelain'],
                               capture_output=True, text=True, timeout=10, check=False)
        suffix = '-dirty' if dirty.stdout.strip() else ''
        return rev.stdout.strip() + suffix
    except (OSError, subprocess.TimeoutExpired):
        return 'unknown'


def version_cut(version: str, cuts_path: str, record: bool = True) -> float:
    """
    When this build was first deployed, recording it if new.

    `--since now` breaks across restarts: a game finishing moments before a
    `bot down` would be skipped forever. Anchoring to the *version* means a
    restart resumes exactly where it left off, while a new build still starts
    a clean set.

    Parameters
    ----------
    version : str
        Engine build label.
    cuts_path : str
        JSON file mapping version -> first-seen timestamp.
    record : bool, optional
        May an unseen version be written? False for read-only queries, which
        must not invent a deployment that never happened.

    Returns
    -------
    float
        Epoch timestamp from which games belong to this build.
    """
    cuts: dict[str, float] = {}
    if os.path.exists(cuts_path):
        try:
            with open(cuts_path, encoding='utf-8') as handle:
                cuts = json.load(handle)
        except (json.JSONDecodeError, OSError):
            cuts = {}
    if version not in cuts:
        if not record:
            # A version that was never deployed, usually because a dirty tree
            # adds a "-dirty" suffix the running watcher lacks. Fall back to
            # the most recent real cut, which is the deployment actually
            # playing. 0.0 would put every historical game in scope and leave
            # `bot down` waiting on a backlog that is not its to drain.
            return max(cuts.values()) if cuts else 0.0
        cuts[version] = time.time()
        os.makedirs(os.path.dirname(cuts_path) or '.', exist_ok=True)
        with open(cuts_path, 'w', encoding='utf-8') as handle:
            json.dump(cuts, handle, indent=2)
    return cuts[version]


def log(message: str, log_path: str) -> None:
    """
    Append one timestamped line to the log, echoing it to a terminal.

    `bot up` redirects stdout into `log_path` already, so printing
    unconditionally would record every line twice; `isatty()` is the test for
    "a human is watching".
    """
    line = f'{time.strftime("%Y-%m-%d %H:%M:%S")} {message}'
    if sys.stdout.isatty():
        print(line, flush=True)
    with open(log_path, 'a', encoding='utf-8') as handle:
        handle.write(line + '\n')


def bot_is_playing() -> bool:
    """
    Is lichess-bot in a game right now?

    A live engine subprocess is the cheapest reliable proxy for one.
    """
    try:
        found = subprocess.run(['pgrep', '-f', ENGINE_PROCESS_PATTERN],
                               capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        # Cannot tell, so assume busy: delaying analysis is harmless, running
        # it during a live game is not
        return True
    # pgrep matches this process too, so discount its pid
    pids = {line for line in found.stdout.split() if line != str(os.getpid())}
    return bool(pids)


def already_done(output_path: str) -> set[str]:
    """
    The basenames of games already analysed.

    Read from the output file rather than a side-car state file, which is what
    makes the watcher safely restartable: nothing can disagree with the data.
    """
    done: set[str] = set()
    if not os.path.exists(output_path):
        return done
    with open(output_path, encoding='utf-8') as handle:
        for line in handle:
            try:
                done.add(json.loads(line)['file'])
            except (json.JSONDecodeError, KeyError):
                continue  # a torn last line from a kill
    return done


def parse_clocks(text: str) -> list[float]:
    """Seconds remaining after each half-move, from a Lichess PGN's `%clk`."""
    return [int(h) * 3600 + int(m) * 60 + float(s)
            for h, m, s in CLOCK_PATTERN.findall(text)]


def seconds_spent(clocks: list[float], index: int, increment: float) -> float:
    """
    How long one move actually took.

    A reading is what remained *after* the move, so the time spent is the drop
    from the same player's previous reading, less the increment that was
    credited on completion.

    Parameters
    ----------
    clocks : list of float
        Per-half-move readings.
    index : int
        Half-move index.
    increment : float

    Returns
    -------
    float
        Seconds, or -1.0 when unknowable — the first two half-moves have no
        previous reading for their player.
    """
    if index < 2 or index >= len(clocks):
        return -1.0
    return max(0.0, clocks[index - 2] - clocks[index] + increment)


def analyse(path: str, engine: UciEngineClient, depth: int,
            version: str) -> dict | None:
    """
    Grade one finished game and return everything worth keeping.

    Parameters
    ----------
    path : str
        The PGN to analyse.
    engine : UciEngineClient
        A ready Stockfish client.
    depth : int
        Fixed depth per position.
    version : str
        The build that played it, stamped in so the file can never silently
        average two engines.

    Returns
    -------
    dict or None
        None when the file will not parse or the bot did not play in it.
    """
    with open(path, encoding='utf-8', errors='replace') as handle:
        text = handle.read()

    def header(name: str) -> str:
        found = re.search(rf'\[{name} "([^"]*)"', text)
        return found.group(1) if found else ''

    white, black = header('White'), header('Black')
    if OUR_NAME not in (white, black):
        return None
    ours_white = white == OUR_NAME

    try:
        _fen, sans = pgn.parse_pgn(text)
    except pgn.PgnError:
        return None

    gs = GameState()
    uci_moves: list[str] = []
    movers: list[bool] = []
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

    time_control = header('TimeControl')
    increment = 0.0
    if '+' in time_control:
        try:
            increment = float(time_control.split('+')[1])
        except ValueError:
            increment = 0.0
    clocks = parse_clocks(text)

    # Each position is evaluated once: the "after" of one move is the
    # "before" of the next
    evals: list[int] = []
    for i in range(len(uci_moves) + 1):
        _best, score, is_mate = engine.analyse(uci_moves[:i], depth)
        evals.append(white_pov(score, is_mate, i % 2 == 0))

    moves = []
    for i, by_white in enumerate(movers):
        swing = evals[i] - evals[i + 1] if by_white else evals[i + 1] - evals[i]
        loss = min(max(swing, 0), MAX_CPL)
        # Win% is from the point of view of whoever just moved
        before = win_percent(evals[i] if by_white else -evals[i])
        after = win_percent(evals[i + 1] if by_white else -evals[i + 1])
        moves.append({
            'ply': i,
            'move_number': i // 2 + 1,
            'uci': uci_moves[i],
            'ours': by_white == ours_white,
            'cpl': loss,
            'accuracy': round(move_accuracy(before, after), 2),
            'eval_before': evals[i],
            'eval_after': evals[i + 1],
            'seconds': round(seconds_spent(clocks, i, increment), 2),
        })

    ours = [m for m in moves if m['ours']]
    theirs = [m for m in moves if not m['ours']]

    def summarise(group: list[dict]) -> dict:
        if not group:
            return {}
        losses = [m['cpl'] for m in group]
        return {
            'moves': len(group),
            'acpl': round(sum(losses) / len(losses), 2),
            'accuracy': round(sum(m['accuracy'] for m in group) / len(group), 2),
            'inaccuracies': sum(1 for c in losses if INACCURACY <= c < MISTAKE),
            'mistakes': sum(1 for c in losses if MISTAKE <= c < BLUNDER),
            'blunders': sum(1 for c in losses if c >= BLUNDER),
        }

    return {
        'file': os.path.basename(path),
        'engine_version': version,
        'analysed_at': time.strftime('%Y-%m-%d %H:%M:%S'),
        'mtime': os.path.getmtime(path),
        'depth': depth,
        'site': header('Site'),
        'white': white,
        'black': black,
        'our_colour': 'w' if ours_white else 'b',
        'opponent': black if ours_white else white,
        'our_elo': header('WhiteElo' if ours_white else 'BlackElo'),
        'opponent_elo': header('BlackElo' if ours_white else 'WhiteElo'),
        'result': header('Result'),
        'time_control': time_control,
        'termination': header('Termination'),
        'opening': header('Opening'),
        'us': summarise(ours),
        'them': summarise(theirs),
        'moves': moves,
    }


def main() -> None:
    """Watch the record directory and grade finished games as they appear."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--records', default=DEFAULT_RECORDS)
    parser.add_argument('--output', default=DEFAULT_OUTPUT)
    parser.add_argument('--log', default=DEFAULT_LOG)
    parser.add_argument('--depth', type=int, default=DEFAULT_DEPTH)
    parser.add_argument('--poll', type=int, default=POLL_SECONDS)
    parser.add_argument('--once', action='store_true',
                        help='analyse the backlog and exit, ignoring the bot')
    parser.add_argument('--version', default='',
                        help='engine build label (default: current git rev)')
    parser.add_argument('--cuts', default=DEFAULT_CUTS)
    parser.add_argument('--pending', action='store_true',
                        help='print how many games still need analysing, then '
                             'exit. Used by `bot down` to tell whether it is '
                             'safe to stop without losing a record.')
    parser.add_argument('--since', default='',
                        help='ignore games older than this: "auto" (when this '
                             'engine build was first deployed -- the right '
                             'choice for a service), "now", an epoch '
                             'timestamp, or "YYYY-MM-DD HH:MM:SS". Games played '
                             'by an earlier engine must be excluded, not '
                             'averaged in with the current one.')
    args = parser.parse_args()

    version = args.version or engine_version()
    since = 0.0
    if args.since == 'auto':
        # A query must not *create* a cut. `bot down` calls --pending, and
        # registering there would stamp whatever HEAD was at shutdown as a
        # deployed version, inventing builds that never played a game.
        since = version_cut(version, args.cuts, record=not args.pending)
    elif args.since == 'now':
        since = time.time()
    elif args.since:
        try:
            since = float(args.since)
        except ValueError:
            since = time.mktime(time.strptime(args.since, '%Y-%m-%d %H:%M:%S'))

    def pending_games() -> list[str]:
        done = already_done(args.output)
        return [p for p in sorted(
                    (os.path.join(args.records, f)
                     for f in os.listdir(args.records) if f.endswith('.pgn')),
                    key=os.path.getmtime)
                if os.path.basename(p) not in done
                and os.path.getmtime(p) >= since]

    if args.pending:
        print(len(pending_games()))
        return

    os.makedirs(os.path.dirname(args.output) or '.', exist_ok=True)
    os.makedirs(os.path.dirname(args.log) or '.', exist_ok=True)

    cut = (time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(since))
           if since else 'all games')
    log(f'watching {args.records} -> {args.output} '
        f'(depth {args.depth}, version {version}, from {cut})', args.log)

    engine: UciEngineClient | None = None
    try:
        while True:
            pending = pending_games()

            if pending and (args.once or not bot_is_playing()):
                if not args.once:
                    # Let a starting game claim the CPU first
                    time.sleep(IDLE_GRACE_SECONDS)
                    if bot_is_playing():
                        continue

                if engine is None:
                    engine = UciEngineClient([find_stockfish()])
                    engine.set_option('Threads', SF_THREADS)
                    engine.set_option('Hash', SF_HASH_MB)

                path = pending[0]
                try:
                    record = analyse(path, engine, args.depth, version)
                except EngineClientError as exc:
                    # Stockfish died: drop the client so the next pass
                    # respawns it and retries this game
                    log(f'engine error on {os.path.basename(path)}: {exc}',
                        args.log)
                    engine = None
                    continue
                except Exception as exc:
                    log(f'skipping {os.path.basename(path)}: {exc!r}', args.log)
                    record = {'file': os.path.basename(path),
                              'error': repr(exc)}

                if record is None:
                    # Not our game, or unparseable. Record it so it is not
                    # retried forever.
                    record = {'file': os.path.basename(path), 'skipped': True}

                with open(args.output, 'a', encoding='utf-8') as handle:
                    handle.write(json.dumps(record) + '\n')

                summary = record.get('us') or {}
                log(f'{record["file"][:44]:<44} '
                    f'acpl {summary.get("acpl", "-")} '
                    f'acc {summary.get("accuracy", "-")} '
                    f'blunders {summary.get("blunders", "-")}', args.log)
                continue

            if args.once:
                log('backlog drained', args.log)
                break
            time.sleep(args.poll)
    except KeyboardInterrupt:
        log('stopped', args.log)
    finally:
        if engine is not None:
            engine.close()


if __name__ == '__main__':
    main()
