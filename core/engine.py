"""
The engine as a Python object: it owns the memory and runs the search.

The search goes one ply deeper at a time. That costs little, because each depth
tells the next which moves to try first, and it leaves a finished answer ready
whenever time runs out.
"""
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

from core.movegen import legal_moves
from core.position import Position, copy_position, from_fen
from core.search import AGE, INFINITY, NO_NODE_LIMIT, NODE_LIMIT, NODES, create_memory, search_root
from core.table import AGES, MATE, MATE_THRESHOLD, create_table

DEFAULT_HASH_MEGABYTES = 64
MAX_DEPTH = 100

# Consecutive depths score alike, so the search first assumes the score stays
# within this many points of the last one, and widens the window if not
ASPIRATION_WINDOW = 25
ASPIRATION_MIN_DEPTH = 5
ASPIRATION_MAX_WINDOW = 400

# On a clock, a new depth starts only within this share of the budget. It
# usually takes longer than all the depths before it.
NEW_DEPTH_SHARE = 0.5


@dataclass
class Limits:
    """
    When one search has to end, and the switch that ends it early.

    Attributes
    ----------
    depth : int
    nodes : int
        Positions to search.
    seconds : float, optional
        A fixed time, used in full.
    clock_budget : float, optional
        Seconds a game clock allows. The search may stop earlier when another
        depth would not finish, or run over it, up to `seconds`.
    root_moves : list of int, optional
        Consider only these moves.
    """

    depth: int = MAX_DEPTH
    nodes: int = NO_NODE_LIMIT
    seconds: float | None = None
    clock_budget: float | None = None
    root_moves: list[int] | None = None
    # One switch per search, so a late `stop` cannot end the next one. Compiled
    # code reads the array; Python threads wait for the event.
    stop_switch: np.ndarray = field(default_factory=lambda: np.zeros(1, dtype=np.int64))
    stop_event: threading.Event = field(default_factory=threading.Event)

    def stop(self) -> None:
        """End the search from any thread."""
        self.stop_switch[0] = 1
        self.stop_event.set()


@dataclass
class Report:
    """What the search knows after a finished depth; `line` starts with the best move."""

    depth: int
    score: int
    nodes: int
    seconds: float
    line: list[int]


class Engine:
    """
    A chess engine that keeps its memory between moves.

    Parameters
    ----------
    hash_megabytes : int
        Size of the transposition table.
    """

    def __init__(self, hash_megabytes: int = DEFAULT_HASH_MEGABYTES) -> None:
        self._table = create_table(hash_megabytes)
        self._memory = create_memory()

    def resize_table(self, hash_megabytes: int) -> None:
        """Replace the transposition table with an empty one."""
        self._table = create_table(hash_megabytes)

    def new_game(self) -> None:
        """Forget everything learned from earlier positions."""
        self._table.fill(0)
        self._memory.history.fill(0)
        self._memory.counters.fill(0)

    def warm_up(self) -> None:
        """Compile the search, so the first real move does not pay for it."""
        self.search(from_fen(), Limits(depth=2))
        self.new_game()

    def search(
        self, position: Position, limits: Limits, on_depth: Callable[[Report], None] | None = None,
    ) -> Report | None:
        """
        Find the best move.

        Parameters
        ----------
        position : Position
            Left unchanged.
        limits : Limits
        on_depth : callable, optional
            Called with a report after each finished depth.

        Returns
        -------
        Report or None
            The last finished depth, or None without legal moves. A search
            stopped before depth 1 reports its first legal move at depth 0.
        """
        started = time.perf_counter()
        position = copy_position(position)
        allowed = limits.root_moves or legal_moves(position)
        if not allowed:
            return None
        root_moves = np.array(allowed, dtype=np.int64)
        counters = self._memory.counters
        counters[NODES] = 0
        counters[NODE_LIMIT] = limits.nodes
        counters[AGE] = (counters[AGE] + 1) % AGES
        self._memory.killers.fill(0)

        report = Report(0, 0, 0, 0.0, [allowed[0]])
        timer = threading.Timer(limits.seconds, limits.stop) if limits.seconds is not None else None
        if timer:
            timer.daemon = True
            timer.start()
        try:
            for depth in range(1, min(limits.depth, MAX_DEPTH) + 1):
                score = self._search_depth(position, limits, root_moves, depth, report.score)
                if limits.stop_switch[0]:
                    break
                length = self._memory.line_length[0]
                report = Report(
                    depth, score, int(counters[NODES]), time.perf_counter() - started,
                    [int(move) for move in self._memory.line[0, :length]],
                )
                if on_depth:
                    on_depth(report)
                if limits.clock_budget is not None and _is_decided(report, len(allowed), limits.clock_budget):
                    break
        finally:
            if timer:
                timer.cancel()
        return report

    def _search_depth(
        self, position: Position, limits: Limits, root_moves: np.ndarray, depth: int, last_score: int,
    ) -> int:
        """Search one depth, widening the score window until the result fits."""
        window = ASPIRATION_WINDOW if depth >= ASPIRATION_MIN_DEPTH else INFINITY
        alpha, beta = max(last_score - window, -INFINITY), min(last_score + window, INFINITY)
        while True:
            score = int(search_root(
                position, self._table, self._memory, limits.stop_switch, root_moves, depth, alpha, beta,
            ))
            if limits.stop_switch[0] or alpha < score < beta:
                return score
            window = window * 2 if window < ASPIRATION_MAX_WINDOW else INFINITY
            if score <= alpha:
                alpha = max(score - window, -INFINITY)
            else:
                beta = min(score + window, INFINITY)


def _is_decided(report: Report, move_count: int, clock_budget: float) -> bool:
    """Tell whether more thinking would only waste the clock."""
    mate_found = abs(report.score) >= MATE_THRESHOLD and MATE - abs(report.score) <= report.depth
    return move_count == 1 or mate_found or report.seconds >= clock_budget * NEW_DEPTH_SHARE
