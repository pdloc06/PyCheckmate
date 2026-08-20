"""
The search: iterative-deepening negamax with alpha-beta, and the clock that
decides when to stop.

Entry points are `find_best_move()` (returns a move) and `search_position()`
(returns a move and its score, which the analysis screen needs). Both work in
the 5-tuple move format; conversion to `Move` happens in the caller.

What a node meets, in order: transposition probe, null-move pruning, reverse
futility and futility pruning, late move reductions, check extension, then
quiescence at the leaves. Ordering is MVV-LVA plus killers and history, with
static exchange evaluation deciding whether a capture is worth searching.

Two draw rules live here rather than in the evaluation, because both depend on
the *history* of the game and `eval._EVAL_CACHE` is keyed on the position
alone: repetition, through `SearchInfo.rep_counts`, and the 50-move clock,
through `_fade_toward_draw()` and a hard cut at `HALFMOVE_DRAW_LIMIT`.

`_root_rng` shuffles equal-scored root moves so the engine does not play the
same game twice. `engine.tools.bench` seeds it deliberately: the shuffle
changes how much the search prunes, so node counts only reproduce when it is
pinned.
"""
import math
import random
import time
from collections import defaultdict
from collections.abc import Callable

from engine.board import (
    AI_PROMO_TYPE, BISHOP, BN, BP, EMPTY, GameState, KING, PIECE_TYPE,
    QUEEN, ROOK, WB, WN, WP, WQ, WR,
)
from engine.eval import (
    CHECKMATE_SCORE, DRAW_SCORE, MATE_THRESHOLD, PIECE_VALUES,
    _has_major_material, _rays_from, evaluate,
)
from engine.movegen import MoveTuple, generate_legal
from engine.tt import TT_EXACT, TT_LOWER, TT_UPPER, TTable

# --- The 50-move rule, as the search sees it ----------------------------
# 100 half-moves without a pawn move or capture is a draw. A hard cut at 100
# comes far too late for the search to steer: at depth 6 it first notices the
# rule at clock 94. So the static evaluation is also *faded toward a draw* as
# the clock climbs, which makes a progress move visibly better than another
# shuffle many moves earlier. The fade starts late on purpose — a 30-move
# maneuvering phase is ordinary middlegame play, not a failure to progress.
HALFMOVE_DRAW_LIMIT = 100
HALFMOVE_FADE_START = 40  # below this the clock has no effect at all

# Null-move pruning depth reduction
NULL_MOVE_REDUCTION = 2

# Futility margins. Both prunes trust the static eval near the leaves, where
# a search this shallow could not recover a big material swing anyway:
# - Reverse futility: already comfortably above beta, so the opponent will
#   never allow this line. Fail high now instead of searching it.
# - Frontier futility: far below alpha, so a quiet move cannot close the gap
#   in the depth left. Skip it; captures and checks still get searched.
# Margins grow with depth, since deeper subtrees swing more.
RFP_MAX_DEPTH = 3
RFP_MARGIN = 120                  # per remaining ply
FUTILITY_MAX_DEPTH = 2
FUTILITY_MARGIN = (0, 150, 300)   # indexed by remaining depth

# Delta pruning: skip a capture when winning the victim outright, plus this
# cushion for positional swing, still cannot reach alpha.
DELTA_MARGIN = 200

HISTORY_EXEMPT_SCORE = 64         # history score that buys a shallower reduction

# Late move reductions: quiet moves ordered past the first few are scouted
# shallower, and re-searched at full depth only if the scout beats alpha.
# The reduction is log-scaled — ln(depth)·ln(index)/2.25 plies, the shape most
# strong engines converge on — because the deeper the node and the later the
# move, the less the ordering believes in it. A move with a proven history
# record is reduced one ply less.
LMR_MIN_DEPTH = 3
LMR_MIN_MOVE_INDEX = 3
LMR_TABLE: tuple[tuple[int, ...], ...] = tuple(
    tuple(
        int(0.75 + math.log(d) * math.log(m) / 2.25) if d and m else 0
        for m in range(64)
    )
    for d in range(64)
)

# How much of the budget may be spent and still allow another iteration to
# start. The gate sits just short of the full budget because an aborted
# iteration is not wasted: `_search_root` orders root moves best-first and
# keeps what a partial pass proved, so it either confirms the old best or
# replaces it with something better one ply deeper.
#
# A cautious gate is the intuitive choice — an iteration costs 3-5x the one
# before it — and it is measurably wrong: at 0.45 the search left a third of
# its clock unused.
SOFT_STOP_FRACTION = 0.9

# Panic extension: an iteration whose score falls this far below the previous
# one has just "seen" something bad — the moment a fixed budget is most likely
# to lock in a blunder. The soft gate then opens to the full budget and the
# abort moves out to the caller's hard limit, so the search can finish
# discovering what it started to see.
#
# Binary rather than a continuous response, because it measures better: scored
# on how much longer the engine thinks on positions it blundered than on ones
# it played well, this rule reaches 1.34x where continuous variants reached
# 1.11x-1.36x, i.e. no better than doing nothing.
PANIC_SCORE_DROP = 60

# Best-move stability: give back part of the gate when successive iterations
# keep returning the same root move. A settled search has nothing left to
# find, and the second handed back goes to the endgame instead — the phase
# holding 47% of this engine's blunders.
#
# The gate slides down one step per stable iteration, 0.9 -> 0.5, floored at
# half the budget. Measured on a 3s budget it hands back 28 points of clock in
# quiet positions and 5 in sharp ones, which is exactly the intent. A panic
# overrides it: score collapse means unsettled however still the root looks.
STABILITY_GATE_STEP = 0.1
STABILITY_MAX_STEPS = 4
# Shallow iterations agree too easily for their agreement to mean anything.
STABILITY_MIN_DEPTH = 4

