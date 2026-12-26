"""
The search: look ahead, assuming both sides play their best move.

`search_root` scores the moves of the current position to one fixed depth.
`core.engine` calls it with growing depths until the limits are reached.
"""
from typing import NamedTuple

import numpy as np

from core.bitboard import to_int64
from core.evaluate import evaluate
from core.jit import compiled
from core.movegen import MAX_MOVES, generate_moves, keep_legal_moves
from core.position import (
    EMPTY,
    EN_PASSANT,
    HALFMOVE_CLOCK,
    SIDE_TO_MOVE,
    Position,
    count_repetitions,
    in_check,
    is_king_attacked,
    is_promotion,
    make_move,
    move_kind,
    move_origin,
    move_target,
    unmake_move,
)
from core.table import (
    EXACT,
    LOWER_BOUND,
    MATE,
    MAX_PLY,
    NO_ENTRY,
    UPPER_BOUND,
    Entry,
    find_entry,
    store_entry,
)

INFINITY = MATE + 1

# Slots of `Memory.counters`
NODES, NODE_LIMIT, AGE = range(3)
NO_NODE_LIMIT = 2 ** 62

# Move ordering, best first. Captures add at most 111 to their base.
TABLE_MOVE_SCORE = 1 << 30
NOISY_SCORE = 1 << 20
KILLER_SCORE = 1 << 19
HISTORY_LIMIT = 1 << 14


class Memory(NamedTuple):
    """
    The arrays a search works in, allocated once.

    Attributes
    ----------
    moves, scores : int64[MAX_PLY, MAX_MOVES]
        One move list per ply, and the ordering score of each move.
    killers : int64[MAX_PLY, 2]
        The latest quiet moves that refuted a line at this ply.
    history : int64[2, 4096]
        How often a quiet move, by color and squares, refuted a line.
    line : int64[MAX_PLY, MAX_PLY]
        The best line found from each ply on.
    line_length : int64[MAX_PLY]
    counters : int64[3]
        Positions searched, their limit, and the age of this search.
    """

    moves: np.ndarray
    scores: np.ndarray
    killers: np.ndarray
    history: np.ndarray
    line: np.ndarray
    line_length: np.ndarray
    counters: np.ndarray


def create_memory() -> Memory:
    """Allocate the working arrays."""
    return Memory(
        moves=np.zeros((MAX_PLY, MAX_MOVES), dtype=np.int64),
        scores=np.zeros((MAX_PLY, MAX_MOVES), dtype=np.int64),
        killers=np.zeros((MAX_PLY, 2), dtype=np.int64),
        history=np.zeros((2, 4096), dtype=np.int64),
        line=np.zeros((MAX_PLY, MAX_PLY), dtype=np.int64),
        line_length=np.zeros(MAX_PLY, dtype=np.int64),
        counters=np.zeros(3, dtype=np.int64),
    )


# --- Move ordering ---
# Alpha-beta skips the most work when the best move is tried first.
@compiled
def _is_quiet(position: Position, move: int) -> bool:
    """Tell whether a move neither captures nor promotes."""
    return (
        position.board[move_target(move)] == EMPTY
        and not is_promotion(move) and move_kind(move) != EN_PASSANT
    )


@compiled
def _score_moves(position: Position, memory: Memory, ply: int, count: int, table_move: int) -> None:
    """Give every move at this ply an ordering score."""
    history = memory.history[position.state[SIDE_TO_MOVE]]
    for index in range(count):
        move = memory.moves[ply, index]
        if move == table_move:
            score = TABLE_MOVE_SCORE
        elif not _is_quiet(position, move):
            # Most valuable victim first, then the cheapest attacker
            captured = position.board[move_target(move)]
            victim = captured % 6 + 1 if captured != EMPTY else 0
            promotion = move_kind(move) if is_promotion(move) else 0
            attacker = position.board[move_origin(move)] % 6
            score = NOISY_SCORE + (victim + promotion) * 8 - attacker
        elif move == memory.killers[ply, 0]:
            score = KILLER_SCORE + 1
        elif move == memory.killers[ply, 1]:
            score = KILLER_SCORE
        else:
            score = history[move & 4095]
        memory.scores[ply, index] = score


