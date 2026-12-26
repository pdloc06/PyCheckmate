"""
Search fixed positions to a fixed depth.

    uv run python -m core.tools.bench

The position total is a fingerprint: a change that should not alter play must
leave it identical. Compare times over several runs on an idle machine.
"""
from core.engine import Engine, Limits
from core.position import from_fen

BENCH_DEPTH = 7
BENCH_POSITIONS = {
    'opening': 'r1bqkb1r/pp2pppp/2np1n2/2p5/2B1P3/2N2N2/PPPP1PPP/R1BQK2R w KQkq - 0 5',
    'middlegame': 'r2q1rk1/1p1n1ppp/p1pbpn2/8/2BP4/2N1PN2/PP3PPP/R1BQ1RK1 w - - 0 11',
    'tactical': 'r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1',
    'endgame': '8/5pk1/6p1/8/8/1R6/5PPP/6K1 w - - 0 30',
}


def run_bench(engine: Engine, depth: int) -> tuple[int, float]:
    """Search every position from a clean memory; return total positions and seconds."""
    total_nodes, total_seconds = 0, 0.0
    for name, fen in BENCH_POSITIONS.items():
        engine.new_game()
        report = engine.search(from_fen(fen), Limits(depth=depth))
        assert report is not None  # every bench position has legal moves
        total_nodes += report.nodes
        total_seconds += report.seconds
        print(f'{name:<11} {report.nodes:>11,}  {report.nodes / report.seconds / 1e6:5.2f}M/s')
    print(f'{"total":<11} {total_nodes:>11,}  {total_nodes / total_seconds / 1e6:5.2f}M/s  {total_seconds:.2f}s')
    return total_nodes, total_seconds


def main() -> None:
    """Compile, then run the bench."""
    engine = Engine()
    engine.warm_up()
    run_bench(engine, BENCH_DEPTH)


if __name__ == '__main__':
    main()