# Aspiration windows: from this depth on, search a narrow window around the
# previous score instead of the full one, so alpha-beta prunes far more. A
# fail-high or fail-low doubles the window and re-searches, falling back to a
# full window past MAX.
ASPIRATION_MIN_DEPTH = 3
ASPIRATION_DELTA = 50
ASPIRATION_MAX = 1000

# Static exchange evaluation. The king's notional value is huge so the swap
# never "wins" by recapturing into a defended square, which would be illegal.
_SEE_KING_VALUE = 10_000
_SEE_DIAGONALS = ((-1, -1), (-1, 1), (1, -1), (1, 1))
_SEE_ORTHOGONALS = ((-1, 0), (1, 0), (0, -1), (0, 1))
_SEE_KNIGHT_HOPS = (
    (-2, -1), (-2, 1), (-1, -2), (-1, 2),
    (1, -2), (1, 2), (2, -1), (2, 1),
)

# Precomputed rays, as in `_MOBILITY_RAYS`: the attacker scan walks these for
# every exchange it evaluates. `_least_valuable_attacker` never needs the
# direction it walked, only what it found, so it iterates the rays directly.
_SEE_DIAGONAL_RAYS: tuple[tuple[tuple[tuple[tuple[int, int], ...], ...], ...], ...] = tuple(
    tuple(_rays_from(row, col, _SEE_DIAGONALS) for col in range(8))
    for row in range(8)
)
_SEE_ORTHOGONAL_RAYS: tuple[tuple[tuple[tuple[tuple[int, int], ...], ...], ...], ...] = tuple(
    tuple(_rays_from(row, col, _SEE_ORTHOGONALS) for col in range(8))
    for row in range(8)
)

_root_rng = random.Random()

# Stamped onto every TT entry so a game-long table can tell this search's
# entries from stale ones. Bumped once per `search_position` call.
_search_generation = 0

# Nodes visited by the last `search_position` call. Published because the node
# count is perfectly deterministic given the same position, depth and root
# order — which makes it the yardstick for changes meant to be score-neutral
# (`engine.tools.bench`). An Elo match needs hundreds of games to resolve 35
# Elo; a node count resolves 1% in one run.
last_search_nodes = 0


class SearchTimeout(Exception):
    """Raised internally when the soft time limit expires mid-search."""


class SearchInfo:
    """
    Mutable per-search bookkeeping, shared across the recursion.

    Attributes
    ----------
    start_time : float
        Monotonic timestamp when the search began.
    time_limit : float
        Soft limit in seconds; the current iteration aborts when it is hit.
    nodes : int
        Nodes visited, for statistics and time-check pacing.
    tt : TTable
        Transposition table. Built fresh per search unless the caller passes
        one in — the UCI adapter reuses a single table for a whole game, so
        each move starts warm.
    generation : int
        This search's stamp on entries it writes, so replacement can evict
        leftovers from earlier moves.
    killers : list of list of MoveTuple
        Two quiet beta-cutoff moves per ply.
    history : dict of tuple to int
        History-heuristic scores for quiet move ordering.
    rep_counts : dict of int, int
        Zobrist key counts along the game history and the search path.
    aborted : bool
        Set when the clock cut an iteration short. The root keeps what it had
        already proved, so callers read this flag rather than catch an
        exception to tell "finished" from "ran out".
    """

    def __init__(self, time_limit: float, rep_counts: dict[int, int],
                 tt: TTable | None = None, generation: int = 0) -> None:
        self.start_time: float = time.perf_counter()
        self.time_limit: float = time_limit
        self.nodes: int = 0
        self.tt: TTable = {} if tt is None else tt
        self.generation: int = generation
        self.killers: list[list[MoveTuple]] = [[] for _ in range(64)]
        # defaultdict so increments are a plain `d[k] += ...` on a path that
        # runs at nearly every node. Reads stay `.get()`: indexing a
        # defaultdict would insert a spurious zero entry.
        self.history: dict[tuple[int, int, int, int], int] = defaultdict(int)
        self.rep_counts: dict[int, int] = rep_counts
        self.aborted: bool = False

    def check_time(self) -> None:
        """Raise SearchTimeout if the soft time limit has expired."""
        # Sampling the clock costs a syscall, so it happens every N nodes —
        # which lets the search overrun by however long N nodes take. That
        # error is near-constant in time: negligible against a 5s budget,
        # large against the 0.05s one a nearly-flagged clock gives. 512 costs
        # 0.6% on the benchmark and leaves the node count identical.
        if self.nodes % 512 == 0:
            if time.perf_counter() - self.start_time > self.time_limit:
                raise SearchTimeout


