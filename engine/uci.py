"""
UCI adapter: lets the engine talk to any UCI host — chess GUIs, and the
`lichess-bot` bridge that connects UCI engines to the Lichess Bot API.

Run it from the project root, or point a GUI at it:

    python -m engine.uci

Commands: `uci`, `isready`, `ucinewgame`,
`position startpos|fen <fen> [moves <uci>...]`,
`go [depth N] [movetime MS] [wtime MS btime MS winc MS binc MS]`, `quit`.
"""
import random
import sys

from engine.board import GameState, Move
from engine.book import book_move
from engine.eval import CHECKMATE_SCORE, MATE_THRESHOLD
from engine.movegen import MoveTuple, generate_legal
from engine.search import find_best_move
from engine.tt import TTable

ENGINE_NAME = 'PyCheckmate'
ENGINE_AUTHOR = 'Lucas Pham'

# Search defaults when the host gives no explicit limits
DEFAULT_DEPTH = 5
DEFAULT_MOVETIME = 5.0  # seconds

# Clock-aware time management. When the host sends clock fields instead of
# explicit limits, the adapter budgets a slice of the remaining time for one
# move and lets the timer, not the depth, end the search.
#
# The divisor is an *estimate of the moves still to play*, not a constant. A
# constant decays geometrically, so the clock is never actually spent: under
# `remaining / 30` the bot finished sixty-move games with 28-48% of its clock
# unused, blundering where more thought was available and not taken.
#
# Both numbers below come from graded games rather than guesses.
# EXPECTED_GAME_MOVES is set past a typical game to stay generous through the
# middlegame, where the error rate is highest. MIN_MOVES_TO_GO is the floor
# from move 34 on, answering "given the game has lasted this long, how many of
# this side's moves remain?" — an answer strikingly flat across 101 games,
# median 21-28 whether asked at move 34 or move 95.
#
# A bigger floor looks like it should starve the endgame and does the
# opposite: spending 1/28 instead of 1/18 leaves 34% of the clock alive after
# 30 moves where the smaller floor left 18%, and the surviving clock more than
# repays the thinner slice.
EXPECTED_GAME_MOVES = 52  # this side's moves; real games ran 26-67, mean 45
MIN_MOVES_TO_GO = 28      # floor on the estimate once the game runs long

# Two emergency tiers. Spending harder mid-game drains the clock faster, and
# without a brake a marathon game would flag; these restore the survival a
# constant divisor gave. They engage only on a genuinely low clock, since a
# high threshold starts hoarding right inside the band where errors happen.
#
# They are *fractions of the starting clock*, not absolute seconds, and that
# is load-bearing. As absolutes they sit at a fixed point on the wall clock
# but a moving point in the game — engaging around move 60 of a 5+0 game but
# move 39 of a 90-second test game — so a scaled test clock measures different
# code paths than the ones that ship (docs/BUILD_LOG.md, "The clock-fidelity trap").
LOW_CLOCK_FRACTION = 25.0 / 300.0
LOW_CLOCK_MOVES_TO_GO = 30
PANIC_CLOCK_FRACTION = 10.0 / 300.0
PANIC_CLOCK_MOVES_TO_GO = 60

# For callers that cannot know the starting clock (the GUI, tests, self-play),
# so they get the tuned 5+0 thresholds instead of guessing.
REFERENCE_CLOCK_SECONDS = 300.0

# Time the engine never gets to use: network round-trip, the bridge, process
# scheduling. Budgeting the full clock loses games on time that were never
# lost on the board, so this comes off the top.
MOVE_OVERHEAD = 0.15     # seconds per move lost outside the search
CLOCK_RESERVE = 1.0      # never plan to spend the last second

INCREMENT_WEIGHT = 0.8   # plus most of the increment (keep a safety margin)
MIN_MOVE_TIME = 0.05     # seconds — always think at least a tick
MAX_MOVE_TIME = 20.0     # seconds — cap so long clocks aren't drained early

# Panic ceiling on the clock path: a collapsing score may buy up to
# PANIC_HARD_FACTOR times the budget, but never more than
# 1/PANIC_CLOCK_DIVISOR of what is left, so a run of panics cannot flag the
# game. Explicit `movetime`/`depth` are promises to the host: no extension.
PANIC_HARD_FACTOR = 2.5
PANIC_CLOCK_DIVISOR = 8
CLOCK_MAX_DEPTH = 64     # effectively unlimited: the clock is the real cap

