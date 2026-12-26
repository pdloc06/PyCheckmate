"""The compiled search, through the `Engine` class."""
import threading
import time

import numpy as np
import pytest

from core.engine import Engine, Limits, Report
from core.evaluate import evaluate
from core.movegen import legal_moves, parse_uci_move, play_uci_move
from core.position import copy_position, from_fen, in_check, make_move, move_to_uci, to_fen, unmake_move
from core.search import INFINITY, NO_NODE_LIMIT, NODE_LIMIT, create_memory, negamax, quiescence
from core.table import MATE, create_table
from tests.core.random_games import random_positions

KIWIPETE = 'r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1'


@pytest.fixture(scope='module')
def shared_engine():
    return Engine(hash_megabytes=16)


@pytest.fixture
def engine(shared_engine):
    shared_engine.new_game()
    return shared_engine


def search(engine, fen, **limits):
    return engine.search(from_fen(fen), Limits(**limits))


@pytest.mark.parametrize(('fen', 'plies', 'first_move'), [
    pytest.param('6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1', 1, 'd1d8', id='mate in 1'),
    pytest.param('r2qkb1r/pp2nppp/3p4/2pNN1B1/2BnP3/3P4/PPP2PPP/R2bK2R w KQkq - 1 1', 3, 'd5f6', id='mate in 2'),
    pytest.param('r1b1kb1r/pppp1ppp/5q2/4n3/3KP3/2N3PN/PPP4P/R1BQ1B1R b kq - 0 1', 5, 'f8c5', id='mate in 3'),
])
def test_finds_mate(engine, fen, plies, first_move):
    report = search(engine, fen, depth=plies + 1)
    assert report.score == MATE - plies
    assert move_to_uci(report.line[0]) == first_move
    assert len(report.line) == plies
    position = from_fen(fen)
    for move in report.line:
        make_move(position, move)
    assert in_check(position) and not legal_moves(position)


def test_no_legal_moves(engine):
    assert search(engine, '7k/5Q2/6K1/8/8/8/8/8 b - - 0 1', depth=3) is None


def test_avoids_stalemate(engine):
    """Qf7 would be stalemate; a queen up must score as winning."""
    report = search(engine, '7k/8/6K1/8/8/8/8/5Q2 w - - 0 1', depth=4)
    assert report.score > MATE - 10


def new_search():
    """Return the memory and stop switch that the compiled functions need."""
    memory = create_memory()
    memory.counters[NODE_LIMIT] = NO_NODE_LIMIT
    return memory, np.zeros(1, dtype=np.int64)


def full_width(position, memory, stop, depth, ply):
    """Score a position by trying every move, with no pruning."""
    moves = legal_moves(position)
    if not moves:
        return ply - MATE if in_check(position) else 0
    if depth == 0:
        return quiescence(position, memory, stop, -INFINITY, INFINITY, ply)
    best = -INFINITY
    for move in moves:
        make_move(position, move)
        best = max(best, -full_width(position, memory, stop, depth - 1, ply + 1))
        unmake_move(position)
    return best


def test_pruning_does_not_change_the_score():
    """Alpha-beta is only a shortcut, so it must agree with trying everything."""
    memory, stop = new_search()
    checked = 0
    for number, position in enumerate(random_positions(games=3, plies=60, seed=8)):
        if number % 6 == 0:
            # Read from FEN it has no past, so nothing can repeat within two plies
            fresh = from_fen(to_fen(position))
            score = negamax(fresh, create_table(1), memory, stop, 2, -INFINITY, INFINITY, 1)
            assert score == full_width(fresh, memory, stop, 2, 1), to_fen(position)
            checked += 1
    assert checked >= 20


def test_table_does_not_change_the_answer():
    """
    Ask "is it better than X?" for many X, sharing one table.

    An answer stored for one X only bounds the score, so using it as the exact
    score for another X gives wrong answers.
    """
    memory, stop = new_search()
    for number, position in enumerate(random_positions(games=3, plies=60, seed=10)):
        if number % 4:
            continue
        fresh = from_fen(to_fen(position))
        score = negamax(fresh, create_table(1), memory, stop, 2, -INFINITY, INFINITY, 1)
        table = create_table(1)
        for distance in (600, 300, 100, 50, 20, 5, 0):
            for alpha in (score + distance, score - distance - 1):
                answer = negamax(fresh, table, memory, stop, 2, alpha, alpha + 1, 1)
                assert (answer > alpha) == (score > alpha), (to_fen(position), distance)