def find_best_move(
    gs: GameState,
    valid_moves: list[MoveTuple] | None = None,
    max_depth: int = 4,
    time_limit: float = 5.0,
    tt: TTable | None = None,
    hard_limit: float | None = None,
    on_iteration: Callable[[int, int, int, float, MoveTuple], None] | None = None,
) -> MoveTuple | None:
    """
    The AI entry point: search the position and return the best move.

    Iterative deepening from depth 1 to `max_depth`, keeping the best move of
    the last completed iteration if the clock interrupts a deeper one. `gs` is
    mutated during the search and fully restored before returning.

    Parameters
    ----------
    gs : GameState
        The position to search.
    valid_moves : list of MoveTuple, optional
        Root moves. Generated on demand when omitted.
    max_depth : int, optional
        Maximum depth. Default 4.
    time_limit : float, optional
        Soft limit in seconds. Default 5.0.
    tt : TTable, optional
        A table to reuse and fill; passing the same dict all game lets each
        search start from the last one's results.
    hard_limit : float, optional
        Ceiling for the panic extension; see `search_position`.
    on_iteration : callable, optional
        Progress callback; see `search_position`.

    Returns
    -------
    MoveTuple or None
        None when the position has no legal moves.
    """
    return search_position(gs, valid_moves, max_depth, time_limit, tt,
                           hard_limit, on_iteration)[0]


def search_position(
    gs: GameState,
    valid_moves: list[MoveTuple] | None = None,
    max_depth: int = 4,
    time_limit: float = 5.0,
    tt: TTable | None = None,
    hard_limit: float | None = None,
    on_iteration: Callable[[int, int, int, float, MoveTuple], None] | None = None,
) -> tuple[MoveTuple | None, int]:
    """
    Search the position and return the best move *and* its score.

    The same search as `find_best_move`, plus the score of the last completed
    iteration — what the game review needs for the eval bar and move grades.

    Parameters
    ----------
    gs : GameState
        The position to search.
    valid_moves : list of MoveTuple, optional
        Root moves. A *subset* of the legal moves restricts the search to
        them, which the review uses to score the second-best alternative.
    max_depth : int, optional
        Maximum depth. Default 4.
    time_limit : float, optional
        Soft limit in seconds. Default 5.0.
    tt : TTable, optional
        A table to reuse and fill across searches.
    hard_limit : float, optional
        Ceiling for the panic extension: when a score collapses (see
        PANIC_SCORE_DROP) the search may run past the soft limit up to here.
        Omitted or not above `time_limit`, there is no extension.
    on_iteration : callable, optional
        Called after each completed iteration with ``(depth, score, nodes,
        elapsed, best_move)``. This is how the UCI adapter emits `info` lines:
        the search must never print, since it also runs inside the GUI where
        stdout is not a protocol channel.

    Returns
    -------
    tuple of (MoveTuple or None, int)
        The move and its centipawn score from the side to move's view. With no
        legal moves, None and a mate or draw score.
    """
    if valid_moves is None:
        valid_moves = generate_legal(gs, for_ai=True)
    if not valid_moves:
        # Terminal: mated or stalemated. Mirrors _negamax at ply 0.
        return None, (-CHECKMATE_SCORE if gs.in_check else DRAW_SCORE)

    # Seed repetition from the real game history, so the engine can aim for
    # or avoid a threefold it is actually close to
    rep_counts: dict[int, int] = defaultdict(int)
    for key in getattr(gs, 'zobrist_history', [gs.zobrist_key]):
        rep_counts[key] += 1

    global _search_generation
    _search_generation += 1
    # The abort limit starts at the soft budget; only a panic moves it out
    hard = hard_limit if hard_limit is not None and hard_limit > time_limit else time_limit
    info = SearchInfo(time_limit, rep_counts, tt, _search_generation)

    # Shuffle so equal-scoring moves vary between games
    root_moves = list(valid_moves)
    _root_rng.shuffle(root_moves)

    # A forced move needs no thought: one cheap iteration for the review's
    # score, then bank the budget for a move where thinking can change
    # something.
    if len(root_moves) == 1:
        max_depth = 1

    best_move: MoveTuple | None = root_moves[0]
    best_score = -CHECKMATE_SCORE
    prev_score: int | None = None
    panic = False
    stable_iterations = 0

    for depth in range(1, max_depth + 1):
        # Soft stop: never abandon depth 1 (a move must exist), but do not
        # start an iteration the budget cannot finish. A panic opens the gate,
        # a settled root move narrows it. The in-search abort is the backstop.
        gate = soft_stop_gate(time_limit, stable_iterations, panic)
        if depth > 1 and time.perf_counter() - info.start_time > gate:
            break
        try:
            score, move = _aspiration_search(gs, root_moves, depth, info, best_score)
        except SearchTimeout:
            # Safety net: the root turns a timeout into `info.aborted` and
            # returns what it proved, so reaching here means one escaped from
            # outside its move loop.
            break

        if move is not None:
            # Compared before `best_move` is overwritten: did the deeper
            # iteration agree with the shallower one? One disagreement resets
            # the count — the position is still moving.
            if move == best_move and depth >= STABILITY_MIN_DEPTH:
                stable_iterations += 1
            elif move != best_move:
                stable_iterations = 0

            best_move, best_score = move, score
            # Search the current best first next iteration
            root_moves.remove(move)
            root_moves.insert(0, move)
            # Score collapse: the signature of a tactic spotted one ply too
            # late. Re-checked each iteration, so a recovery calms it down.
            panic = (prev_score is not None
                     and score < prev_score - PANIC_SCORE_DROP
                     and -MATE_THRESHOLD < score < MATE_THRESHOLD)
            info.time_limit = hard if panic else time_limit
            prev_score = score

            if on_iteration is not None:
                on_iteration(depth, score, info.nodes,
                             time.perf_counter() - info.start_time, move)

        # The clock cut this iteration short; its partial result is already
        # taken, and there is no time for another.
        if info.aborted:
            break

        # A forced mate: deeper search cannot improve on it
        if best_score >= MATE_THRESHOLD or best_score <= -MATE_THRESHOLD:
            break

    global last_search_nodes
    last_search_nodes = info.nodes
    return best_move, best_score


