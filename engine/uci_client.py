"""
Client side of the UCI protocol: run the engine as a separate process.

The GUI must stay on CPython (pygame has no PyPy wheels), but the engine is
pure stdlib, so it can run under PyPy, where the JIT is worth ~1.3x on the
search and ~2.3x on move generation alone. This module spawns `engine.uci`
under the best interpreter it can find and talks UCI to it — the same path
the Lichess bridge uses, so the GUI exercises exactly the code the bot does.

The subprocess is kept alive between moves on purpose: PyPy's JIT compiles the
hot loops during the first searches, and later moves get the warmed-up speed.
"""
import shlex
import shutil
import subprocess
import sys
import threading
from pathlib import Path

# `python -m engine.uci` needs the project root as its working directory.
# Resolved absolutely, so the GUI's own cwd does not matter.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
UCI_MODULE_ARGS = ['-m', 'engine.uci']

# Added to the movetime before the engine counts as unresponsive; protocol
# handshakes use it directly.
RESPONSE_GRACE = 5.0

# A fixed-depth analysis has no movetime to derive a deadline from, and a deep
# Stockfish search can legitimately take a while.
ANALYSIS_TIMEOUT = 120.0


class EngineClientError(Exception):
    """Raised when the engine process dies or breaks protocol."""


def resolve_engine_command() -> list[str] | None:
    """
    Find the best interpreter to host the engine: PyPy on PATH, then a
    uv-managed PyPy (which uv keeps off PATH).

    Returns
    -------
    list[str] | None
        The command vector, or None when only CPython exists — callers should
        then search in-process rather than pay subprocess overhead for the
        same speed.
    """
    pypy = shutil.which('pypy3') or shutil.which('pypy')
    if pypy:
        return [pypy, *UCI_MODULE_ARGS]

    if shutil.which('uv'):
        try:
            found = subprocess.run(
                ['uv', 'python', 'find', 'pypy'],
                capture_output=True, text=True, timeout=10, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        path = found.stdout.strip()
        if found.returncode == 0 and path:
            return [path, *UCI_MODULE_ARGS]

    return None


def engine_command(command: str | None, checkout: str | Path = PROJECT_ROOT) -> list[str]:
    """
    The command that starts an engine, for the measuring tools.

    Parameters
    ----------
    command : str or None
        A shell-style command, such as `.venv/bin/python -m core.uci`. A
        relative program path is looked up in `checkout`, so each version runs
        on its own interpreter. None means this engine, under PyPy if possible.
    checkout : str or Path
        The folder the engine runs in.
    """
    if command is None:
        return resolve_engine_command() or [sys.executable, *UCI_MODULE_ARGS]
    program, *arguments = shlex.split(command)
    if '/' in program:
        program = str(Path(checkout).resolve() / program)
    return [program, *arguments]


class UciEngineClient:
    """
    A persistent UCI engine subprocess with a blocking search interface.

    All protocol I/O runs under one lock, so a request issued while a stale
    search is still finishing waits its turn and the pipe never interleaves
    two conversations.

    Parameters
    ----------
    command : list[str]
        Interpreter plus module args.
    cwd : str, optional
        Working directory. Defaults to this repo's root; pointing it at
        another checkout runs *that* checkout's engine, which is how
        `engine.tools.sprt` pits two versions against each other.

    Raises
    ------
    EngineClientError
        Cannot spawn, or fails the UCI handshake.
    """

    def __init__(self, command: list[str], cwd: str | None = None) -> None:
        self.command = command
        self._lock = threading.Lock()
        try:
            self._proc = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                cwd=cwd or PROJECT_ROOT,
                text=True,
                bufsize=1,  # line-buffered: every protocol line flushes
            )
        except OSError as exc:
            raise EngineClientError(f'could not spawn engine: {exc}') from exc

        # UCI handshake: identify, then wait until ready
        with self._lock:
            self._send('uci')
            self._read_until('uciok')
            self._send('isready')
            self._read_until('readyok')

    def _send(self, line: str) -> None:
        """Write one protocol line; the caller holds the lock."""
        if self._proc.poll() is not None or self._proc.stdin is None:
            raise EngineClientError('engine process is not running')
        try:
            self._proc.stdin.write(line + '\n')
            self._proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise EngineClientError(f'engine pipe closed: {exc}') from exc

    def _read_until(self, prefix: str) -> str:
        """Read lines until one starts with `prefix`, and return it."""
        if self._proc.stdout is None:
            raise EngineClientError('engine has no stdout pipe')
        while True:
            line = self._proc.stdout.readline()
            if line == '':  # EOF: the engine died mid-conversation
                raise EngineClientError('engine process closed its output')
            line = line.strip()
            if line.startswith(prefix):
                return line

    def new_game(self) -> None:
        """Start a fresh game, clearing the engine's search state."""
        with self._lock:
            self._send('ucinewgame')
            self._send('isready')
            self._read_until('readyok')

    def search_from_moves(
        self, uci_moves: list[str], depth: int, movetime: float
    ) -> str:
        """
        Search the position reached from the start via `uci_moves`.

        Sending the whole move list rather than a FEN lets the engine replay
        the game and keep its repetition history accurate.

        Parameters
        ----------
        uci_moves : list[str]
            Every move played so far, in UCI notation.
        depth : int
            Maximum depth in plies.
        movetime : float
            Soft limit in seconds.

        Returns
        -------
        str
            The best move in UCI notation.

        Raises
        ------
        EngineClientError
            Busy past its deadline, dead, or no playable move.
        """
        # A stale search may still hold the lock, but it can only run for
        # `movetime`, so a bounded wait is safe. Failing means the engine is
        # wedged and the caller falls back to the in-process search.
        if not self._lock.acquire(timeout=movetime + RESPONSE_GRACE):
            raise EngineClientError('engine is busy past its deadline')
        try:
            position = 'position startpos'
            if uci_moves:
                position += ' moves ' + ' '.join(uci_moves)
            self._send(position)
            self._send(f'go depth {depth} movetime {int(movetime * 1000)}')
            reply = self._read_until('bestmove')
        finally:
            self._lock.release()

        parts = reply.split()
        if len(parts) < 2 or parts[1] in ('(none)', '0000'):
            raise EngineClientError(f'engine returned no move: {reply!r}')
        return parts[1]

    def analyse(self, uci_moves: list[str], depth: int) -> tuple[str, int, bool]:
        """
        Search a position and return the score as well as the best move.

        `search_from_moves` keeps only `bestmove`, which is all a player
        needs; an analyst needs the evaluation, so this keeps the last score
        reported before the engine committed. Written for driving Stockfish
        (`engine.tools.sf_review`), but it is plain UCI.

        Parameters
        ----------
        uci_moves : list[str]
            Every move from the start to the position being analysed.
        depth : int
            Fixed depth — reproducible across runs and machines in a way time
            is not.

        Returns
        -------
        tuple of (str, int, bool)
            `(best_move, score, is_mate)`. `score` is centipawns from the side
            to move's view, or moves-to-mate when `is_mate`. Converting to a
            common perspective is the caller's job.

        Raises
        ------
        EngineClientError
            The engine died or reported no score.
        """
        if not self._lock.acquire(timeout=ANALYSIS_TIMEOUT):
            raise EngineClientError('engine is busy past its deadline')
        try:
            position = 'position startpos'
            if uci_moves:
                position += ' moves ' + ' '.join(uci_moves)
            self._send(position)
            self._send(f'go depth {depth}')

            # The last score before `bestmove` is the deepest iteration's
            score: int | None = None
            is_mate = False
            if self._proc.stdout is None:
                raise EngineClientError('engine has no stdout pipe')
            while True:
                line = self._proc.stdout.readline()
                if line == '':
                    raise EngineClientError('engine process closed its output')
                line = line.strip()
                if line.startswith('bestmove'):
                    break
                if ' score ' in line:
                    parts = line.split()
                    kind = parts[parts.index('score') + 1]
                    value = int(parts[parts.index('score') + 2])
                    score, is_mate = value, kind == 'mate'
        finally:
            self._lock.release()

        if score is None:
            raise EngineClientError(f'engine reported no score: {line!r}')
        parts = line.split()
        best = parts[1] if len(parts) > 1 else '0000'
        return best, score, is_mate

    def set_option(self, name: str, value: str | int) -> None:
        """Set a UCI option, e.g. Stockfish's ``Threads`` or ``Hash``."""
        with self._lock:
            self._send(f'setoption name {name} value {value}')
            self._send('isready')
            self._read_until('readyok')

    def close(self) -> None:
        """Shut the engine down: `quit` first, kill if it will not go."""
        if self._proc.poll() is None:
            try:
                self._send('quit')
                self._proc.wait(timeout=RESPONSE_GRACE)
            except (EngineClientError, subprocess.TimeoutExpired):
                self._proc.kill()