@pytest.mark.parametrize(('fen', 'gains'), [
    pytest.param('4k3/2p5/3p4/8/8/3Q4/8/4K3 w - - 0 1', False, id='defended pawn'),
    pytest.param('4k3/8/3p4/8/8/3Q4/8/4K3 w - - 0 1', True, id='free pawn'),
])
def test_quiescence_plays_exchanges_out(fen, gains):
    position = from_fen(fen)
    memory, stop = new_search()
    score = quiescence(position, memory, stop, -INFINITY, INFINITY, 1)
    assert (score > evaluate(position)) == gains


def test_quiescence_tries_quiet_moves_out_of_check():
    """Only king moves escape here; looking at captures alone would see a mate."""
    position = from_fen('4k3/8/8/8/8/8/8/r3K3 w - - 0 1')
    memory, stop = new_search()
    assert quiescence(position, memory, stop, -INFINITY, INFINITY, 1) > -1000


def test_line_is_playable(engine):
    for position in random_positions(games=2, plies=50, seed=9):
        report = engine.search(position, Limits(depth=3))
        after = copy_position(position)
        for move in report.line:
            assert move in legal_moves(after)
            make_move(after, move)


def test_same_total_twice(engine):
    first = search(engine, KIWIPETE, depth=5)
    engine.new_game()
    second = search(engine, KIWIPETE, depth=5)
    assert (first.nodes, first.score, first.line) == (second.nodes, second.score, second.line)


def test_position_is_left_unchanged(engine):
    position = from_fen(KIWIPETE)
    before = copy_position(position)
    engine.search(position, Limits(depth=4))
    engine.search(position, Limits(nodes=5000))
    for actual, expected in zip(position, before, strict=True):
        np.testing.assert_array_equal(actual, expected)


# --- Draws ---
def test_takes_a_perpetual_check_when_losing(engine):
    fen = '6k1/5p1p/8/7Q/8/8/qr4PP/7K w - - 0 1'
    assert evaluate(from_fen(fen)) < -300
    assert search(engine, fen, depth=8).score == 0


def test_repeated_position_scores_as_a_draw():
    position = from_fen('4k3/8/8/8/8/8/8/Q3K3 w - - 0 1')
    for move in ('a1a2', 'e8e7', 'a2a1', 'e7e8'):
        play_uci_move(position, move)
    memory, stop = new_search()
    assert negamax(position, create_table(1), memory, stop, 3, -INFINITY, INFINITY, 1) == 0


def test_stalemate_scores_as_a_draw():
    position = from_fen('7k/5Q2/6K1/8/8/8/8/8 b - - 0 1')
    memory, stop = new_search()
    assert negamax(position, create_table(1), memory, stop, 2, -INFINITY, INFINITY, 1) == 0


def test_fifty_move_rule(engine):
    """The 100th quiet move draws, not the 99th, and a mating move still wins."""
    assert search(engine, '4k3/8/8/8/8/8/8/R3K3 w - - 99 80', depth=1).score == 0
    assert search(engine, '4k3/8/8/8/8/8/8/R3K3 w - - 98 80', depth=1).score > 300
    mate = search(engine, '6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 99 80', depth=3)
    assert mate.score == MATE - 1


# --- Limits ---
def test_node_limit(engine):
    assert search(engine, KIWIPETE, nodes=20_000).nodes <= 20_000


def test_interrupted_depth_keeps_the_finished_move(engine):
    reports: list[Report] = []
    last = engine.search(from_fen(KIWIPETE), Limits(nodes=50_000), reports.append)
    assert last == reports[-1]


def test_search_stopped_before_it_starts_still_gives_a_legal_move(engine):
    limits = Limits()
    limits.stop()
    position = from_fen(KIWIPETE)
    assert engine.search(position, limits).line[0] in legal_moves(position)


def test_fixed_time_is_used_and_kept(engine):
    engine.warm_up()
    started = time.perf_counter()
    search(engine, KIWIPETE, seconds=0.3)
    assert 0.25 < time.perf_counter() - started < 0.6


def test_stop_from_another_thread(engine):
    engine.warm_up()
    limits = Limits()
    thread = threading.Thread(target=engine.search, args=(from_fen(KIWIPETE), limits))
    thread.start()
    time.sleep(0.3)
    started = time.perf_counter()
    limits.stop()
    thread.join()
    assert time.perf_counter() - started < 0.1


def test_root_moves(engine):
    position = from_fen('6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1')
    only = [parse_uci_move(position, 'h2h3')]
    assert engine.search(position, Limits(depth=3, root_moves=only)).line[0] == only[0]


def test_only_move_is_instant_on_a_clock_but_searched_in_analysis(engine):
    """A game review needs the real score, so only a clock may cut it short."""
    fen = '7k/8/8/8/8/7r/8/r6K w - - 0 1'
    assert len(legal_moves(from_fen(fen))) == 1
    assert search(engine, fen, depth=4, clock_budget=5.0).depth == 1
    assert search(engine, fen, depth=4).depth == 4