def _search_root(
    gs: GameState,
    root_moves: list[MoveTuple],
    depth: int,
    info: SearchInfo,
    alpha: int,
    beta: int,
) -> tuple[int, MoveTuple | None]:
    """
    Search every root move at a fixed depth.

    Fail-soft: the score is the true best among the root moves even when it
    lands outside ``[alpha, beta]``. A fail low or fail high tells the
    aspiration driver to widen and re-search, and ``best_move`` is still the
    best scorer, so the re-search starts there.

    Parameters
    ----------
    gs : GameState
        The position at the root.
    root_moves : list of MoveTuple
        Root moves, best-first from the previous iteration.
    depth : int
        Nominal depth for this iteration.
    info : SearchInfo
    alpha, beta : int
        The window. Pass the full one for a non-aspiration iteration.

    Returns
    -------
    tuple
        (best_score, best_move) from the side to move's view.
    """
    best_score = -CHECKMATE_SCORE
    best_move: MoveTuple | None = None
    score: int | None

    for move in root_moves:
        undo = gs.make_ai_move(move)
        child_key = gs.zobrist_key
        info.rep_counts[child_key] += 1
        try:
            # Principal variation search: only the first move (the previous
            # iteration's best) gets the full window. Later moves are scouted
            # with a null window — "are you worse than the best so far?" is
            # far cheaper than "what is your exact score?" — and only a scout
            # that beats alpha earns the full-window re-search.
            if best_move is None:
                score = -_negamax(gs, depth - 1, -beta, -alpha, 1, info)
            else:
                score = -_negamax(gs, depth - 1, -alpha - 1, -alpha, 1, info)
                if alpha < score < beta:
                    score = -_negamax(gs, depth - 1, -beta, -alpha, 1, info)
        except SearchTimeout:
            # The clock ran out inside this move. Everything proved before it
            # still holds, and since root moves are ordered best-first the
            # partial pass has already seen the most promising candidates —
            # strictly better information than the previous iteration alone.
            info.aborted = True
            score = None
        finally:
            info.rep_counts[child_key] -= 1
            gs.unmake_ai_move(move, undo)

        if score is None:
            break

        if score > best_score:
            best_score = score
            best_move = move
        if score > alpha:
            alpha = score
        # Fail high: this move beats the window, so stop looking
        if alpha >= beta:
            break

    return best_score, best_move


def _aspiration_search(
    gs: GameState,
    root_moves: list[MoveTuple],
    depth: int,
    info: SearchInfo,
    prev_score: int,
) -> tuple[int, MoveTuple | None]:
    """
    Run one iteration, narrowing the root window around the last score.

    A narrow window is far cheaper when the true score falls inside it; when
    it does not, the window doubles and the depth is re-searched, reverting to
    a full window past ``ASPIRATION_MAX``. Shallow depths and near-mate scores
    go straight to the full window — there is no reliable centre to bet on.

    Parameters
    ----------
    gs : GameState
        The position at the root.
    root_moves : list of MoveTuple
        Root moves, best-first from the previous iteration.
    depth : int
        Nominal depth for this iteration.
    info : SearchInfo
    prev_score : int
        Previous iteration's score — the window's centre.

    Returns
    -------
    tuple
        (best_score, best_move) from the side to move's view.
    """
    full = (-CHECKMATE_SCORE, CHECKMATE_SCORE)
    if (depth < ASPIRATION_MIN_DEPTH
            or prev_score >= MATE_THRESHOLD or prev_score <= -MATE_THRESHOLD):
        return _search_root(gs, root_moves, depth, info, *full)

    window = ASPIRATION_DELTA
    while True:
        alpha = prev_score - window
        beta = prev_score + window
        score, move = _search_root(gs, root_moves, depth, info, alpha, beta)
        # Out of time: a re-search cannot finish either, so keep what the
        # aborted pass proved.
        if info.aborted:
            return score, move
        if alpha < score < beta:
            return score, move
        # Failed either way: widen and re-search, or give up on the window
        window *= 2
        if window > ASPIRATION_MAX:
            return _search_root(gs, root_moves, depth, info, *full)


def soft_stop_gate(time_limit: float, stable_iterations: int,
                   panic: bool) -> float:
    """
    How much of the budget may be spent before refusing a new depth.

    Pulled out of the deepening loop so it can be tested directly: timing a
    real search is flaky on a shared machine, but this policy is exact
    arithmetic and worth pinning.

    Parameters
    ----------
    time_limit : float
        Soft budget for this move, in seconds.
    stable_iterations : int
        Consecutive iterations that returned the same root move.
    panic : bool
        Whether the last score collapsed (see PANIC_SCORE_DROP).

    Returns
    -------
    float
        Elapsed time above which no further iteration begins. Panic opens the
        gate fully; otherwise it narrows one step per stable iteration, down
        to half the budget.
    """
    if panic:
        return time_limit
    steps = min(STABILITY_MAX_STEPS, stable_iterations)
    return time_limit * (SOFT_STOP_FRACTION - STABILITY_GATE_STEP * steps)


