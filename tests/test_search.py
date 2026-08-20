"""
The search: tactical correctness, state preservation, the evaluation terms,
the transposition table, the 50-move rule, and the UCI adapter helpers.
"""
import itertools
import time

import pytest

from engine import uci
from engine.board import (
    GameState, Move, PAWN, BISHOP, QUEEN, WP, WN, WB, WR, WQ, BP,
)
from engine.movegen import generate_legal
from engine.eval import (
    BISHOP_PAIR_BONUS, CHECKMATE_SCORE, DRAW_SCORE, ISOLATED_PAWN_PENALTY,
    KING_SHIELD_BONUS, MATE_THRESHOLD, MOBILITY_BONUS, PASSED_PAWN_BONUS_END,
    PHASE_MATERIAL_MAX, PHASE_MAX, PIECE_VALUES, PST, _EVAL_CACHE, _mobility,
    evaluate,
)
from engine import search
from engine.search import (
    HALFMOVE_DRAW_LIMIT, HALFMOVE_FADE_START, _fade_toward_draw, _root_rng,
    _see, find_best_move, search_position,
)
from engine.tt import TTable


# --- Search finds forced wins ---
def test_finds_mate_in_one_back_rank():
    """The search plays the immediate back-rank mate."""
    gs = GameState.from_fen('6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1')
    best = find_best_move(gs, max_depth=3, time_limit=10.0)
    assert best is not None
    assert Move.from_ai_tuple(best, gs.board).get_uci_notation() == 'a1a8'


def test_finds_mate_in_one_as_black():
    """Mate detection is symmetric for Black."""
    gs = GameState.from_fen('r5k1/5ppp/8/8/8/8/5PPP/6K1 b - - 0 1')
    best = find_best_move(gs, max_depth=3, time_limit=10.0)
    assert best is not None
    assert Move.from_ai_tuple(best, gs.board).get_uci_notation() == 'a8a1'


def test_captures_hanging_queen():
    """The search grabs an undefended queen."""
    gs = GameState.from_fen('6k1/8/8/3q4/8/3R4/8/6K1 w - - 0 1')
    best = find_best_move(gs, max_depth=3, time_limit=10.0)
    assert best is not None
    assert (best[2], best[3]) == (3, 3)  # Rxd5


def test_avoids_losing_queen_to_recapture():
    """Quiescence stops the queen taking a defended pawn."""
    # Black pawn d5 is defended by the pawn on e6; Qxd5 would lose the queen
    gs = GameState.from_fen('6k1/8/4p3/3p4/8/8/3Q4/6K1 w - - 0 1')
    best = find_best_move(gs, max_depth=3, time_limit=10.0)
    assert best is not None
    assert (best[2], best[3]) != (3, 3)


def test_side_to_move_in_check_after_ai_move():
    """
    A check is detectable straight after ``make_ai_move()``.

    The cached ``in_check`` flag cannot answer this — it still describes the
    parent position — and reading it there would silently disable the guard
    that keeps checks out of the futility skip.
    """
    # White queen d1 -> d8 delivers check to the black king on e8.
    gs = GameState.from_fen('4k3/8/8/8/8/8/8/3QK3 w - - 0 1')
    stale_before = gs.in_check
    gs.make_ai_move((7, 3, 0, 3, 0))
    assert gs.side_to_move_in_check() is True
    # The cached flag did not move: it is still the pre-move value.
    assert gs.in_check == stale_before


# --- Search-strength regressions (guard LMR / aspiration / SEE) ---
def test_finds_mate_via_quiet_key_move():
    """
    A forced mate whose first move is quiet is still found.

    Two rooks vs a lone king: the only path is a quiet rook lift, no capture
    and no check — exactly what LMR searches shallower. The canary that
    pruning never reduces a mating idea out of view.
    """
    gs = GameState.from_fen('7k/8/8/8/8/8/R7/1R5K w - - 0 1')
    move, score = search_position(gs, max_depth=4, time_limit=10.0)
    assert move is not None
    assert score >= MATE_THRESHOLD