@compiled
def _next_move(memory: Memory, ply: int, index: int, count: int) -> int:
    """Swap the best remaining move into place and return it."""
    moves, scores = memory.moves, memory.scores
    best = index
    for other in range(index + 1, count):
        if scores[ply, other] > scores[ply, best]:
            best = other
    moves[ply, index], moves[ply, best] = moves[ply, best], moves[ply, index]
    scores[ply, index], scores[ply, best] = scores[ply, best], scores[ply, index]
    return moves[ply, index]


@compiled
def _reward_quiet_move(memory: Memory, color: int, move: int, ply: int, depth: int) -> None:
    """Remember a quiet move that refuted the opponent's last move."""
    if memory.killers[ply, 0] != move:
        memory.killers[ply, 1] = memory.killers[ply, 0]
        memory.killers[ply, 0] = move
    bonus = min(depth * depth, HISTORY_LIMIT)
    # The second term shrinks as the score grows, so it never passes the limit
    old = memory.history[color, move & 4095]
    memory.history[color, move & 4095] = old + bonus - old * bonus // HISTORY_LIMIT


# --- Shared by the search functions ---
@compiled
def _count_node(memory: Memory, stop: np.ndarray) -> None:
    """Count a position, and stop the search at the node limit."""
    memory.counters[NODES] += 1
    if memory.counters[NODES] >= memory.counters[NODE_LIMIT]:
        stop[0] = 1


@compiled
def _save_line(memory: Memory, ply: int, move: int) -> None:
    """Make this move, followed by the reply's best line, the best line here."""
    length = memory.line_length[ply + 1]
    memory.line[ply, 0] = move
    memory.line[ply, 1:length + 1] = memory.line[ply + 1, :length]
    memory.line_length[ply] = length + 1


@compiled
def _is_draw(position: Position, memory: Memory, ply: int, checked: bool) -> bool:
    """
    Tell whether the game is drawn by repetition or the 50-move rule.

    One earlier occurrence is enough: a side that can repeat once can repeat
    again. Checkmate on the last move beats the 50-move rule.
    """
    if count_repetitions(position) > 0:
        return True
    if position.state[HALFMOVE_CLOCK] < 100:
        return False
    if not checked:
        return True
    moves = memory.moves[ply]
    return keep_legal_moves(position, moves, generate_moves(position, moves, False)) > 0


# --- The search itself ---
@compiled
def quiescence(position: Position, memory: Memory, stop: np.ndarray, alpha: int, beta: int, ply: int) -> int:
    """
    Search captures and promotions until the position is calm.

    Stopping in the middle of an exchange would count a piece as won although
    it is about to be retaken. The side to move may decline to capture, so the
    static score is a lower bound, except in check, where every reply is tried.
    """
    memory.line_length[ply] = 0
    _count_node(memory, stop)
    if stop[0]:
        return 0
    if ply >= MAX_PLY - 1:
        return evaluate(position)

    checked = in_check(position)
    best = ply - MATE
    if not checked:
        best = evaluate(position)
        if best >= beta:
            return best
        alpha = max(alpha, best)

    mover = position.state[SIDE_TO_MOVE]
    count = generate_moves(position, memory.moves[ply], not checked)
    _score_moves(position, memory, ply, count, 0)
    for index in range(count):
        move = _next_move(memory, ply, index, count)
        make_move(position, move)
        if is_king_attacked(position, mover):
            unmake_move(position)
            continue
        score = -quiescence(position, memory, stop, -beta, -alpha, ply + 1)
        unmake_move(position)
        if stop[0]:
            return 0
        if score > best:
            best = score
            if score > alpha:
                alpha = score
                _save_line(memory, ply, move)
                if score >= beta:
                    break
    return best


