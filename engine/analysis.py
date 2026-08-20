"""
Move-quality analysis for the game review, chess.com style.

A raw centipawn score is hard to reason about, so every evaluation is first
converted to a *win percentage* through the logistic curve Lichess fitted for
its accuracy metric. A move is then graded by how much win% it threw away
against the engine's preferred move:

- ``best`` / ``excellent`` / ``good`` / ``inaccuracy`` / ``mistake`` /
  ``blunder``: a ladder of increasing win% loss (~1 / 3.5 / 7 / 10 / 20).
- ``brilliant``: a best move that sacrifices material, awarded only when the
  mover was neither losing after it nor already winning without it.
- ``great_find``: the only good move, verified by a second search that
  excludes the best move.
- ``missed_win``: a forced mate or overwhelming position let slip.
- ``book``: still inside known opening theory.
- ``forced``: the only legal move, so no credit and no blame.

Analysing a game is just evaluating every position once: the score of position
i+1 is both "what move i achieved" and the baseline for move i+1, so N moves
cost N+1 searches, plus the occasional uniqueness search.

`GameAnalysis` runs that loop on a daemon thread so the GUI can render
progressively. Pure stdlib, like the rest of `engine/`.
"""
import math
import threading
import time
from dataclasses import dataclass

from engine import book
from engine.board import (
    ALL_DIRECTIONS,
    KNIGHT_DELTAS,
    GameState,
    PIECE_TYPE,
    EMPTY, PAWN, KNIGHT, BISHOP, ROOK, QUEEN, KING,
    WN, BN, BP,
)
from engine.eval import CHECKMATE_SCORE, MATE_THRESHOLD, PIECE_VALUES
from engine.search import search_position
from engine.movegen import generate_legal

# Matches movegen's lightweight move format
MoveTuple = tuple[int, int, int, int, int]

# Tag values double as the evaluate_icons/ file stems for each badge image
BRILLIANT = 'brilliant'
GREAT = 'great_find'
BEST = 'best'
EXCELLENT = 'excellent'
GOOD = 'good'
BOOK = 'book'
INACCURACY = 'inaccuracy'
MISTAKE = 'mistake'
MISS = 'missed_win'
BLUNDER = 'blunder'
FORCED = 'forced'

# Steepness of the centipawns -> win% curve, as fitted by Lichess
_WIN_PERCENT_K = 0.00368208

# The win%-loss ladder, following chess.com's published thresholds
_BEST_DROP = 1.0
_EXCELLENT_DROP = 3.5
_GOOD_DROP = 7.0
_INACCURACY_DROP = 10.0
_MISTAKE_DROP = 20.0

# A great find must beat the second-best move by this much, and that
# alternative must not itself still be fine
_GREAT_GAP = 15.0
_GREAT_SECOND_BEST_CAP = 60.0

# Brilliant guards: not losing after the sacrifice, not already crushing
_BRILLIANT_MIN_AFTER = 40.0
_BRILLIANT_MAX_BEFORE = 95.0

# A "miss" is only called when real damage was done
_MISS_MIN_DROP = 4.0

# Centipawns a move must give up beyond what it captures to read as a
# sacrifice: roughly a minor piece for a pawn, or worse
_SACRIFICE_MARGIN = 200


@dataclass
class PositionEval:
    """
    The engine's verdict on one position of the reviewed game.

    Attributes
    ----------
    score_white : int
        Centipawns from White's view, mate scores encoded as the search
        encodes them.
    best_move : MoveTuple or None
        The engine's choice, None at a terminal position.
    legal_moves : int
        1 means the reply was forced.
    """
    score_white: int
    best_move: MoveTuple | None
    legal_moves: int


def win_percent(score_cp: int) -> float:
    """
    Centipawns -> expected win percentage, 0-100 (50 is dead equal).

    Parameters
    ----------
    score_cp : int
        From the view of whoever's chances are being asked about. Mate scores
        map to 100 or 0.
    """
    if score_cp >= MATE_THRESHOLD:
        return 100.0
    if score_cp <= -MATE_THRESHOLD:
        return 0.0
    return 50.0 + 50.0 * (2.0 / (1.0 + math.exp(-_WIN_PERCENT_K * score_cp)) - 1.0)


def mate_in(score_cp: int) -> int | None:
    """
    Moves to mate from a mate-encoded score.

    Returns
    -------
    int or None
        Full moves until mate (0 = already mated), or None for a normal score.
        Unsigned — read the score's own sign to see who is mating.
    """
    if abs(score_cp) < MATE_THRESHOLD:
        return None
    plies = CHECKMATE_SCORE - abs(score_cp)
    return (plies + 1) // 2