def _fade_toward_draw(score: int, halfmove_clock: int) -> int:
    """
    Shrink a static score toward a draw as the 50-move clock runs down.

    A won position with no progress for 80 half-moves is worth much less than
    the same position at move 5, because the rule is about to take the win
    away. Fading makes that actionable: a move that resets the clock keeps its
    full value while another shuffle does not.

    Mate scores pass through untouched — a proved mate does not care about the
    clock, and scaling it would corrupt the mate-distance ordering.

    Parameters
    ----------
    score : int
        Static evaluation from the side to move's view.
    halfmove_clock : int
        Half-moves since the last pawn move or capture.

    Returns
    -------
    int
        The score, scaled linearly to zero between `HALFMOVE_FADE_START` and
        `HALFMOVE_DRAW_LIMIT`.
    """
    if halfmove_clock <= HALFMOVE_FADE_START:
        return score
    if score >= MATE_THRESHOLD or score <= -MATE_THRESHOLD:
        return score
    # Clamped at zero: quiescence has no 50-move guard, so it can be handed a
    # clock past the limit, where a negative multiplier would flip the sign
    # rather than flatten the score.
    remaining = max(0, HALFMOVE_DRAW_LIMIT - halfmove_clock)
    return score * remaining // (HALFMOVE_DRAW_LIMIT - HALFMOVE_FADE_START)


def _negamax(
    gs: GameState,
    depth: int,
    alpha: int,
    beta: int,
    ply: int,
    info: SearchInfo,
) -> int:
    """
    The recursive core: negamax with alpha-beta and a transposition table.

    Parameters
    ----------
    gs : GameState
        The position at this node; mutated and restored in place.
    depth : int
        Plies of search remaining.
    alpha, beta : int
        The search window.
    ply : int
        Distance from the root, for mate scoring and killer slots.
    info : SearchInfo

    Returns
    -------
    int
        Score from the side to move's view.
    """
    info.nodes += 1
    info.check_time()

    key = gs.zobrist_key

    # A repeat along the game history or search path is a draw
    if info.rep_counts.get(key, 0) >= 2:
        return DRAW_SCORE

    # ...and so is running out the 50-move clock. Checked here, not in
    # `evaluate()`: `_EVAL_CACHE` is keyed on the Zobrist key alone and the
    # clock is not part of it.
    if gs.halfmove_clock >= HALFMOVE_DRAW_LIMIT:
        return DRAW_SCORE

    # Transposition table probe
    tt_move: MoveTuple | None = None
    entry = info.tt.get(key)
    if entry is not None:
        tt_depth, tt_flag, tt_score, tt_move, _tt_gen = entry
        if tt_depth >= depth:
            if tt_flag == TT_EXACT:
                return tt_score
            if tt_flag == TT_LOWER and tt_score >= beta:
                return tt_score
            if tt_flag == TT_UPPER and tt_score <= alpha:
                return tt_score

    if depth <= 0:
        return _quiescence(gs, alpha, beta, ply, info)

    moves = generate_legal(gs, for_ai=True)
    in_check = gs.in_check

    if not moves:
        # Prefer faster mates: one further from the root scores less
        return -(CHECKMATE_SCORE - ply) if in_check else DRAW_SCORE

    # Never stop at depth 0 while in check
    if in_check:
        depth += 1

    # One static eval serves both futility prunes. Only near the leaves, and
    # never in check, where a static score is meaningless.
    static_eval: int | None = None
    if depth <= max(RFP_MAX_DEPTH, FUTILITY_MAX_DEPTH) and not in_check:
        static_eval = _fade_toward_draw(
            evaluate(gs) if gs.white_to_move else -evaluate(gs),
            gs.halfmove_clock)

    # Reverse futility: so far above beta that no reply in this depth
    # plausibly drags the score back down.
    if (static_eval is not None and depth <= RFP_MAX_DEPTH
            and beta < MATE_THRESHOLD
            and static_eval - RFP_MARGIN * depth >= beta):
        return static_eval - RFP_MARGIN * depth

    # Null move: if giving up the move still fails high, prune. Skipped in
    # check and in pawn-only endings, where zugzwang makes it unsound.
    if depth >= 3 and not in_check and beta < MATE_THRESHOLD and _has_major_material(gs):
        null_undo = gs.make_null_move()
        try:
            null_score = -_negamax(gs, depth - 1 - NULL_MOVE_REDUCTION, -beta, -beta + 1, ply + 1, info)
        finally:
            gs.unmake_null_move(null_undo)
        if null_score >= beta:
            return beta

    ordered = _order_moves(gs, moves, tt_move, info, ply)

    # Frontier futility: the static eval sits hopelessly below alpha at
    # shallow depth, so quiet moves get skipped in the loop. Exempt in a
    # mate window, where material arithmetic means nothing. Fixed here since
    # alpha only rises, making the in-loop test stricter, never looser.
    futility_score: int | None = None
    if (static_eval is not None and depth <= FUTILITY_MAX_DEPTH
            and -MATE_THRESHOLD < alpha < MATE_THRESHOLD):
        futility_score = static_eval + FUTILITY_MARGIN[depth]

    original_alpha = alpha
    best_score = -CHECKMATE_SCORE
    best_move: MoveTuple | None = None

    for move_index, move in enumerate(ordered):
        undo = gs.make_ai_move(move)
        # Quiet: no capture, no promotion. Whether it also gives check is
        # asked separately, and only where it matters — that test costs an
        # attack scan. It cannot use `gs.in_check`, which still describes the
        # parent position here and would silently never fire.
        quiet = undo[0] == EMPTY and move[4] < 3
        # Skip a futile quiet move, but only once one move has been fully
        # searched so a real score exists. The skip is unrecoverable, so it
        # pays for the check scan.
        if (futility_score is not None and best_move is not None
                and futility_score <= alpha
                and quiet and not gs.side_to_move_in_check()):
            gs.unmake_ai_move(move, undo)
            continue
        child_key = gs.zobrist_key
        info.rep_counts[child_key] += 1
        try:
            # Principal variation search: the first move — the ordering's
            # favourite — gets the full window and sets the standard siblings
            # must beat. Later moves are scouted with a null window, asking
            # the cheaper "are you worse than the best so far?"; with good
            # ordering the answer is almost always yes and the refutation
            # subtree stays tiny. Only a scout that beats alpha earns a
            # full-window re-search.
            #
            # Late move reduction rides the same scout: a late quiet move is
            # unlikely to be best, so its scout runs shallower by the
            # log-scaled LMR_TABLE amount, one ply less if its history has
            # earned a closer look, and never into quiescence.
            #
            # Unlike the futility skip, this pays for no check test. The
            # errors are not symmetrical: a wrongly reduced move is still
            # searched and re-searched if its scout beats alpha, so the
            # mistake self-corrects. A wrongly skipped move never is.
            reduction = 0
            if (depth >= LMR_MIN_DEPTH
                    and move_index >= LMR_MIN_MOVE_INDEX
                    and quiet
                    and not in_check
                    and move not in info.killers[min(ply, 63)]):
                reduction = LMR_TABLE[min(depth, 63)][min(move_index, 63)]
                if reduction and info.history.get(
                        (move[0], move[1], move[2], move[3]), 0) >= HISTORY_EXEMPT_SCORE:
                    reduction -= 1
                reduction = min(reduction, depth - 2)
            if best_move is None:
                score = -_negamax(gs, depth - 1, -beta, -alpha, ply + 1, info)
            else:
                score = -_negamax(gs, depth - 1 - reduction, -alpha - 1, -alpha, ply + 1, info)
                # A reduced scout that beats alpha needs a full-depth
                # re-search even when it beats beta: a cutoff claimed from a
                # shallower search is not trustworthy. An unreduced scout
                # that fails high already is a full-depth lower bound.
                if score > alpha and (reduction or score < beta):
                    score = -_negamax(gs, depth - 1, -beta, -alpha, ply + 1, info)
        finally:
            info.rep_counts[child_key] -= 1
            gs.unmake_ai_move(move, undo)

        if score > best_score:
            best_score = score
            best_move = move

        if best_score > alpha:
            alpha = best_score

        if alpha >= beta:
            # Beta cutoff: reward the quiet move that caused it
            if quiet:
                killers = info.killers[min(ply, 63)]
                if move not in killers:
                    killers.insert(0, move)
                    del killers[2:]
                hist_key = (move[0], move[1], move[2], move[3])
                info.history[hist_key] += depth * depth
            break

    # Store the result. Mate scores stay out: they are ply-relative and would
    # corrupt entries reached at another ply.
    if -MATE_THRESHOLD < best_score < MATE_THRESHOLD:
        if best_score <= original_alpha:
            flag = TT_UPPER
        elif best_score >= beta:
            flag = TT_LOWER
        else:
            flag = TT_EXACT
        # Depth-preferred with aging: keep a deeper result from this search,
        # but always overwrite one left by an earlier move, so a game-long
        # table does not pin shallow results the game never revisits.
        existing = info.tt.get(key)
        if (existing is None or existing[4] != info.generation
                or depth >= existing[0]):
            info.tt[key] = (depth, flag, best_score, best_move, info.generation)

    return best_score