@compiled
def negamax(
    position: Position, table: np.ndarray, memory: Memory, stop: np.ndarray,
    depth: int, alpha: int, beta: int, ply: int,
) -> int:
    """
    Score a position for the side to move by searching `depth` plies.

    Parameters
    ----------
    position : Position
    table : uint64[...]
        The transposition table.
    memory : Memory
    stop : int64[1]
        Any thread may set it to 1. The search then returns at once and its
        score means nothing.
    depth : int
    alpha, beta : int
        The scores already guaranteed to the side to move and to the opponent.
        Outside this window only the direction of the result matters.
    ply : int
        Distance from the root.
    """
    memory.line_length[ply] = 0
    checked = in_check(position)
    if _is_draw(position, memory, ply, checked):
        return 0
    if depth <= 0 or ply >= MAX_PLY - 1:
        return quiescence(position, memory, stop, alpha, beta, ply)
    _count_node(memory, stop)
    if stop[0]:
        return 0

    key = position.key[0]
    entry = find_entry(table, key, ply)
    # An open window means this is the best line, which is reported in full
    if beta - alpha == 1 and entry.depth >= depth and (
        entry.bound == EXACT
        or (entry.bound == LOWER_BOUND and entry.score >= beta)
        or (entry.bound == UPPER_BOUND and entry.score <= alpha)
    ):
        return entry.score

    mover = position.state[SIDE_TO_MOVE]
    table_move = entry.move if entry.bound != NO_ENTRY else 0
    count = generate_moves(position, memory.moves[ply], False)
    _score_moves(position, memory, ply, count, table_move)

    first_alpha = alpha
    best, best_move, legal_moves = -INFINITY, table_move, 0
    for index in range(count):
        move = _next_move(memory, ply, index, count)
        make_move(position, move)
        if is_king_attacked(position, mover):
            unmake_move(position)
            continue
        legal_moves += 1
        # With good ordering the first move is best, so the others only have to
        # be shown worse, which a window of one point does cheaply
        score = alpha + 1
        if legal_moves > 1:
            score = -negamax(position, table, memory, stop, depth - 1, -alpha - 1, -alpha, ply + 1)
        if legal_moves == 1 or alpha < score < beta:
            score = -negamax(position, table, memory, stop, depth - 1, -beta, -alpha, ply + 1)
        unmake_move(position)
        if stop[0]:
            return 0
        if score > best:
            best = score
            if score > alpha:
                alpha, best_move = score, move
                _save_line(memory, ply, move)
                if score >= beta:
                    if _is_quiet(position, move):
                        _reward_quiet_move(memory, mover, move, ply, depth)
                    break
    if legal_moves == 0:
        return ply - MATE if checked else 0

    bound = LOWER_BOUND if best >= beta else EXACT if best > first_alpha else UPPER_BOUND
    store_entry(table, key, ply, memory.counters[AGE], Entry(best_move, best, depth, bound))
    return best


@compiled
def search_root(
    position: Position, table: np.ndarray, memory: Memory, stop: np.ndarray,
    root_moves: np.ndarray, depth: int, alpha: int, beta: int,
) -> int:
    """
    Score the given legal moves and return the best score.

    A move that beats the ones before it is moved to the front of `root_moves`,
    so the next depth tries it first. The best line is in `memory.line[0]`.
    """
    # A plain 1 here makes Numba cache a recursive call that crashes when reloaded
    first_ply = to_int64(1)
    memory.line_length[0] = 0
    best = -INFINITY
    for index in range(len(root_moves)):
        move = root_moves[index]
        make_move(position, move)
        score = alpha + 1
        if index > 0:
            score = -negamax(position, table, memory, stop, depth - 1, -alpha - 1, -alpha, first_ply)
        if index == 0 or alpha < score < beta:
            score = -negamax(position, table, memory, stop, depth - 1, -beta, -alpha, first_ply)
        unmake_move(position)
        if stop[0]:
            return 0
        if score > best:
            best = score
            if score > alpha:
                alpha = score
                _save_line(memory, 0, move)
                for later in range(index, 0, -1):
                    root_moves[later] = root_moves[later - 1]
                root_moves[0] = move
                if score >= beta:
                    break
    return best
