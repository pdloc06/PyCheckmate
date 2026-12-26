"""
Self-play smoke test: two engine processes play full games against each other.

The integration counterpart to perft. Perft proves move *generation* correct in
isolation; this proves whole *games* hold together — the UCI round-trip, the
search, make/unmake, the special moves, and draw detection, all at once, over
hundreds of moves, exactly as lichess-bot drives the engine online.

It spawns real `engine.uci` subprocesses, so anything that breaks here breaks
online. The driver is the referee: it holds the authoritative `GameState`, asks
the side to move for its move, and fails loudly on an illegal one or a crash.
Games vary between runs because the search shuffles equal-scoring root moves,
so no opening book is needed to avoid replaying one game 20 times.

    uv run --no-project python -m engine.tools.selfplay        # 20 games
    uv run --no-project python -m engine.tools.selfplay 5
    ... -m engine.tools.selfplay 5 --command ".venv/bin/python -m core.uci"   # v2

Exits non-zero on any illegal move or crash, so it doubles as a pre-deploy
assertion.
"""
import argparse
import random
import sys
import time

from engine.board import GameState, Move
from engine.uci import clock_move_budget
from engine.uci_client import (
    EngineClientError,
    UciEngineClient,
    engine_command,
)
from engine.movegen import generate_legal


# MAX_PLIES bounds one game. Draw detection already ends games, but the cap
# guarantees termination even if both engines shuffle forever.
#
# DEPTH sits above what the budget can reach, so the clock is the only binding
# constraint. A tighter cap looks like a harmless safety net and is not: at
# 0.2s, depth 6 completes naturally in most endgames, leaving the engine idle
# on the rest of its time. A faster engine then has nowhere to spend the
# speed, so speed work reads as 0 Elo however much it helps.
DEFAULT_GAMES = 20
MOVETIME = 0.1   # seconds per move
DEPTH = 64       # ply cap set above the budget's reach; the clock binds
MAX_PLIES = 300
BOOK_ATTEMPTS = 100  # redraws before giving up on a random opening


def random_opening(plies: int, rng: random.Random) -> list[str]:
    """
    A random legal opening line, as UCI move strings.

    Gives a *pair* of games a shared starting position. The line need not be
    balanced or sensible — the pair plays it from both sides, so any advantage
    is handed to each engine once and cancels. It must be legal and
    *unfinished*, so both games start from a position with moves left.

    Parameters
    ----------
    plies : int
        Half-moves to play out.
    rng : random.Random
        Seeded, so a match's openings are reproducible.

    Notes
    -----
    Random play really does stumble into finished games: 8 plies can produce
    Fool's Mate. Such a line hands both halves of the pair a result neither
    engine played, so it is redrawn rather than truncated — truncating leaves
    the position one move short of a mate both engines would simply play.
    """
    for _ in range(BOOK_ATTEMPTS):
        gs = GameState()
        line: list[str] = []
        for _ in range(plies):
            moves = generate_legal(gs)
            if not moves or gs.is_stalemate:
                break            # dead line: redraw
            move = rng.choice(moves)
            line.append(move.get_uci_notation())
            gs.make_move(move, annotate=False)
        if len(line) == plies and generate_legal(gs) and not gs.is_stalemate:
            return line
    raise RuntimeError(
        f'could not draw a live {plies}-ply opening in {BOOK_ATTEMPTS} attempts')