def format_eval(score_white: int) -> str:
    """
    Label a White-perspective score for the eval bar: '+1.3', '-0.4', 'M5',
    '-M3', or '#' when the position is already mate.
    """
    mate = mate_in(score_white)
    if mate is not None:
        if mate == 0:
            return '#'
        return f'M{mate}' if score_white > 0 else f'-M{mate}'
    return f'{score_white / 100:+.1f}'


def evaluate_position(
    gs: GameState,
    max_depth: int,
    time_limit: float,
    exclude: MoveTuple | None = None,
) -> PositionEval:
    """
    Search one position and report it from White's perspective.

    Parameters
    ----------
    gs : GameState
        Mutated during the search, then restored.
    max_depth : int
    time_limit : float
        Soft limit in seconds.
    exclude : MoveTuple, optional
        A move to drop from the root list, for scoring the best *alternative*
        when checking whether a move was the only good one.
    """
    moves = generate_legal(gs, for_ai=True)
    legal_count = len(moves)
    if exclude is not None:
        moves = [m for m in moves if m != exclude]

    best_move, score = search_position(gs, moves, max_depth, time_limit)
    # The search reports from the side to move's view; the review works in
    # White-perspective scores so the eval bar never flips sign
    score_white = score if gs.white_to_move else -score
    return PositionEval(score_white, best_move, legal_count)


def classify_move(
    move: MoveTuple,
    before: PositionEval,
    after: PositionEval,
    white_moved: bool,
    in_book: bool,
    sacrifice: bool,
    second_best_score_white: int | None = None,
) -> str:
    """
    Grade one played move.

    Parameters
    ----------
    move : MoveTuple
        The move played.
    before, after : PositionEval
        The positions it was played in and produced.
    white_moved : bool
        Selects the win% perspective.
    in_book : bool
        Whether the resulting position is still theory.
    sacrifice : bool
        See `is_sacrifice`.
    second_best_score_white : int, optional
        Score of the position searched without the best move, supplied only
        when `needs_uniqueness_check` said so.

    Returns
    -------
    str
        One of the tag constants, BRILLIANT through FORCED.
    """
    if in_book:
        return BOOK
    if before.legal_moves == 1:
        return FORCED

    sign = 1 if white_moved else -1
    wp_before = win_percent(sign * before.score_white)
    wp_after = win_percent(sign * after.score_white)
    drop = wp_before - wp_after

    # Top of the ladder: the engine's move, or one just as strong
    if move == before.best_move or drop <= _BEST_DROP:
        if sacrifice and wp_after >= _BRILLIANT_MIN_AFTER and wp_before <= _BRILLIANT_MAX_BEFORE:
            return BRILLIANT
        if second_best_score_white is not None:
            wp_second = win_percent(sign * second_best_score_white)
            if wp_after - wp_second >= _GREAT_GAP and wp_second <= _GREAT_SECOND_BEST_CAP:
                return GREAT
        return BEST

    # A miss: a forced mate or a winning position slipped away
    mate_before = sign * before.score_white >= MATE_THRESHOLD
    mate_after = sign * after.score_white >= MATE_THRESHOLD
    if drop > _MISS_MIN_DROP:
        if (mate_before and not mate_after) or (wp_before >= 90.0 and wp_after <= 65.0):
            return MISS

    if drop <= _EXCELLENT_DROP:
        return EXCELLENT
    if drop <= _GOOD_DROP:
        return GOOD
    if drop <= _INACCURACY_DROP:
        return INACCURACY
    if drop <= _MISTAKE_DROP:
        return MISTAKE
    return BLUNDER


def needs_uniqueness_check(
    move: MoveTuple,
    before: PositionEval,
    after: PositionEval,
    white_moved: bool,
    in_book: bool,
) -> bool:
    """
    Is the extra "was this the only good move?" search worth running?

    That second search is the expensive part of great-move detection, so it
    only runs when the played move was the engine's own choice in a position
    that is neither trivial nor already decided.

    Parameters
    ----------
    move, before, after, white_moved, in_book
        As in `classify_move`.
    """
    if in_book or before.legal_moves <= 2 or move != before.best_move:
        return False
    sign = 1 if white_moved else -1
    if sign * before.score_white >= MATE_THRESHOLD:
        return False  # a mate is "best", not a "great find"
    wp_after = win_percent(sign * after.score_white)
    return 30.0 <= wp_after <= 90.0


