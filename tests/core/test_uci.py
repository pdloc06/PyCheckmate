"""The UCI adapter: parsing and the clock in-process, the protocol against a real process."""
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from core.movegen import legal_moves
from core.position import from_fen, move_to_uci, to_fen
from core.table import MATE
from core.uci import Clock, clock_limits, read_position, score_text
from engine import uci as v1

PROJECT_ROOT = Path(__file__).resolve().parents[2]
KIWIPETE = 'r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1'


# --- Parsing and the clock ---
def test_read_position():
    after_e4 = 'rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1'
    assert to_fen(read_position(['startpos', 'moves', 'e2e4'])) == after_e4
    assert to_fen(read_position(['fen', *after_e4.split()])) == after_e4
    assert to_fen(read_position(['fen', *KIWIPETE.split(), 'moves', 'e1g1'])).startswith('r3k2r')


@pytest.mark.parametrize('text', ['', 'nonsense', 'fen bad', 'startpos moves e2e5'])
def test_bad_position_is_refused(text):
    with pytest.raises(ValueError):
        read_position(text.split())


@pytest.mark.parametrize(('score', 'text'), [
    (35, 'cp 35'), (-120, 'cp -120'),
    (MATE - 1, 'mate 1'), (MATE - 3, 'mate 2'), (-MATE + 2, 'mate -1'), (-MATE + 4, 'mate -2'),
])
def test_score_text(score, text):
    assert score_text(score) == text


@pytest.mark.parametrize('remaining_ms', [300_000, 60_000, 24_000, 9_000])
@pytest.mark.parametrize('moves_played', [0, 20, 60])
def test_clock_budget_matches_v1(remaining_ms, moves_played):
    budget, longest = clock_limits(Clock(remaining_ms / 1000, 2.0, 300.0), moves_played, 0.15)
    assert budget == pytest.approx(v1.clock_move_budget(remaining_ms, 2000, moves_played, 300.0))
    assert longest >= budget


def test_last_second_lasts_for_a_long_ending():
    """150 moves without increment, each using all it may plus 1 ms of delay."""
    remaining = 1.5
    for _ in range(150):
        remaining -= clock_limits(Clock(remaining, 0.0, 60.0), 100, 0.15)[1] + 0.001
        assert remaining > 0


def test_increment_is_not_spent_in_advance():
    assert clock_limits(Clock(0.5, 2.0, 180.0), 40, 0.15)[1] <= 0.25


def test_moves_to_go_is_respected():
    few, _ = clock_limits(Clock(60.0, 0.0, 300.0, moves_to_go=5), 0, 0.15)
    many, _ = clock_limits(Clock(60.0, 0.0, 300.0, moves_to_go=40), 0, 0.15)
    assert few == pytest.approx((60 - 1.15) / 5)
    assert many < few


# --- The protocol ---
class Conversation:
    """A running engine process."""

    def __init__(self):
        self.process = subprocess.Popen(
            [sys.executable, '-m', 'core.uci'], cwd=PROJECT_ROOT, text=True, bufsize=1,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        )
        assert self.process.stdin and self.process.stdout
        self.stdin, self.stdout = self.process.stdin, self.process.stdout
        # A missing answer would block forever, so the process dies first
        self.watchdog = threading.Timer(120, self.process.kill)
        self.watchdog.start()

    def send(self, *commands):
        for command in commands:
            self.stdin.write(command + '\n')

    def read_until(self, start):
        """Return every line up to the first that begins with `start`."""
        lines: list[str] = []
        while not lines or not lines[-1].startswith(start):
            line = self.stdout.readline()
            assert line, f'the engine ended without {start!r} after {lines[-3:]}'
            lines.append(line.strip())
        return lines


@pytest.fixture(scope='module')
def running():
    conversation = Conversation()
    conversation.send('uci', 'isready')
    conversation.read_until('readyok')
    yield conversation
    conversation.send('quit')
    assert conversation.process.wait(timeout=10) == 0
    conversation.watchdog.cancel()


@pytest.fixture
def talk(running):
    running.send('ucinewgame', 'position startpos')
    return running


def best_move(lines):
    return lines[-1].split()[1]


def test_identifies_itself(talk):
    talk.send('uci')
    lines = talk.read_until('uciok')
    assert lines[0].startswith('id name PyCheckmate')
    assert any(line.startswith('option name Hash type spin') for line in lines)
    assert any(line.startswith('option name Move Overhead type spin') for line in lines)


@pytest.mark.parametrize('go', [
    'go depth 4', 'go nodes 3000', 'go movetime 100', 'go wtime 3000 btime 3000 winc 100 binc 100',
    'go wtime 3000 btime 3000 movestogo 3', 'go depth 3 wtime 100 btime 100',
])
def test_every_limit_gives_a_legal_move(talk, go):
    talk.send(f'position fen {KIWIPETE}', go)
    move = best_move(talk.read_until('bestmove'))
    assert move in {move_to_uci(legal) for legal in legal_moves(from_fen(KIWIPETE))}


def test_info_has_a_full_line(talk):
    talk.send('go depth 5')
    lines = talk.read_until('bestmove')
    last = lines[-2].split()
    assert last[:3] == ['info', 'depth', '5']
    assert {'score', 'nodes', 'nps', 'time', 'pv'} <= set(last)
    line = last[last.index('pv') + 1:]
    assert len(line) >= 5
    assert line[0] == best_move(lines)


def test_infinite_waits_for_stop_and_answers_fast(talk):
    talk.send(f'position fen {KIWIPETE}', 'go infinite')
    time.sleep(0.5)
    talk.send('isready')
    assert not any(line.startswith('bestmove') for line in talk.read_until('readyok'))
    started = time.perf_counter()
    talk.send('stop')
    talk.read_until('bestmove')
    assert time.perf_counter() - started < 0.1


def test_infinite_holds_a_finished_search(talk):
    talk.send('position fen 7k/5Q2/6K1/8/8/8/8/8 b - - 0 1', 'go infinite')
    time.sleep(0.2)
    talk.send('isready')
    assert talk.read_until('readyok') == ['readyok']
    talk.send('stop')
    assert talk.read_until('bestmove') == ['bestmove 0000']


def test_searchmoves(talk):
    talk.send('go depth 3 searchmoves a2a3 h2h3')
    assert best_move(talk.read_until('bestmove')) in ('a2a3', 'h2h3')
    talk.send('go searchmoves a2a3 depth 3')
    assert best_move(talk.read_until('bestmove')) == 'a2a3'


@pytest.mark.parametrize('bad', ['go searchmoves e2e5', 'go depth many'])
def test_bad_go_is_answered(talk, bad):
    talk.send(bad)
    assert talk.read_until('bestmove')[-1] == 'bestmove 0000'


def test_rejected_position_is_not_searched(talk):
    talk.send('position startpos moves e2e5', 'go depth 2')
    lines = talk.read_until('bestmove')
    assert lines[0].startswith('info string illegal move')
    assert lines[-1] == 'bestmove 0000'


def test_options(talk):
    talk.send('setoption name Hash value 8', 'setoption name Move Overhead value 50', 'isready')
    assert talk.read_until('readyok') == ['readyok']
    talk.send('setoption name Nonsense value 1', 'isready')
    assert talk.read_until('readyok')[0].startswith('info string unknown option')
    talk.send('go depth 3')
    talk.read_until('bestmove')


def test_mate_is_reported_in_moves(talk):
    talk.send('position fen 6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1', 'go depth 3')
    lines = talk.read_until('bestmove')
    assert 'score mate 1' in lines[-2]
    assert best_move(lines) == 'd1d8'