def _quiescence(gs: GameState, alpha: int, beta: int, ply: int, info: SearchInfo) -> int:
    """
    Search captures and promotions only, until the position is quiet.

    The cure for the horizon effect: without it a fixed-depth search stops in
    the middle of a queen trade and misjudges the result.

    Parameters
    ----------
    gs : GameState
        The position at this node.
    alpha, beta : int
        The search window.
    ply : int
        Distance from the root.
    info : SearchInfo

    Returns
    -------
    int
        The quiet score, from the side to move's view.
    """
    info.nodes += 1
    info.check_time()

    # TT probe. Quiescence visits the bulk of all nodes and many were already
    # settled by a real search or an earlier pass. Every stored entry is at
    # least depth 0, so any bound that closes the window answers now.
    key = gs.zobrist_key
    entry = info.tt.get(key)
    if entry is not None:
        _tt_depth, tt_flag, tt_score, _tt_move, _tt_gen = entry
        if tt_flag == TT_EXACT:
            return tt_score
        if tt_flag == TT_LOWER and tt_score >= beta:
            return tt_score
        if tt_flag == TT_UPPER and tt_score <= alpha:
            return tt_score

    turn = 1 if gs.white_to_move else -1
    stand_pat = _fade_toward_draw(turn * evaluate(gs), gs.halfmove_clock)

    if stand_pat >= beta:
        return beta
    if stand_pat > alpha:
        alpha = stand_pat

    # Quiet moves are never generated here. In check the generator returns
    # the full evasion list instead, so an empty result there is real
    # checkmate; an empty captures-only list just means the position is quiet
    # and stand-pat already bounds it.
    noisy = generate_legal(gs, for_ai=True, captures_only=True)
    if not noisy:
        return -(CHECKMATE_SCORE - ply) if gs.in_check else alpha

    noisy.sort(key=lambda m: _mvv_lva(gs, m), reverse=True)

    original_alpha = alpha
    best_move: MoveTuple | None = None

    in_check = gs.in_check
    for move in noisy:
        # Two prunes, cheapest first. A capture is skipped if either fires,
        # and alpha only moves when a move is actually searched, so the order
        # cannot change which moves get searched — node counts confirm it.
        # What it changes is cost: delta pruning is a subtraction, SEE walks a
        # whole exchange. Running SEE first spent that walk on captures delta
        # was about to discard anyway, 20% more SEE calls for identical play.
        #
        # Delta: winning the victim outright plus a margin still cannot reach
        # alpha, so skip before paying for make/unmake and a child search.
        # Never in check (forced evasions, not optional captures), never for
        # promotions, whose queen-sized swing the margin ignores, and never in
        # a mate window.
        if not in_check and move[4] < 3 and -MATE_THRESHOLD < alpha < MATE_THRESHOLD:
            # En passant is the one capture whose victim is elsewhere
            victim = PIECE_VALUES[WP] if move[4] == 2 \
                else PIECE_VALUES[gs.board[move[2]][move[3]]]
            if stand_pat + victim + DELTA_MARGIN <= alpha:
                continue
        # SEE: a capture that loses material cannot raise alpha, only cost
        # nodes. Same exemptions.
        if not in_check and move[4] < 3 and _see(gs, move) < 0:
            continue
        undo = gs.make_ai_move(move)
        try:
            score = -_quiescence(gs, -beta, -alpha, ply + 1, info)
        finally:
            gs.unmake_ai_move(move, undo)

        if score >= beta:
            # Store as a depth-0 lower bound, under the main search's
            # replacement rule: never displace a deeper current entry.
            if -MATE_THRESHOLD < beta < MATE_THRESHOLD:
                existing = info.tt.get(key)
                if (existing is None or existing[4] != info.generation
                        or existing[0] <= 0):
                    info.tt[key] = (0, TT_LOWER, beta, move, info.generation)
            return beta
        if score > alpha:
            alpha = score
            best_move = move

    # Exact if some capture raised alpha, otherwise an upper bound. Mate
    # scores stay out, as in the main search.
    if -MATE_THRESHOLD < alpha < MATE_THRESHOLD:
        flag = TT_EXACT if alpha > original_alpha else TT_UPPER
        existing = info.tt.get(key)
        if (existing is None or existing[4] != info.generation
                or existing[0] <= 0):
            info.tt[key] = (0, flag, alpha, best_move, info.generation)
    return alpha