def play_game(white: UciEngineClient, black: UciEngineClient,
              depth: int = DEPTH, movetime: float = MOVETIME,
              clock: tuple[float, float] | None = None,
              opening: list[str] | None = None) -> tuple[str, int, str | None]:
    """
    Play one game between two engine clients, refereeing every move.

    The driver holds the only authoritative `GameState`. Each ply it asks the
    side to move for its move — sending the full move list, so the engine
    replays the game and keeps its repetition history — then checks it against
    the legal moves before applying it.

    Parameters
    ----------
    white, black : UciEngineClient
        The two subprocesses. Both get `new_game()` here, so each starts with
        a cleared transposition table.
    depth : int
        Ply cap; the clock normally stops the search first.
    movetime : float
        Per-move budget. Ignored when `clock` is given.
    clock : tuple of (float, float), optional
        `(base, increment)` for a *simulated game clock*. The referee then
        budgets each move with `clock_move_budget`, the same formula used
        online, charges the wall time actually spent, credits the increment,
        and rules `'flagged'` the moment a side runs out. That is what makes
        time management measurable: banking budget buys depth later, and
        overspending loses on time, exactly as on Lichess.
    opening : list of str, optional
        Moves to replay before either engine searches, so two games can share
        a start with the colours swapped. Book moves cost no clock time, as on
        Lichess, but do count toward the played total that ages the budget.

    Returns
    -------
    tuple of (str, int, str or None)
        `(result, plies, failure)`. `result` is 'checkmate', 'draw/stalemate',
        'move-cap', 'bad-opening', or 'flagged'. For 'checkmate' and
        'flagged' the loser is the side to move after `plies` half-moves.
        `failure` is None on a clean game, else a description of the illegal
        move or crash that aborted it, with `result` naming its category.
    """
    white.new_game()
    black.new_game()

    gs = GameState()
    played: list[str] = []
    # Simulated clocks, meaningful only in clock mode
    remaining = [clock[0], clock[0]] if clock else [0.0, 0.0]

    # Replay the shared opening, if this game is half a colour-reversed pair.
    # It goes through the same referee path as a searched move, so an illegal
    # book line fails here rather than desynchronising the boards.
    for uci_move in opening or ():
        book_legal = {m.get_uci_notation(): m for m in generate_legal(gs)}
        if uci_move not in book_legal:
            return ('bad-opening', len(played),
                    f'opening move {uci_move!r} is not legal after {played}')
        gs.make_move(book_legal[uci_move], annotate=False)
        played.append(uci_move)

    while True:
        moves = generate_legal(gs)  # UI path: sets the in_check and stalemate flags
        if gs.is_checkmate:
            return ('checkmate', len(played), None)
        if gs.is_stalemate:         # stalemate, 50-move rule or threefold
            return ('draw/stalemate', len(played), None)
        if len(played) >= MAX_PLIES:
            return ('move-cap', len(played), None)

        engine = white if gs.white_to_move else black
        side = 'White' if gs.white_to_move else 'Black'
        mover = 0 if gs.white_to_move else 1

        if clock:
            # Half the plies are this side's, which ages the budget
            budget = clock_move_budget(int(remaining[mover] * 1000),
                                       int(clock[1] * 1000),
                                       len(played) // 2)
            started = time.monotonic()
        else:
            budget = movetime

        try:
            uci = engine.search_from_moves(played, depth, budget)
        except EngineClientError as exc:
            return ('crash', len(played), f'{side} engine crashed after {played}: {exc}')

        if clock:
            # Charge real wall time, credit the increment, and flag *before*
            # recording the move, so the loser is the side to move at `plies`
            # — the same parity rule as checkmate.
            remaining[mover] -= time.monotonic() - started
            if remaining[mover] <= 0:
                return ('flagged', len(played), None)
            remaining[mover] += clock[1]

        legal: dict[str, Move] = {m.get_uci_notation(): m for m in moves}
        if uci not in legal:
            return ('illegal', len(played),
                    f'{side} played illegal {uci!r}; legal: {sorted(legal)} after {played}')

        gs.make_move(legal[uci], annotate=False)
        played.append(uci)


def main() -> None:
    """Play the games; exit non-zero on any illegal move or crash."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('games', type=int, nargs='?', default=DEFAULT_GAMES)
    parser.add_argument('--command', help='engine command (default: engine.uci)')
    args = parser.parse_args()
    games = args.games

    # Two real subprocesses, PyPy when available, reused across all games so
    # the JIT stays warm
    command = engine_command(args.command)
    print(f'Engine command: {" ".join(command)}')
    print(f'Playing {games} games at {MOVETIME}s/move (depth cap {DEPTH})\n')

    white = UciEngineClient(command)
    black = UciEngineClient(command)

    failures: list[str] = []
    try:
        for i in range(1, games + 1):
            result, plies, failure = play_game(white, black)
            status = 'ok' if failure is None else 'FAIL'
            print(f'game {i:>3}: {result:<14} {plies:>3} plies  [{status}]')
            if failure is not None:
                failures.append(f'game {i}: {failure}')
                # A crash leaves the pipes in an unknown state, so stop
                # rather than cascade misleading failures
                if result == 'crash':
                    break
    finally:
        white.close()
        black.close()

    print()
    if failures:
        print(f'FAIL: {len(failures)} game(s) with illegal moves or crashes:')
        for line in failures:
            print(f'  - {line}')
        sys.exit(1)
    print(f'PASS: {games} games, 0 illegal moves, 0 crashes')


if __name__ == '__main__':
    main()