# Shared by every `go` of a game so each search starts warm, cleared on
# `ucinewgame`. Zobrist keys are absolute, so entries stay valid as the game
# advances.
transposition_table: TTable = {}

# Unseeded, so each engine process opens differently and a repeat opponent
# cannot memorise the lines.
_book_rng = random.Random()

# Learned from the first `go` carrying clock fields, cleared by `ucinewgame`
_initial_clock_s: float | None = None
# Safety valve for long games: an entry is ~100 bytes, so this caps the table
# at a few hundred MB before it is rebuilt.
TT_MAX_ENTRIES = 2_000_000


def apply_uci_move(gs: GameState, uci_str: str) -> bool:
    """
    Apply a UCI move like 'e2e4' or 'e7e8q' to the game state.

    Returns
    -------
    bool
        False when no legal move matched.
    """
    for move in generate_legal(gs):
        if move.get_uci_notation() == uci_str:
            gs.make_move(move, annotate=False)
            return True
    return False


def build_position(tokens: list[str]) -> GameState:
    """
    Build a GameState from the arguments of a UCI `position` command.

    Parameters
    ----------
    tokens : list of str
        Arguments after 'position': `['startpos', 'moves', 'e2e4', ...]` or
        `['fen', <6 fields>, 'moves', ...]`.

    Raises
    ------
    ValueError
        Unknown mode, bad FEN, or an illegal move.
    """
    if not tokens:
        raise ValueError('position: missing arguments')

    if tokens[0] == 'startpos':
        gs = GameState()
        move_tokens = tokens[2:] if len(tokens) > 1 and tokens[1] == 'moves' else []
    elif tokens[0] == 'fen':
        # Six space-separated fields, optionally followed by 'moves'
        if 'moves' in tokens:
            moves_at = tokens.index('moves')
            fen = ' '.join(tokens[1:moves_at])
            move_tokens = tokens[moves_at + 1:]
        else:
            fen = ' '.join(tokens[1:])
            move_tokens = []
        gs = GameState.from_fen(fen)
    else:
        raise ValueError(f'position: unknown mode {tokens[0]!r}')

    for uci_move in move_tokens:
        if not apply_uci_move(gs, uci_move):
            raise ValueError(f'position: illegal move {uci_move!r}')
    return gs


def moves_to_go(remaining_s: float, moves_played: int,
                initial_clock_s: float = REFERENCE_CLOCK_SECONDS) -> int:
    """
    Estimate how many moves this side still has to play.

    Counts down from `EXPECTED_GAME_MOVES`, so the budget stays generous
    through the middlegame instead of shrinking from move one, and floors at
    `MIN_MOVES_TO_GO` once the game outlasts that. A genuinely low clock
    overrides both — surviving beats thinking.

    Parameters
    ----------
    remaining_s : float
        Seconds left on this side's clock.
    moves_played : int
        Moves this side has already played.
    initial_clock_s : float, optional
        What the clock started at. The emergency tiers are fractions of it, so
        they engage at the same *point in the game* at any time control.

    Returns
    -------
    int
        Divisor for the remaining clock: bigger means spend less now.
    """
    estimate = max(MIN_MOVES_TO_GO, EXPECTED_GAME_MOVES - moves_played)
    if remaining_s < PANIC_CLOCK_FRACTION * initial_clock_s:
        return max(estimate, PANIC_CLOCK_MOVES_TO_GO)
    if remaining_s < LOW_CLOCK_FRACTION * initial_clock_s:
        return max(estimate, LOW_CLOCK_MOVES_TO_GO)
    return estimate