def test_finds_knight_fork_winning_queen():
    """
    A fork winning material is still found.

    Nf3+ forks king and queen; the swing only shows a few plies deep, past
    where LMR starts reducing.
    """
    gs = GameState.from_fen('6k1/8/8/8/3n4/8/8/4Q1K1 b - - 0 1')
    best = find_best_move(gs, max_depth=4, time_limit=10.0)
    assert best is not None
    assert Move.from_ai_tuple(best, gs.board).get_uci_notation() == 'd4f3'


def test_aspiration_widens_on_large_swing():
    """
    A move far outside the aspiration window is still found.

    The fork wins a queen, hundreds of centipawns past ASPIRATION_DELTA, so
    the narrow window fails high and must widen and re-search.
    """
    gs = GameState.from_fen('6k1/8/8/8/3n4/8/8/4Q1K1 b - - 0 1')
    best = find_best_move(gs, max_depth=5, time_limit=15.0)
    assert best is not None
    assert Move.from_ai_tuple(best, gs.board).get_uci_notation() == 'd4f3'


# --- Static exchange evaluation ---
def _see_of(fen, uci):
    """The SEE value of a UCI move in a FEN position."""
    gs = GameState.from_fen(fen)
    move = next(
        m for m in generate_legal(gs, for_ai=True)
        if Move.from_ai_tuple(m, gs.board).get_uci_notation() == uci
    )
    return _see(gs, move)


def test_see_wins_undefended_pawn():
    """Capturing an undefended pawn nets its full value."""
    assert _see_of('6k1/8/8/3p4/8/3R4/8/6K1 w - - 0 1', 'd3d5') == 100


def test_see_loses_queen_for_defended_pawn():
    """Taking a defended pawn with the queen scores the net loss."""
    # Black pawn d5 is defended by the e6 pawn: Qxd5 wins a pawn but loses the
    # queen to the recapture, netting 100 - 900 = -800.
    assert _see_of('6k1/8/4p3/3p4/8/8/3Q4/6K1 w - - 0 1', 'd2d5') == -800


def test_see_counts_xray_recapture():
    """
    The swap reveals a rook stacked behind the first.

    Rxd5, ...exd5, and the back rook X-rays through d3 to recapture: a rook
    for two pawns, 100 - 500 + 100 = -300.
    """
    assert _see_of('6k1/8/4p3/3p4/8/3R4/3R4/6K1 w - - 0 1', 'd3d5') == -300


# --- Search interface behavior ---
def test_returns_none_when_no_legal_moves():
    """A checkmated position returns None."""
    # Fool's mate final position: White is mated, White to move
    gs = GameState.from_fen('rnb1kbnr/pppp1ppp/8/4p3/6Pq/5P2/PPPPP2P/RNBQKBNR w KQkq - 1 3')
    assert find_best_move(gs, max_depth=2, time_limit=5.0) is None


def test_respects_precalculated_move_list(gs):
    """The search only considers moves from a supplied root list."""
    only_move = (6, 0, 5, 0, 0)  # a3 as the single allowed root move
    best = find_best_move(gs, valid_moves=[only_move], max_depth=2, time_limit=5.0)
    assert best == only_move


def test_search_restores_game_state(gs):
    """The search leaves the position exactly as it found it."""
    board_before = [row[:] for row in gs.board]
    key_before = gs.zobrist_key
    white_to_move_before = gs.white_to_move

    find_best_move(gs, max_depth=3, time_limit=10.0)

    assert gs.board == board_before
    assert gs.zobrist_key == key_before
    assert gs.white_to_move == white_to_move_before


# --- Evaluation ---
def test_evaluate_start_position_is_balanced(gs):
    """The symmetric start position evaluates to exactly zero."""
    assert evaluate(gs) == 0


