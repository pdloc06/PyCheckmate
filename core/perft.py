"""
Check the move generator against known counts and measure its speed.

    uv run python -m core.perft
"""
import time

from core.movegen import count_positions
from core.position import START_FEN, from_fen

# (name, FEN, depth, known count), from https://www.chessprogramming.org/Perft_Results
KNOWN_COUNTS = [
    ('start', START_FEN, 5, 4_865_609),
    ('kiwipete', 'r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1', 4, 4_085_603),
    ('endgame', '8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1', 6, 11_030_083),
    ('promotions', 'r3k2r/Pppp1ppp/1b3nbN/nP6/BBP1P3/q4N2/Pp1P2PP/R2Q1RK1 w kq - 0 1', 5, 15_833_292),
    ('middlegame', 'rnbq1k1r/pp1Pbppp/2p5/8/2B5/8/PPP1NnPP/RNBQK2R w KQ - 1 8', 5, 89_941_194),
]


def main() -> None:
    """Print each count, whether it is right, and the speed."""
    count_positions(from_fen(), 2)  # compile before the clock starts
    for name, fen, depth, expected in KNOWN_COUNTS:
        start = time.perf_counter()
        count = count_positions(from_fen(fen), depth)
        seconds = time.perf_counter() - start
        verdict = 'ok' if count == expected else f'WRONG, expected {expected:,}'
        print(f'{name:<11} depth {depth}  {count:>11,}  {count / seconds / 1e6:5.1f}M/s  {verdict}')


if __name__ == '__main__':
    main()