def clock_move_budget(remaining_ms: int, increment_ms: int,
                      moves_played: int = 0,
                      initial_clock_s: float = REFERENCE_CLOCK_SECONDS) -> float:
    """
    The thinking-time budget for one move, from the game clock.

    The remaining clock over `moves_to_go`, plus most of the increment, which
    is free time that comes back every move. `MOVE_OVERHEAD` and
    `CLOCK_RESERVE` come off the top first — neither is time the search can
    use, and budgeting them away is what stops the engine losing on time in a
    position it was winning on the board.

    Parameters
    ----------
    remaining_ms : int
        Milliseconds on the side-to-move's clock.
    increment_ms : int
        Milliseconds added after each move.
    moves_played : int, optional
        Moves this side has played, to age the estimate.
    initial_clock_s : float, optional
        See `moves_to_go`.

    Returns
    -------
    float
        Seconds, clamped to [MIN_MOVE_TIME, MAX_MOVE_TIME].
    """
    remaining_s = remaining_ms / 1000.0
    usable = max(0.0, remaining_s - MOVE_OVERHEAD - CLOCK_RESERVE)
    budget = (usable / moves_to_go(remaining_s, moves_played, initial_clock_s)
              + increment_ms / 1000.0 * INCREMENT_WEIGHT)
    return max(MIN_MOVE_TIME, min(MAX_MOVE_TIME, budget))


def parse_go_limits(tokens: list[str], white_to_move: bool,
                    moves_played: int = 0,
                    initial_clock_s: float = REFERENCE_CLOCK_SECONDS
                    ) -> tuple[int, float, float]:
    """
    Derive search limits from `go` arguments.

    Explicit limits win: `depth N` fixes the depth, `movetime MS` the time.
    Otherwise clock fields (which Lichess sends on every `go`) become a
    per-move budget, with the depth left effectively unlimited so the timer
    ends the search. With nothing at all, the defaults apply.

    Parameters
    ----------
    tokens : list of str
        Arguments after 'go'.
    white_to_move : bool
        Whose clock applies: wtime/winc or btime/binc.

    Returns
    -------
    tuple of (int, float, float)
        `(max_depth, time_limit, hard_limit)` for `find_best_move`.
        `hard_limit` exceeds `time_limit` only on the clock path, where it
        funds the panic extension.
    """
    values: dict[str, int] = {}
    for i, token in enumerate(tokens):
        if token in ('depth', 'movetime', 'wtime', 'btime', 'winc', 'binc') \
                and i + 1 < len(tokens):
            values[token] = int(tokens[i + 1])

    depth = values.get('depth')
    movetime = values['movetime'] / 1000.0 if 'movetime' in values else None
    hard = None

    remaining = values.get('wtime' if white_to_move else 'btime')
    if movetime is None and remaining is not None:
        increment = values.get('winc' if white_to_move else 'binc', 0)
        movetime = clock_move_budget(remaining, increment, moves_played,
                                     initial_clock_s)
        # Fund the panic extension without endangering the clock
        hard = max(movetime, min(PANIC_HARD_FACTOR * movetime,
                                 remaining / 1000.0 / PANIC_CLOCK_DIVISOR))

    # Any explicit time budget means the timer is the intended stopping rule,
    # so the depth must not cap it first. Restricting this to the clock path
    # left `go movetime 4000` returning after ~450ms of its 4s, which made
    # every movetime-driven test measure a depth-capped engine.
    if depth is None and movetime is not None:
        depth = CLOCK_MAX_DEPTH

    movetime = movetime if movetime is not None else DEFAULT_MOVETIME
    return (depth if depth is not None else DEFAULT_DEPTH,
            movetime,
            hard if hard is not None else movetime)


def note_initial_clock(tokens: list[str], white_to_move: bool) -> float:
    """
    Remember and return the clock this game started with.

    UCI never states the time control; every `go` reports only what is left.
    So the starting clock is taken from the first `go` that carries clock
    fields, and `ucinewgame` clears it.

    Returns
    -------
    float
        Seconds, or `REFERENCE_CLOCK_SECONDS` for a `movetime`/`depth` search
        that carries no clock at all.

    Notes
    -----
    A process restarted mid-game first sees a partly-spent clock and scales
    the tiers to that, which engages them earlier — the safe direction.
    """
    global _initial_clock_s
    if _initial_clock_s is None:
        key = 'wtime' if white_to_move else 'btime'
        for i, token in enumerate(tokens):
            if token == key and i + 1 < len(tokens):
                _initial_clock_s = int(tokens[i + 1]) / 1000.0
                break
    return (_initial_clock_s if _initial_clock_s is not None
            else REFERENCE_CLOCK_SECONDS)