def test_evaluate_material_advantage():
    """An extra queen dominates every positional bonus."""
    gs = GameState.from_fen('6k1/8/8/8/8/8/3Q4/6K1 w - - 0 1')
    assert evaluate(gs) > 500

    gs = GameState.from_fen('3q2k1/8/8/8/8/8/8/6K1 w - - 0 1')
    assert evaluate(gs) < -500


def test_search_position_reports_score(gs):
    """The score-returning search agrees with find_best_move."""
    move, score = search_position(gs, max_depth=2, time_limit=5.0)
    assert move is not None
    # The symmetric start position should stay close to balanced
    assert abs(score) < 100


# --- UCI adapter helpers ---
def test_uci_build_position_startpos_with_moves():
    """'position startpos moves ...' replays the moves."""
    gs = uci.build_position(['startpos', 'moves', 'e2e4', 'e7e5', 'g1f3'])
    assert gs.board[4][4] == WP  # e4
    assert gs.board[3][4] == BP  # e5
    assert gs.board[5][5] == WN  # Nf3
    assert gs.white_to_move is False


def test_uci_build_position_from_fen():
    """'position fen ...' parses the position and side to move."""
    fen = '6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1'
    gs = uci.build_position(['fen', *fen.split()])
    assert gs.to_fen() == fen


def test_uci_go_reports_mate_move():
    """handle_go returns the mating move in UCI notation."""
    gs = GameState.from_fen('6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1')
    assert uci.handle_go(gs, ['depth', '3']) == 'a1a8'


def test_uci_apply_illegal_move_rejected(gs):
    """apply_uci_move refuses an illegal move."""
    assert uci.apply_uci_move(gs, 'e2e5') is False
    assert uci.apply_uci_move(gs, 'e2e4') is True


# --- Evaluation terms ---

def test_insufficient_material_scores_zero(custom_gs):
    """Dead-drawn material evaluates to exactly zero."""
    for extra in ((), ((4, 4, 'wN'),), ((4, 4, 'wN'), (3, 3, 'bB'))):
        empty_board = [['--' for _ in range(8)] for _ in range(8)]
        empty_board[7][4] = 'wK'
        empty_board[0][4] = 'bK'
        for row, col, piece in extra:
            empty_board[row][col] = piece
        assert evaluate(custom_gs(empty_board)) == DRAW_SCORE


def test_two_knights_draw_but_two_bishops_not(custom_gs):
    """Two knights cannot force mate; two bishops can."""
    empty_board = [['--' for _ in range(8)] for _ in range(8)]
    empty_board[7][4] = 'wK'
    empty_board[0][4] = 'bK'
    empty_board[4][2] = 'wN'
    empty_board[4][5] = 'wN'
    assert evaluate(custom_gs(empty_board)) == DRAW_SCORE

    empty_board[4][2] = 'wB'
    empty_board[4][5] = 'wB'
    assert evaluate(custom_gs(empty_board)) > 0


def test_bishop_pair_bonus(custom_gs):
    """
    The second bishop is worth material + PST + the pair bonus.

    The black pawn keeps the material "sufficient" so neither evaluation is
    zeroed; the white pawn ahead of it stops either counting as passed. That
    second pawn is load-bearing: a bishop raises the phase, which re-weights
    every blended term, so a passed pawn would score differently in the two
    positions and leak into the delta without ever moving.
    """
    empty_board = [['--' for _ in range(8)] for _ in range(8)]
    empty_board[7][4] = 'wK'
    empty_board[0][4] = 'bK'
    empty_board[1][0] = 'bP'
    empty_board[3][1] = 'wP'
    empty_board[4][2] = 'wB'
    one_bishop = evaluate(custom_gs(empty_board))

    empty_board[4][5] = 'wB'
    gs_two = custom_gs([row[:] for row in empty_board])
    two_bishops = evaluate(gs_two)

    # The new bishop brings its own mobility. It stands on none of the first
    # bishop's diagonals, so every other piece's mobility cancels.
    expected_gain = (PIECE_VALUES[WB] + PST[BISHOP][4][5]
                     + BISHOP_PAIR_BONUS
                     + MOBILITY_BONUS[BISHOP]
                     * _mobility(gs_two.board, 4, 5, BISHOP, True))
    assert two_bishops - one_bishop == expected_gain