def _order_moves(
    gs: GameState,
    moves: list[MoveTuple],
    tt_move: MoveTuple | None,
    info: SearchInfo,
    ply: int,
) -> list[MoveTuple]:
    """
    Sort moves so the most promising are searched first.

    Priority: TT move, captures by MVV-LVA (most valuable victim, least
    valuable attacker), promotions, killers, then quiet moves by history.
    Good ordering is what makes alpha-beta prune.

    Parameters
    ----------
    gs : GameState
    moves : list of MoveTuple
        The legal moves to order.
    tt_move : MoveTuple or None
        Best move from the transposition table, if any.
    info : SearchInfo
        Holds the killer and history tables.
    ply : int
        Distance from the root; selects the killer slot.

    Returns
    -------
    list of MoveTuple
        The same moves, best-first.
    """
    board = gs.board
    killers = info.killers[min(ply, 63)]
    history = info.history

    def score(move: MoveTuple) -> int:
        if move == tt_move:
            return 2_000_000
        victim = board[move[2]][move[3]]
        if victim != EMPTY or move[4] == 2:
            # Winning and equal captures sort by MVV-LVA at the top. When the
            # attacker outweighs the victim, pay for a SEE check and demote
            # the move below the killers if it really loses material.
            attacker_value = PIECE_VALUES[board[move[0]][move[1]]]
            victim_value = (PIECE_VALUES[WP] if move[4] == 2
                            else PIECE_VALUES[victim])
            if attacker_value > victim_value:
                see = _see(gs, move)
                if see < 0:
                    return 300_000 + see
            return 1_000_000 + _mvv_lva(gs, move)
        if move[4] >= 3:  # Quiet promotions
            return 900_000 + PIECE_VALUES[AI_PROMO_TYPE[move[4]]]
        if move in killers:
            return 800_000
        return history.get((move[0], move[1], move[2], move[3]), 0)

    return sorted(moves, key=score, reverse=True)


def _mvv_lva(gs: GameState, move: MoveTuple) -> int:
    """
    Score a capture as most valuable victim minus least valuable attacker.
    Higher means try it earlier.
    """
    board = gs.board
    victim = board[move[2]][move[3]]
    victim_value = PIECE_VALUES[WP] if move[4] == 2 else (
        PIECE_VALUES[victim] if victim != EMPTY else 0
    )
    attacker_value = PIECE_VALUES[board[move[0]][move[1]]]
    promo_bonus = PIECE_VALUES[AI_PROMO_TYPE[move[4]]] if move[4] >= 3 else 0
    return victim_value * 10 - attacker_value + promo_bonus