def is_sacrifice(gs: GameState, move: MoveTuple) -> bool:
    """
    Does this move deliberately give up material?

    A lightweight stand-in for full static exchange evaluation: the move must
    leave a piece (not a pawn or king) where the opponent can profitably take
    it — undefended, or with a capturer cheaper than the prize. X-rays and
    pins are ignored, which is fine for a badge that only upgrades an
    already-best move.

    Parameters
    ----------
    gs : GameState
        The position *before* the move.
    move : MoveTuple
        The candidate.

    Returns
    -------
    bool
        True at roughly two pawns of net material or more.
    """
    start_row, start_col, end_row, end_col, _move_type = move
    board = gs.board
    piece = board[start_row][start_col]
    kind = PIECE_TYPE[piece]
    if kind in (PAWN, KING):
        return False

    moved_value = PIECE_VALUES[piece]
    target = board[end_row][end_col]
    captured_value = PIECE_VALUES[target] if target != EMPTY else 0
    if moved_value - captured_value < _SACRIFICE_MARGIN:
        return False  # too small to be a real sacrifice

    mover_color = 'w' if piece < BP else 'b'
    opponent_color = 'b' if mover_color == 'w' else 'w'

    # Play the move first, so the piece no longer shields its own square
    undo = gs.make_ai_move(move)
    try:
        attackers = _attacker_values(board, end_row, end_col, opponent_color)
        defenders = _attacker_values(board, end_row, end_col, mover_color)
    finally:
        gs.unmake_ai_move(move, undo)

    if not attackers:
        return False
    if not defenders:
        return True  # left hanging on purpose
    # Defended, so only a cheaper attacker profits. A king (value 0) cannot
    # capture a defended square at all.
    real_attackers = [value for value in attackers if value > 0]
    return bool(real_attackers) and real_attackers[0] < moved_value


def _attacker_values(
    board: list[list[int]],
    row: int,
    col: int,
    color: str,
) -> list[int]:
    """
    Values of `color`'s pieces attacking a square, cheapest first.

    Scans outward from the target — knight jumps, then each ray until a piece
    blocks it — which beats asking every enemy piece in turn.

    Parameters
    ----------
    board : list of list of int
    row, col : int
        The square under attack.
    color : str
        'w' or 'b', whose attackers to count.

    Returns
    -------
    list of int
        Ascending PIECE_VALUES; kings score 0.
    """
    values: list[int] = []
    is_white = color == 'w'
    knight = WN if is_white else BN

    for d_row, d_col in KNIGHT_DELTAS:
        r, c = row + d_row, col + d_col
        if 0 <= r < 8 and 0 <= c < 8 and board[r][c] == knight:
            values.append(PIECE_VALUES[KNIGHT])

    for d_row, d_col in ALL_DIRECTIONS:
        diagonal = d_row != 0 and d_col != 0
        for dist in range(1, 8):
            r, c = row + d_row * dist, col + d_col * dist
            if not (0 <= r < 8 and 0 <= c < 8):
                break
            piece = board[r][c]
            if piece == EMPTY:
                continue
            if (piece < BP) == is_white:
                kind = PIECE_TYPE[piece]
                if kind == QUEEN or (kind == ROOK and not diagonal) or (kind == BISHOP and diagonal):
                    values.append(PIECE_VALUES[piece])
                elif dist == 1:
                    if kind == KING:
                        values.append(PIECE_VALUES[piece])
                    elif kind == PAWN and diagonal:
                        # A white pawn attacks upward, so it must sit one
                        # row below its target
                        if (is_white and d_row == 1) or (not is_white and d_row == -1):
                            values.append(PIECE_VALUES[piece])
            break  # any piece, either colour, blocks the rest of the ray

    return sorted(values)


def accuracy_from_drops(drops: list[float]) -> float:
    """
    Accuracy percentage from a player's per-move win% losses.

    The exponential curve Lichess fitted: zero average loss is ~100, and
    accuracy decays smoothly as the average grows.

    Parameters
    ----------
    drops : list of float
        Win% lost per move; 0 for a perfect move.

    Returns
    -------
    float
        Clamped to 0-100.
    """
    if not drops:
        return 100.0
    average = sum(drops) / len(drops)
    accuracy = 103.1668 * math.exp(-0.04354 * average) - 3.1669
    return max(0.0, min(100.0, accuracy))




