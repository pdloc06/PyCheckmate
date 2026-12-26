"""
UCI adapter: text commands in, moves out, for chess programs and the Lichess bot.

    uv run python -m core.uci

The search runs on its own thread, so `stop` and `isready` are answered while
it works.
"""
import sys
import threading
from dataclasses import dataclass
from itertools import pairwise

from core.engine import DEFAULT_HASH_MEGABYTES, MAX_DEPTH, Engine, Limits, Report
from core.movegen import parse_uci_move, play_uci_move
from core.position import MOVES_MADE, SIDE_TO_MOVE, START_FEN, WHITE, Position, from_fen, move_to_uci
from core.table import MATE, MATE_THRESHOLD

ENGINE_NAME = 'PyCheckmate 2.0-dev'
ENGINE_AUTHOR = 'Lucas Pham'
MAX_HASH_MEGABYTES = 1024
MAX_OVERHEAD_MS = 5000

# --- Time budget, copied from v1.0.0, where real games set the numbers ---
# The clock is divided by an estimate of the moves still to play. A constant
# divisor would leave a third of the clock unused.
EXPECTED_GAME_MOVES = 52
MIN_MOVES_TO_GO = 28

# On a low clock, surviving beats thinking. The thresholds are fractions of the
# starting clock, so they apply at the same point of the game at any speed.
LOW_CLOCK_FRACTION = 25 / 300
LOW_CLOCK_MOVES_TO_GO = 30
PANIC_CLOCK_FRACTION = 10 / 300
PANIC_CLOCK_MOVES_TO_GO = 60

DEFAULT_OVERHEAD_MS = 150  # lost per move outside the search
CLOCK_RESERVE = 1.0        # never plan to spend the last second
INCREMENT_SHARE = 0.8
MIN_MOVE_SECONDS = 0.05
MAX_MOVE_SECONDS = 20.0

# Inside the reserve even the minimum is too much: a long game without increment
# would lose on time. There a move takes only this share of what is left.
LAST_SECOND_SHARE = 1 / 100
# An increment is only added after the move, so it cannot be spent in advance
MAX_CLOCK_SHARE = 1 / 2

# A depth in progress may run over the budget, up to this factor and never
# past this share of the remaining clock
OVERRUN_FACTOR = 2.5
OVERRUN_CLOCK_SHARE = 1 / 8

# For `go` without any limit
DEFAULT_SECONDS = 5.0

GO_NUMBERS = ('depth', 'nodes', 'movetime', 'wtime', 'btime', 'winc', 'binc', 'movestogo')
GO_FLAGS = ('infinite', 'searchmoves', 'ponder')


@dataclass
class Clock:
    """One side's game clock, in seconds; `start` is what the game began with."""

    remaining: float
    increment: float
    start: float
    moves_to_go: int | None = None


def estimate_moves_to_go(clock: Clock, moves_played: int) -> int:
    """Estimate how many more moves the remaining time has to cover."""
    if clock.moves_to_go:
        return clock.moves_to_go
    estimate = max(MIN_MOVES_TO_GO, EXPECTED_GAME_MOVES - moves_played)
    if clock.remaining < PANIC_CLOCK_FRACTION * clock.start:
        return max(estimate, PANIC_CLOCK_MOVES_TO_GO)
    if clock.remaining < LOW_CLOCK_FRACTION * clock.start:
        return max(estimate, LOW_CLOCK_MOVES_TO_GO)
    return estimate


def clock_limits(clock: Clock, moves_played: int, overhead: float) -> tuple[float, float]:
    """Return the planned and the longest thinking time for one move, in seconds."""
    usable = max(0.0, clock.remaining - overhead - CLOCK_RESERVE)
    budget = usable / estimate_moves_to_go(clock, moves_played) + clock.increment * INCREMENT_SHARE
    shortest = min(MIN_MOVE_SECONDS, clock.remaining * LAST_SECOND_SHARE)
    budget = max(shortest, min(MAX_MOVE_SECONDS, clock.remaining * MAX_CLOCK_SHARE, budget))
    if not usable:
        return budget, budget
    return budget, max(budget, min(OVERRUN_FACTOR * budget, clock.remaining * OVERRUN_CLOCK_SHARE))


def read_position(arguments: list[str]) -> Position:
    """
    Build the position of a `position` command.

    Raises
    ------
    ValueError
        If the FEN or a move is invalid.
    """
    setup, moves = arguments, []
    if 'moves' in arguments:
        split = arguments.index('moves')
        setup, moves = arguments[:split], arguments[split + 1:]
    if setup == ['startpos']:
        position = from_fen(START_FEN)
    elif setup[:1] == ['fen']:
        position = from_fen(' '.join(setup[1:]))
    else:
        raise ValueError(f'unknown position: {" ".join(setup)!r}')
    for move in moves:
        play_uci_move(position, move)
    return position


def score_text(score: int) -> str:
    """Write a score the way UCI does: 'cp 35', or 'mate -2' when mated in two."""
    if abs(score) < MATE_THRESHOLD:
        return f'cp {score}'
    moves = (MATE - abs(score) + 1) // 2
    return f'mate {moves if score > 0 else -moves}'


def send(text: str) -> None:
    """Write one line at once, so lines of two threads never mix."""
    sys.stdout.write(text + '\n')
    sys.stdout.flush()


