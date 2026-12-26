"""
Measure absolute playing strength against a calibrated opponent.

Without an absolute number every claim about strength is guesswork. An early
run of 43 casual Lichess games shows the failure mode: the rating never left
the provisional 3000, matchmaking paired the bot with ~2900 opposition, and it
lost 42 of 43 — a result an 1800 engine and a 2400 engine would both produce,
so the sample could not tell them apart.

With ``UCI_LimitStrength``, Stockfish plays at a *requested* Elo (about
1320-3190), which makes it a ruler rather than an executioner. Bracketing the
level where this engine scores 50% gives a real number with a real error bar,
in an hour on one machine.

    PYTHONPATH=. uv run --no-project python -m engine.tools.calibrate
    ... -m engine.tools.calibrate --levels 1400,1800 --games 10

Read the output as a bracket, not a rating: at 20 games per level the 95% band
is about +-160 Elo — enough to tell 1500 from 2000, nowhere near enough to
tell 1800 from 1900. That is the right resolution for the question it answers,
which is what league the engine is in.
"""
import argparse
import math

from engine.tools.selfplay import DEPTH, play_game, random_opening
from engine.tools.sf_review import find_stockfish
from engine.uci_client import UciEngineClient, engine_command
import random

# Stockfish's UCI_Elo floor; below this the request is silently clamped
SF_MIN_ELO = 1320

# Coarse enough to bracket anything from "hangs pieces" to club strength
# without spending games on levels the first result already rules out
DEFAULT_LEVELS = (1320, 1600, 2000, 2400)
DEFAULT_GAMES = 20
MOVETIME = 0.5      # per move, both sides
OPENING_PLIES = 8
OPENING_SEED = 20260719


def elo_delta(score: float) -> float:
    """
    Match score -> Elo difference, by the logistic model.

    Clamped away from the infinities at 0 and 1.
    """
    clamped = min(max(score, 1e-3), 1 - 1e-3)
    return -400.0 * math.log10(1.0 / clamped - 1.0)


def spawn_stockfish(elo: int) -> UciEngineClient:
    """
    Start Stockfish pinned to `elo`; Stockfish clamps below `SF_MIN_ELO`.
    """
    engine = UciEngineClient([find_stockfish()])
    engine.set_option('Threads', 1)
    engine.set_option('Hash', 64)
    engine.set_option('UCI_LimitStrength', 'true')
    engine.set_option('UCI_Elo', max(elo, SF_MIN_ELO))
    return engine


def play_level(elo: int, games: int, movetime: float,
               engine: str | None = None) -> tuple[float, int]:
    """
    Play a match against Stockfish at one level.

    Each opening line is played twice with the colours swapped, so whatever
    advantage a random line carries is handed to each side once and cancels
    instead of becoming noise.

    Parameters
    ----------
    elo : int
        Requested Stockfish strength.
    games : int
    movetime : float
        Per-move budget, both sides.
    engine : str, optional
        Command of the engine to measure, see `engine_command`.

    Returns
    -------
    tuple of (float, int)
        Points scored by this engine, and games completed.
    """
    ours = UciEngineClient(engine_command(engine))
    theirs = spawn_stockfish(elo)
    book_rng = random.Random(OPENING_SEED)
    points = 0.0
    played = 0
    opening: list[str] = []
    try:
        for game in range(1, games + 1):
            we_are_white = game % 2 == 1
            if we_are_white:
                opening = random_opening(OPENING_PLIES, book_rng)
            white, black = ((ours, theirs) if we_are_white else (theirs, ours))
            result, plies, failure = play_game(white, black, movetime=movetime,
                                               opening=opening)
            if failure is not None:
                print(f'    game {game}: {failure}')
                continue
            played += 1
            if result in ('checkmate', 'flagged'):
                # The loser is the side to move after `plies` half-moves
                white_won = plies % 2 == 1
                we_won = white_won == we_are_white
                points += 1.0 if we_won else 0.0
                outcome = 'win' if we_won else 'loss'
            else:
                points += 0.5
                outcome = 'draw'
            print(f'    game {game:>3} ({"W" if we_are_white else "B"}): '
                  f'{result:<14} {plies:>3} plies  {outcome:<4} '
                  f'| {points:.1f}/{played}', flush=True)
    finally:
        ours.close()
        theirs.close()
    return points, played


def main() -> None:
    """Run the ladder and report an estimated rating per level."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--levels', default=','.join(str(e) for e in DEFAULT_LEVELS),
                        help='comma-separated Stockfish UCI_Elo levels')
    parser.add_argument('--games', type=int, default=DEFAULT_GAMES)
    parser.add_argument('--movetime', type=float, default=MOVETIME)
    parser.add_argument('--command', help='engine to measure (default: engine.uci)')
    args = parser.parse_args()

    levels = [int(x) for x in args.levels.split(',')]
    print(f'Calibration: {args.games} games per level at {args.movetime}s/move, '
          f'depth cap {DEPTH}\n')

    results: list[tuple[int, float, int]] = []
    for elo in levels:
        print(f'  vs Stockfish @ {elo}:')
        points, played = play_level(elo, args.games, args.movetime, args.command)
        if played:
            results.append((elo, points, played))
        print()

    print('=== strength estimate ===')
    for elo, points, played in results:
        score = points / played
        sigma = math.sqrt(max(score * (1 - score), 1e-6) / played)
        est = elo + elo_delta(score)
        low = elo + elo_delta(max(score - 2 * sigma, 1e-3))
        high = elo + elo_delta(min(score + 2 * sigma, 1 - 1e-3))
        print(f'  vs {elo:>5}: {points:5.1f}/{played:<3} ({score:5.1%})  '
              f'-> ~{est:.0f} Elo (95% {low:.0f} to {high:.0f})')
    print('\nThe levels where the score is not 0% or 100% are the informative '
          'ones;\na shutout only proves the answer lies beyond that level.')


if __name__ == '__main__':
    main()
