"""The two debugging modes of `core/jit.py`, each in its own process."""
import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]

PERFT = """
from core.movegen import count_positions
from core.perft import KNOWN_COUNTS
from core.position import from_fen, is_attacked
print([count_positions(from_fen(fen), 2) for _, fen, _, _ in KNOWN_COUNTS])
"""
DEPTH_2_COUNTS = '[400, 2039, 191, 264, 1486]'


SEARCH = """
from core.engine import Engine, Limits
from core.position import from_fen
report = Engine(1).search(from_fen(), Limits(depth=2))
print(report.nodes, report.score, report.line)
"""


def run(script, **settings):
    """Run Python code with extra environment variables and return its output lines."""
    result = subprocess.run(
        [sys.executable, '-c', script], cwd=PROJECT_ROOT, env={**os.environ, **settings},
        capture_output=True, text=True, check=False, timeout=300,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()


def test_perft_with_array_bounds_checked():
    # Compile without checks first: a shared cache would hide the checked code
    script = PERFT + """
try:
    is_attacked(from_fen(), 200, 0)
    print('unchecked')
except IndexError:
    print('checked')
"""
    assert run(PERFT) == [DEPTH_2_COUNTS]
    assert run(script, NUMBA_BOUNDSCHECK='1') == [DEPTH_2_COUNTS, 'checked']


def test_perft_as_plain_python():
    script = PERFT + "print(hasattr(is_attacked, 'py_func'))"
    assert run(script, NUMBA_DISABLE_JIT='1') == [DEPTH_2_COUNTS, 'False']


def test_search_agrees_in_every_mode():
    """The second run loads the search from the cache, which can crash on its own."""
    compiled = run(SEARCH)
    assert len(compiled) == 1
    assert run(SEARCH) == compiled
    assert run(SEARCH, NUMBA_BOUNDSCHECK='1') == compiled
    assert run(SEARCH, NUMBA_DISABLE_JIT='1') == compiled