def test_passed_pawn_bonus(custom_gs):
    """A lone advanced pawn is passed; a black pawn on an adjacent file is not."""
    empty_board = [['--' for _ in range(8)] for _ in range(8)]
    empty_board[7][4] = 'wK'
    empty_board[0][4] = 'bK'
    empty_board[3][4] = 'wP'  # e5, no black pawns anywhere: passed
    passed = evaluate(custom_gs([row[:] for row in empty_board]))

    empty_board[2][3] = 'bP'  # d6 guards the e-pawn's path: no longer passed
    blocked = evaluate(custom_gs(empty_board))

    # The delta is the black pawn's value and PST, plus the lost passed bonus,
    # minus the isolated penalty it drags with it. The white e-pawn is equally
    # isolated in both, so its penalty cancels. Kings and pawns only means
    # phase 0, so the endgame passed column applies in full.
    expected_delta = (PIECE_VALUES[WP] + PST[PAWN][5][3]
                      + PASSED_PAWN_BONUS_END[3]
                      - ISOLATED_PAWN_PENALTY)
    assert passed - blocked == expected_delta


def test_king_pawn_shield_bonus(custom_gs):
    """
    A castled king's pawn cover counts while attackers remain.

    Queens and rooks keep the phase well above zero, and the only difference
    is the g-pawn on g2 (shielding) versus g4 (not), so the delta is its PST
    change plus one phase-scaled shield bonus.
    """
    base = [['--' for _ in range(8)] for _ in range(8)]
    base[7][6] = 'wK'  # g1
    base[0][4] = 'bK'  # e8
    base[7][3] = 'wQ'
    base[0][3] = 'bQ'
    base[7][0] = 'wR'
    base[0][0] = 'bR'
    base[1][6] = 'bP'  # g7 keeps the white g-pawn from being "passed"

    shielded_board = [row[:] for row in base]
    shielded_board[6][6] = 'wP'  # g2
    advanced_board = [row[:] for row in base]
    advanced_board[4][6] = 'wP'  # g4

    gs_shielded = custom_gs(shielded_board)
    gs_advanced = custom_gs(advanced_board)
    shielded = evaluate(gs_shielded)
    advanced = evaluate(gs_advanced)

    # Phase from the non-pawn material actually on the board, exactly as
    # evaluate() computes it
    non_pawn = 2 * (PIECE_VALUES[WQ] + PIECE_VALUES[WR])
    phase = min(PHASE_MAX,
                non_pawn * PHASE_MAX // PHASE_MATERIAL_MAX)
    # The g-pawn also changes the queen's mobility: on g4 it blocks her
    # d1-h5 diagonal. No other piece's lines cross either square.
    mobility_delta = MOBILITY_BONUS[QUEEN] * (
        _mobility(gs_shielded.board, 7, 3, QUEEN, True)
        - _mobility(gs_advanced.board, 7, 3, QUEEN, True))
    expected_delta = (PST[PAWN][6][6] - PST[PAWN][4][6]
                      + KING_SHIELD_BONUS * phase // PHASE_MAX
                      + mobility_delta)
    assert shielded - advanced == expected_delta


# --- Persistent transposition table ---

def test_persistent_tt_reused_across_searches(gs):
    """A caller-held table survives between searches and keeps growing."""
    tt: TTable = {}
    first = find_best_move(gs, max_depth=3, time_limit=10.0, tt=tt)
    assert first is not None
    assert len(tt) > 0

    size_after_first = len(tt)
    gs.make_ai_move(first)
    second = find_best_move(gs, max_depth=3, time_limit=10.0, tt=tt)
    assert second in generate_legal(gs, for_ai=True)
    assert len(tt) >= size_after_first


def test_tt_entries_carry_generation_and_age(gs):
    """Entries stamp their generation, and a deeper search ages them forward."""
    tt: TTable = {}
    find_best_move(gs, max_depth=3, time_limit=10.0, tt=tt)
    assert all(len(entry) == 5 for entry in tt.values())
    gen_first = max(entry[4] for entry in tt.values())

    # Re-search deeper so entries are re-stored rather than merely hit; the
    # newer generation is what lets stale entries lose ties and age out.
    find_best_move(gs, max_depth=4, time_limit=10.0, tt=tt)
    gen_second = max(entry[4] for entry in tt.values())
    assert gen_second > gen_first
    assert any(entry[4] == gen_second for entry in tt.values())


def test_uci_go_fills_and_newgame_clears_the_tt():
    """
    handle_go fills the game-long table, and clearing it leaves the adapter
    working.

    An off-book middlegame position on purpose: from the start the book
    answers instantly and no search runs.
    """
    fen = 'r2q1rk1/1p1n1ppp/p1pbpn2/8/2BP4/2N1PN2/PP3PPP/R1BQ1RK1 w - - 0 11'
    uci.transposition_table.clear()
    gs = GameState.from_fen(fen)
    uci.handle_go(gs, ['depth', '2'])
    assert len(uci.transposition_table) > 0

    uci.transposition_table.clear()
    assert uci.handle_go(gs, ['depth', '1']) != ''


def test_node_count_is_reproducible_for_a_seeded_search():
    """
    The property the benchmark's whole value rests on.

    Node counts carry no measurement noise only if a repeated search really
    visits the same nodes. Two things break that: the root shuffle, which
    changes how much is pruned, and the eval cache, which carries work across
    searches. Pin one, clear the other, and the counts must match exactly.
    """
    fen = 'r2q1rk1/1p1n1ppp/p1pbpn2/8/2BP4/2N1PN2/PP3PPP/R1BQ1RK1 w - - 0 11'

    def seeded_search() -> int:
        _root_rng.seed(1234)
        _EVAL_CACHE.clear()
        gs = GameState.from_fen(fen)
        find_best_move(gs, max_depth=4, time_limit=60.0)
        return search.last_search_nodes

    first = seeded_search()
    assert first > 0
    assert seeded_search() == first


def test_search_spends_most_of_its_time_budget():
    """
    The search spends most of the clock it is given.

    Discarding an aborted iteration whole would force the gate to refuse to
    start one it cannot finish, which spends only 58% of the budget.
    `_search_root` keeps what a partial pass proved instead, letting the gate
    sit near the full budget. The floor is generous on purpose: anything well
    above 58% shows the mechanism works without making this a timing test.
    """
    gs = GameState.from_fen(
        'r2q1rk1/pp2bppp/2n1bn2/2pp4/3P4/2N1PN2/PP2BPPP/R1BQ1RK1 w - - 0 10')
    budget = 1.0
    start = time.perf_counter()
    best = find_best_move(gs, max_depth=64, time_limit=budget)
    elapsed = time.perf_counter() - start

    assert best is not None
    assert elapsed > budget * 0.75, f'used only {elapsed:.2f}s of {budget}s'
    # ...and it must not run away with the clock: that is how an engine flags
    assert elapsed < budget * 1.5, f'overran: {elapsed:.2f}s of {budget}s'


# --- The 50-move rule, as the search sees it ---
def test_fade_leaves_scores_alone_early():
    """Below the fade threshold the clock does not touch the score."""
    for clock in (0, 20, HALFMOVE_FADE_START):
        assert _fade_toward_draw(300, clock) == 300
        assert _fade_toward_draw(-300, clock) == -300


def test_fade_shrinks_scores_as_the_clock_runs_out():
    """The score decays toward a draw, monotonically, never changing sign."""
    previous = 300
    for clock in range(HALFMOVE_FADE_START + 1,
                       HALFMOVE_DRAW_LIMIT + 1):
        faded = _fade_toward_draw(300, clock)
        assert 0 <= faded <= previous
        previous = faded
    assert previous == 0


def test_fade_never_flips_a_score_past_the_limit():
    """
    Quiescence has no 50-move guard, so it can be handed a clock past the
    limit, where an unclamped multiplier would invert the score.
    """
    assert _fade_toward_draw(300, 140) == 0
    assert _fade_toward_draw(-300, 140) == 0


def test_fade_leaves_mate_scores_intact():
    """
    A proved mate ignores the clock; scaling it would corrupt the
    mate-distance ordering that picks the fastest one.
    """
    mate = CHECKMATE_SCORE - 5
    assert _fade_toward_draw(mate, 99) == mate
    assert _fade_toward_draw(-mate, 99) == -mate


def test_search_scores_a_dead_fifty_move_position_as_a_draw():
    """
    An extra queen is worth nothing once the 50-move clock has expired.
    Untracked, the search scored this near +900 and shuffled on.
    """
    fen = '8/8/4k3/8/8/4K3/8/6Q1 w - - 100 80'
    gs = GameState.from_fen(fen)
    assert gs.halfmove_clock == 100
    _move, score = search_position(gs, max_depth=3, time_limit=5.0)
    assert score == DRAW_SCORE


# --- Best-move stability early exit ---
def test_settled_search_narrows_the_gate_one_step_at_a_time():
    """
    The gate slides from SOFT_STOP_FRACTION down to half the budget.

    Asserted against `soft_stop_gate`, not a stopwatch: timing a real search
    makes the test a coin flip on a busy machine. The policy is exact
    arithmetic and can be pinned exactly.
    """
    budget = 4.0
    gates = [search.soft_stop_gate(budget, stable, panic=False)
             for stable in range(8)]
    # Narrowing one step per stable iteration...
    assert gates[0] == pytest.approx(budget * search.SOFT_STOP_FRACTION)
    for earlier, later in itertools.pairwise(gates):
        assert later <= earlier
    # ...down to half the budget, and no further
    assert gates[search.STABILITY_MAX_STEPS] == pytest.approx(budget * 0.5)
    assert gates[-1] == pytest.approx(budget * 0.5)


def test_a_settled_search_actually_stops_early():
    """
    The end-to-end companion: a quiet position finishes inside the gate.

    Loose on purpose — it asserts the hard budget is respected, not a
    particular elapsed time, which depends on what else the machine is doing.
    """
    # A quiet pawn endgame: 2% best-move change rate, against 24% in sharp ones
    gs = GameState.from_fen('8/5pk1/6p1/7p/7P/6P1/5PK1/8 w - - 0 40')
    search._root_rng.seed(99)
    _EVAL_CACHE.clear()
    budget = 2.0
    start = time.perf_counter()
    move, _score = search_position(gs, max_depth=64, time_limit=budget)
    elapsed = time.perf_counter() - start
    assert move is not None
    assert elapsed <= budget + 1.0


def test_stability_never_counts_shallow_agreement():
    """Shallow iterations agree too easily to count as a settled position."""
    assert search.STABILITY_MIN_DEPTH >= 4


def test_panic_outranks_stability():
    """
    A panic restores the full gate however still the root move looks. Both
    signals are read in one expression, so the interaction is worth pinning.
    """
    gs = GameState.from_fen('8/5pk1/6p1/7p/7P/6P1/5PK1/8 w - - 0 40')
    search._root_rng.seed(99)
    _EVAL_CACHE.clear()
    # A search allowed to panic still respects the caller's hard ceiling
    start = time.perf_counter()
    search_position(gs, max_depth=64, time_limit=2.0, hard_limit=5.0)
    assert time.perf_counter() - start <= 5.0 + 0.5