# ----------------------------------------------------------------------
# Whole-game analysis worker
# ----------------------------------------------------------------------
class GameAnalysis:
    """
    Background analyser: evaluations and tags for a whole game.

    A daemon thread replays the game on its own GameState, evaluating each
    position once and grading each move as soon as the next position's score
    exists. The GUI polls the public lists as they fill: entries are None
    until computed and the lists only grow, so cross-thread index reads are
    safe.

    Parameters
    ----------
    start_fen : str
        The game's first position.
    moves : list of MoveTuple
        The game's moves.
    max_depth : int
    time_limit : float
        Soft limit in seconds per position.

    Attributes
    ----------
    evals : list of PositionEval or None
        `evals[i]` is the position *before* move i.
    tags : list of str or None
        One quality tag per move.
    """

    def __init__(
        self,
        start_fen: str,
        moves: list[MoveTuple],
        max_depth: int,
        time_limit: float,
    ) -> None:
        self._start_fen = start_fen
        self._max_depth = max_depth
        self._time_limit = time_limit
        self._white_starts = start_fen.split()[1] == 'w'

        self._lock = threading.Lock()  # guards _moves growth from the GUI
        self._moves: list[MoveTuple] = list(moves)
        self.evals: list[PositionEval | None] = [None] * (len(self._moves) + 1)
        self.tags: list[str | None] = [None] * len(self._moves)

        self._stop = False
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def append_move(self, move: MoveTuple) -> None:
        """Extend the game with a move legal in its current final position."""
        with self._lock:
            self._moves.append(move)
            self.evals.append(None)
            self.tags.append(None)

    def stop(self) -> None:
        """Ask the worker to exit after its current search."""
        self._stop = True

    @property
    def analysed_positions(self) -> int:
        """How many positions are already evaluated."""
        return sum(1 for entry in self.evals if entry is not None)

    @property
    def total_positions(self) -> int:
        """How many positions the game currently spans."""
        return len(self.evals)

    @property
    def done(self) -> bool:
        """True once every known position has been analysed."""
        return self.analysed_positions == self.total_positions

    def accuracy(self, white: bool) -> float | None:
        """
        One player's accuracy over the analysed moves.

        Returns
        -------
        float or None
            None until the analysis has finished.
        """
        if not self.done:
            return None
        drops: list[float] = []
        for index in range(len(self.tags)):
            white_moved = self._white_starts == (index % 2 == 0)
            if white_moved != white:
                continue
            before, after = self.evals[index], self.evals[index + 1]
            if before is None or after is None:
                return None
            sign = 1 if white_moved else -1
            drop = win_percent(sign * before.score_white) - win_percent(sign * after.score_white)
            drops.append(max(0.0, drop))
        return accuracy_from_drops(drops)

    def _run(self) -> None:
        """Worker loop: evaluate each position, grade each move."""
        gs = GameState.from_fen(self._start_fen)
        in_book = self._start_fen.startswith(GameState().to_fen().split()[0])

        self.evals[0] = evaluate_position(gs, self._max_depth, self._time_limit)
        next_move = 0

        while not self._stop:
            with self._lock:
                pending = next_move < len(self._moves)
                move = self._moves[next_move] if pending else None

            if not pending or move is None:
                # Caught up; wait for the GUI to append exploration moves
                time.sleep(0.1)
                continue

            before = self.evals[next_move]
            assert before is not None  # filled by the previous iteration
            white_moved = gs.white_to_move
            sacrifice = is_sacrifice(gs, move)

            gs.make_ai_move(move)
            # make_ai_move skips the history log, so maintain it by hand —
            # the searches below seed repetition detection from it
            gs.zobrist_history.append(gs.zobrist_key)

            in_book = in_book and book.in_book(gs.zobrist_key)
            after = evaluate_position(gs, self._max_depth, self._time_limit)
            self.evals[next_move + 1] = after

            second_best: int | None = None
            if needs_uniqueness_check(move, before, after, white_moved, in_book):
                second_best = self._score_best_alternative(next_move, before)

            self.tags[next_move] = classify_move(
                move, before, after, white_moved, in_book, sacrifice, second_best
            )
            next_move += 1

    def _score_best_alternative(self, move_index: int, before: PositionEval) -> int:
        """
        Score the position before `move_index` with its best move excluded.

        Rebuilds the position from FEN on a scratch state rather than sharing
        the worker's own GameState — simpler and safer for a rare, review-only
        path.

        Returns
        -------
        int
            White-perspective score of the best *alternative*.
        """
        with self._lock:
            replay = self._moves[:move_index]

        rewound = GameState.from_fen(self._start_fen)
        for played in replay:
            rewound.make_ai_move(played)
            rewound.zobrist_history.append(rewound.zobrist_key)

        alternative = evaluate_position(
            rewound, self._max_depth, self._time_limit, exclude=before.best_move
        )
        return alternative.score_white