def send_report(report: Report) -> None:
    """Print the `info` line of a finished depth."""
    speed = int(report.nodes / report.seconds) if report.seconds else 0
    line = ' '.join(move_to_uci(move) for move in report.line)
    send(
        f'info depth {report.depth} score {score_text(report.score)} nodes {report.nodes} '
        f'nps {speed} time {int(report.seconds * 1000)} pv {line}'
    )


class UciSession:
    """The state of one conversation: the position, the options and the running search."""

    def __init__(self) -> None:
        self.engine = Engine()
        # None after a rejected `position`: a move for the previous one could be illegal
        self.position: Position | None = from_fen()
        self.overhead = DEFAULT_OVERHEAD_MS / 1000
        self.starting_clock: float | None = None
        self.is_warm = False
        self.limits = Limits()
        self.search_thread: threading.Thread | None = None

    def handle(self, line: str) -> bool:
        """Run one command; return False when the conversation is over."""
        command, *arguments = line.split() or ['']
        if command == 'uci':
            send(f'id name {ENGINE_NAME}\nid author {ENGINE_AUTHOR}')
            send(f'option name Hash type spin default {DEFAULT_HASH_MEGABYTES} min 1 max {MAX_HASH_MEGABYTES}')
            send(f'option name Move Overhead type spin default {DEFAULT_OVERHEAD_MS} min 0 max {MAX_OVERHEAD_MS}')
            send('uciok')
        elif command == 'isready':
            self.warm_up()
            send('readyok')
        elif command in ('stop', 'quit'):
            self.stop_search()
            return command != 'quit'
        elif command in ('ucinewgame', 'position', 'setoption', 'go'):
            self.stop_search()
            try:
                self.change_state(command, arguments)
            except ValueError as error:
                send(f'info string {error}')
                if command == 'position':
                    self.position = None
                elif command == 'go':
                    send('bestmove 0000')
        return True

    def change_state(self, command: str, arguments: list[str]) -> None:
        """Run a command that needs the engine to be idle."""
        if command == 'ucinewgame':
            self.engine.new_game()
            self.position = from_fen()
            self.starting_clock = None
        elif command == 'position':
            self.position = read_position(arguments)
        elif command == 'setoption':
            self.set_option(arguments)
        else:
            self.start_search(arguments)

    def warm_up(self) -> None:
        """Compile the engine once, before the first search."""
        if not self.is_warm:
            self.engine.warm_up()
            self.is_warm = True

    def set_option(self, arguments: list[str]) -> None:
        """Apply `setoption name <name> value <number>`."""
        name, _, value = ' '.join(arguments).removeprefix('name ').partition(' value ')
        if name.lower() == 'hash':
            self.engine.resize_table(max(1, min(MAX_HASH_MEGABYTES, int(value))))
        elif name.lower() == 'move overhead':
            self.overhead = max(0, min(MAX_OVERHEAD_MS, int(value))) / 1000
        else:
            raise ValueError(f'unknown option: {name!r}')

    def read_limits(self, position: Position, arguments: list[str]) -> Limits:
        """Turn the arguments of `go` into search limits."""
        numbers = {
            name: int(value) for name, value in pairwise(arguments) if name in GO_NUMBERS
        }
        limits = Limits(depth=max(1, numbers.get('depth', MAX_DEPTH)))
        if 'nodes' in numbers:
            limits.nodes = max(1, numbers['nodes'])
        if 'searchmoves' in arguments:
            limits.root_moves = []
            for text in arguments[arguments.index('searchmoves') + 1:]:
                if text in GO_NUMBERS or text in GO_FLAGS:
                    break
                limits.root_moves.append(parse_uci_move(position, text))

        side = 'w' if position.state[SIDE_TO_MOVE] == WHITE else 'b'
        if 'infinite' in arguments:
            return limits
        if 'movetime' in numbers:
            limits.seconds = max(numbers['movetime'] / 1000, MIN_MOVE_SECONDS)
        elif side + 'time' in numbers:
            remaining = numbers[side + 'time'] / 1000
            self.starting_clock = self.starting_clock or remaining
            clock = Clock(
                remaining, numbers.get(side + 'inc', 0) / 1000, self.starting_clock, numbers.get('movestogo'),
            )
            moves_played = int(position.state[MOVES_MADE]) // 2
            limits.clock_budget, limits.seconds = clock_limits(clock, moves_played, self.overhead)
        elif 'depth' not in numbers and 'nodes' not in numbers:
            limits.seconds = DEFAULT_SECONDS
        return limits

    def start_search(self, arguments: list[str]) -> None:
        """Search on another thread, which prints `bestmove` when done."""
        if self.position is None:
            raise ValueError('no valid position to search')
        self.warm_up()
        self.limits = self.read_limits(self.position, arguments)
        self.search_thread = threading.Thread(
            target=self.run_search, args=(self.position, self.limits, 'infinite' in arguments), daemon=True,
        )
        self.search_thread.start()

    def run_search(self, position: Position, limits: Limits, infinite: bool) -> None:
        """Search and print the result; an infinite search holds it until `stop`."""
        report = self.engine.search(position, limits, send_report)
        if infinite:
            limits.stop_event.wait()
        send(f'bestmove {move_to_uci(report.line[0]) if report else "0000"}')

    def stop_search(self) -> None:
        """End a running search and wait until it has printed its move."""
        if self.search_thread:
            self.limits.stop()
            self.search_thread.join()
            self.search_thread = None


def main() -> None:
    """Answer commands from standard input until `quit` or the end of the input."""
    session = UciSession()
    for line in sys.stdin:
        if not session.handle(line):
            return
    session.stop_search()


if __name__ == '__main__':
    main()