def _first_on_ray(
    board: list[list[int]], ray: tuple[tuple[int, int], ...],
    removed: set[tuple[int, int]],
) -> tuple[int, int, int] | None:
    """
    The first live piece along a precomputed ray.

    Squares in ``removed`` — pieces already spent in the exchange — count as
    empty, which reveals the slider standing behind them. That is how SEE
    picks up X-ray attackers as the front pieces come off.

    Parameters
    ----------
    board : list of list of int
    ray : tuple of (row, col)
        On-board squares walking outward from the target. Precomputed, so the
        walk needs no bounds test.
    removed : set of (row, col)
        Squares already spent in the exchange.

    Returns
    -------
    tuple of (row, col, piece) or None
    """
    for r, c in ray:
        if (r, c) not in removed and board[r][c] != EMPTY:
            return r, c, board[r][c]
    return None


def _least_valuable_attacker(
    board: list[list[int]], tr: int, tc: int, side_white: bool,
    removed: set[tuple[int, int]],
) -> tuple[int, tuple[int, int]] | None:
    """
    The side's cheapest piece attacking (tr, tc) — who recaptures next.

    Piece types are checked in ascending value, so the first hit is the least
    valuable attacker. ``removed`` squares are ignored, which both drops spent
    attackers and reveals X-ray ones.

    Parameters
    ----------
    side_white : bool
        Look for a White attacker rather than a Black one.

    Returns
    -------
    tuple of (value, (row, col)) or None
        None when that side has no attacker left on the target.
    """
    # A pawn attacks from one rank behind on a neighbouring file. White
    # captures toward row 0, so a white attacker sits on row tr + 1.
    pawn = WP if side_white else BP
    pr = tr + 1 if side_white else tr - 1
    if 0 <= pr < 8:
        for pc in (tc - 1, tc + 1):
            if 0 <= pc < 8 and (pr, pc) not in removed and board[pr][pc] == pawn:
                return PIECE_VALUES[WP], (pr, pc)

    # A knight is cheaper than any slider, so take the first one found
    knight = WN if side_white else BN
    for dr, dc in _SEE_KNIGHT_HOPS:
        r, c = tr + dr, tc + dc
        if 0 <= r < 8 and 0 <= c < 8 and (r, c) not in removed and board[r][c] == knight:
            return PIECE_VALUES[WN], (r, c)

    # For sliders and the king, only the first live piece on a ray attacks
    # along it — anything behind is blocked until that one is removed.
    bishop = rook = queen = king = None
    for ray in _SEE_DIAGONAL_RAYS[tr][tc]:
        found = _first_on_ray(board, ray, removed)
        if found is None or (found[2] < BP) != side_white:
            continue
        r, c, kind = found[0], found[1], PIECE_TYPE[found[2]]
        if kind == BISHOP:
            bishop = bishop or (r, c)
        elif kind == QUEEN:
            queen = queen or (r, c)
        elif kind == KING and abs(r - tr) <= 1 and abs(c - tc) <= 1:
            king = king or (r, c)
    for ray in _SEE_ORTHOGONAL_RAYS[tr][tc]:
        found = _first_on_ray(board, ray, removed)
        if found is None or (found[2] < BP) != side_white:
            continue
        r, c, kind = found[0], found[1], PIECE_TYPE[found[2]]
        if kind == ROOK:
            rook = rook or (r, c)
        elif kind == QUEEN:
            queen = queen or (r, c)
        elif kind == KING and abs(r - tr) <= 1 and abs(c - tc) <= 1:
            king = king or (r, c)

    if bishop is not None:
        return PIECE_VALUES[WB], bishop
    if rook is not None:
        return PIECE_VALUES[WR], rook
    if queen is not None:
        return PIECE_VALUES[WQ], queen
    if king is not None:
        return _SEE_KING_VALUE, king
    return None


def _see(gs: GameState, move: MoveTuple) -> int:
    """
    Static exchange evaluation: what a capture nets after the whole swap.

    Plays out the capture and every recapture, each with the least valuable
    attacker, then minimaxes the gain stack. A negative result means the
    capture loses material once the opponent replies, which the search uses to
    prune and demote it.

    Defined only for ordinary captures and en passant (types 0 and 2);
    promotions are scored elsewhere and must not be passed here.

    Returns
    -------
    int
        Net centipawns for the side to move; positive is good.
    """
    board = gs.board
    sr, sc, er, ec, mt = move
    mover = board[sr][sc]
    if mt == 2:  # En passant: the captured pawn sits beside the target square
        captured_value = PIECE_VALUES[WP]
        removed = {(sr, sc), (sr, ec)}
    else:
        victim = board[er][ec]
        if victim == EMPTY:
            return 0  # not a capture: SEE is undefined, call it neutral
        captured_value = PIECE_VALUES[victim]
        removed = {(sr, sc)}

    # gain[d] is what the side to move at depth d wins if the exchange stops
    # there; attacker_value is the piece now on the target, exposed next.
    gain = [captured_value]
    attacker_value = _SEE_KING_VALUE if PIECE_TYPE[mover] == KING else PIECE_VALUES[mover]
    side_white = mover >= BP  # the opponent of the mover recaptures first

    depth = 0
    while True:
        lva = _least_valuable_attacker(board, er, ec, side_white, removed)
        if lva is None:
            break
        depth += 1
        gain.append(attacker_value - gain[depth - 1])
        # Cannot come out ahead even at best: deeper recaptures cannot flip it
        if max(-gain[depth - 1], gain[depth]) < 0:
            break
        attacker_value, lva_sq = lva
        removed.add(lva_sq)
        side_white = not side_white

    # Minimax back to the root: at each level the side to move recaptures only
    # if it does not worsen their result.
    while depth > 0:
        gain[depth - 1] = -max(-gain[depth - 1], gain[depth])
        depth -= 1
    return gain[0]
