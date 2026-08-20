"""
Build the engine's opening book from a PGN corpus.

Without a book the engine has no theory at all: from the start position it
searches, which is slow (the tree is at its widest) and blind (opponents have
*memorised* these positions while the engine rederives them). A book plays a
move strong games actually chose, instantly, and hands over to the search only
once the game leaves known theory.

This replays the first `MAX_PLIES` half-moves of each game and tallies how
often each move was played *from each position*. Positions are keyed by the
same Zobrist key the search maintains, so the runtime lookup is one dict probe.
A move's tally becomes its weight, and the runtime pick is weighted-random,
which favours the mainline while varying enough that an opponent cannot
trivially prepare.

Two filters keep the book small and sound:

- `MIN_POS`: keep a position only if this many games reached it, so play is
  never seeded from a line one or two games tried.
- `MIN_MOVE`: within a kept position, drop a move seen fewer times than this
  as noise — a blunder, a transcription slip.

The corpus is the Lichess Elite Database (2400+ rated), not committed at 100+
MB; the tool prints the download line if it is missing. The *output* is small
enough to commit, so the engine ships with its book.

    PYTHONPATH=. uv run --no-project -p pypy3.11 python -m engine.tools.build_book
"""
import argparse
import json
import sys
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from collections.abc import Iterator

from engine.board import GameState
from engine.pgn import PgnError, parse_pgn, san_to_move

# Repo root: engine/tools/build_book.py -> PyCheckmate/
REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUT = REPO_ROOT / 'books' / 'book.json'

DATA_DIR = Path.home() / '.local' / 'share' / 'pycheckmate'
DEFAULT_PGN = DATA_DIR / 'lichess_elite.zip'

# 16 plies = 8 full moves: far enough to hand the search a familiar middlegame
MAX_PLIES = 16
# Games that must reach a position for it to be kept
MIN_POS = 8
# Times a move must appear within a kept position to be offered
MIN_MOVE = 2


def iter_games(lines: Iterator[str]) -> Iterator[str]:
    """
    Split a stream of PGN lines into individual games.

    A new game starts at an `[Event ...]` tag once the previous game's
    movetext has been seen — the one boundary that survives the blank-line
    inconsistencies real PGN dumps are full of.

    Yields
    ------
    str
        One game's text, headers and movetext.
    """
    buf: list[str] = []
    seen_moves = False
    for line in lines:
        if line.startswith('[Event ') and seen_moves:
            yield '\n'.join(buf)
            buf = []
            seen_moves = False
        buf.append(line)
        if line and not line.startswith('['):
            seen_moves = True
    if buf:
        yield '\n'.join(buf)


def open_corpus(path: Path) -> Iterator[str]:
    """
    Yield the lines of a PGN corpus, reading a `.zip` member in place.

    Parameters
    ----------
    path : Path
        A `.pgn`, or a `.zip` whose first `.pgn` member is the corpus.
    """
    if path.suffix == '.zip':
        with zipfile.ZipFile(path) as zf:
            member = next(n for n in zf.namelist() if n.endswith('.pgn'))
            with zf.open(member) as binary:
                for raw in binary:
                    yield raw.decode('utf-8', 'replace').rstrip('\n')
    else:
        with path.open(encoding='utf-8', errors='replace') as text:
            for line in text:
                yield line.rstrip('\n')


def tally(path: Path, max_games: int) -> dict[int, Counter[str]]:
    """
    Tally the move each game played from each opening position.

    Games from a non-standard position are skipped: the book only speaks for
    the standard start. A game with a corrupt SAN token contributes the plies
    parsed so far — one bad move should not discard a good opening.

    Parameters
    ----------
    path : Path
        The corpus, `.pgn` or `.zip`.
    max_games : int
        Bounds the run on a huge corpus.

    Returns
    -------
    dict of int to Counter
        Zobrist key -> {uci move: times played}, over the first `MAX_PLIES`.
    """
    counts: dict[int, Counter[str]] = defaultdict(Counter)
    games = 0
    for text in iter_games(open_corpus(path)):
        fen, tokens = parse_pgn(text)
        if fen is not None:
            continue
        games += 1
        if games > max_games:
            break
        if games % 5000 == 0:
            print(f'  {games} games, {len(counts)} positions', flush=True)
        gs = GameState()
        for san in tokens[:MAX_PLIES]:
            try:
                move = san_to_move(gs, san)
            except PgnError:
                break  # corrupt token: keep what we have
            counts[gs.zobrist_key][move.get_uci_notation()] += 1
            gs.make_move(move, annotate=False)
    print(f'  read {games} games', flush=True)
    return counts


def prune(counts: dict[int, Counter[str]]) -> dict[str, list[tuple[str, int]]]:
    """
    Drop rare lines and noise, and shape the book for JSON.

    Returns
    -------
    dict of str to list of (str, int)
        Keyed by the Zobrist key *as a string*, since JSON keys must be —
        the loader parses them back. Each value is `(uci, weight)` pairs,
        most-played first.
    """
    book: dict[str, list[tuple[str, int]]] = {}
    for key, counter in counts.items():
        moves = [(uci, n) for uci, n in counter.items() if n >= MIN_MOVE]
        if sum(n for _, n in moves) >= MIN_POS:
            book[str(key)] = sorted(moves, key=lambda m: m[1], reverse=True)
    return book


def main() -> None:
    """Parse arguments, build the book, and write it to disk."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pgn', type=Path, default=DEFAULT_PGN,
                        help=f'PGN corpus (.pgn or .zip); default {DEFAULT_PGN}')
    parser.add_argument('--out', type=Path, default=DEFAULT_OUT,
                        help=f'output book JSON; default {DEFAULT_OUT}')
    parser.add_argument('--max-games', type=int, default=80_000,
                        help='stop after this many games (default 80000)')
    args = parser.parse_args()

    if not args.pgn.exists():
        print(f'Corpus not found: {args.pgn}\n\n'
              'Download the Lichess Elite Database (2400+ rated games):\n'
              f'  curl -Lo {args.pgn} \\\n'
              '    https://database.nikonoel.fr/lichess_elite_2021-01.zip\n',
              file=sys.stderr)
        sys.exit(1)

    print(f'Reading {args.pgn} ...', flush=True)
    book = prune(tally(args.pgn, args.max_games))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open('w', encoding='utf-8') as fh:
        json.dump(book, fh, separators=(',', ':'))
    size_kb = args.out.stat().st_size / 1024
    print(f'Wrote {len(book)} positions to {args.out} ({size_kb:.0f} KB)')


if __name__ == '__main__':
    main()