def report_iteration(depth: int, score: int, nodes: int, elapsed: float,
                     move: MoveTuple,
                     board: list[list[int]]) -> None:
    """
    Print one UCI `info` line for a completed iteration.

    Without these the engine is a black box: no evaluation on Lichess, and no
    way to tell from a real game what depth it reached or how the clock went.
    Re-analysing the finished PGN cannot recover what it actually thought.

    Parameters
    ----------
    depth : int
        The iteration just completed.
    score : int
        Centipawns from the side to move's view — already the perspective UCI
        wants.
    nodes : int
        Nodes searched this move so far.
    elapsed : float
        Seconds spent this move so far.
    move : MoveTuple
        This iteration's best move.
    board : list of list of int
        Root board, to render the move in UCI notation.
    """
    if abs(score) >= MATE_THRESHOLD:
        # UCI reports mate in moves, signed for the side to move; the search
        # stores plies from the root inside the score.
        plies = CHECKMATE_SCORE - abs(score)
        moves_to_mate = (plies + 1) // 2
        report = f'mate {moves_to_mate if score > 0 else -moves_to_mate}'
    else:
        report = f'cp {score}'

    best_uci = Move.from_ai_tuple(move, board).get_uci_notation()
    nps = int(nodes / elapsed) if elapsed > 0 else 0
    print(f'info depth {depth} score {report} nodes {nodes} nps {nps} '
          f'time {int(elapsed * 1000)} pv {best_uci}')
    sys.stdout.flush()


def handle_go(gs: GameState, tokens: list[str]) -> str:
    """
    Execute a UCI `go` and return the chosen move in UCI notation.

    Parameters
    ----------
    gs : GameState
        The position to search.
    tokens : list of str
        Arguments after 'go'; see `parse_go_limits`.

    Returns
    -------
    str
        UCI notation, or '0000' when there is no legal move.
    """
    if len(transposition_table) > TT_MAX_ENTRIES:
        transposition_table.clear()

    # In known theory, play the book move instantly instead of searching —
    # but only if it is legal here, since a stale book must never make us
    # forfeit on an illegal `bestmove`.
    booked = book_move(gs.zobrist_key, _book_rng)
    if booked is not None and any(m.get_uci_notation() == booked
                                  for m in generate_legal(gs)):
        print(f'info string book {booked}')
        return booked

    # Each side has played half the plies in the log, which ages the estimate
    depth, movetime, hard = parse_go_limits(tokens, gs.white_to_move,
                                            len(gs.move_log) // 2,
                                            note_initial_clock(tokens,
                                                               gs.white_to_move))
    board = gs.board
    best = find_best_move(
        gs, max_depth=depth, time_limit=movetime, tt=transposition_table,
        hard_limit=hard,
        on_iteration=lambda d, s, n, t, m: report_iteration(d, s, n, t, m, board))
    if best is None:
        return '0000'  # UCI null move: nothing legal

    return Move.from_ai_tuple(best, gs.board).get_uci_notation()


def main() -> None:
    """Read commands from stdin and answer on stdout until `quit`."""
    # None after a rejected `position`: searching the previous position
    # instead could answer with a move that is illegal in the real one.
    gs: GameState | None = GameState()

    for line in sys.stdin:
        parts = line.strip().split()
        if not parts:
            continue
        command, args = parts[0], parts[1:]

        if command == 'uci':
            print(f'id name {ENGINE_NAME}')
            print(f'id author {ENGINE_AUTHOR}')
            print('uciok')

        elif command == 'isready':
            print('readyok')

        elif command == 'ucinewgame':
            gs = GameState()
            # New positions, so drop the table; possibly a new time control,
            # so re-learn the clock.
            transposition_table.clear()
            global _initial_clock_s
            _initial_clock_s = None

        elif command == 'position':
            try:
                gs = build_position(args)
            # A malformed FEN fails as KeyError/IndexError inside from_fen
            except (ValueError, KeyError, IndexError) as exc:
                gs = None
                print(f'info string {exc}')

        elif command == 'go':
            best_uci = handle_go(gs, args) if gs is not None else '0000'
            print(f'bestmove {best_uci}')

        elif command == 'quit':
            break

        sys.stdout.flush()


if __name__ == '__main__':
    main()
