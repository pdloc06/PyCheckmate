# PyCheckmate

A chess engine I wrote from scratch in Python to learn how engines work. It
comes with a Pygame desktop game, a chess.com-style review screen, and a UCI
adapter that runs the same engine as a Lichess bot,
[@PyCheckmate](https://lichess.org/@/PyCheckmate). No chess libraries: move
generation, search and evaluation are all in this repo.

It is a learning project, not a competitive engine. The interesting part turned
out to be **measuring** changes honestly, and the [build log](docs/BUILD_LOG.md)
records every mistake along the way.

![Python](https://img.shields.io/badge/python-3.14-3776ab?style=flat-square)
![Engine dependencies](https://img.shields.io/badge/engine%20dependencies-0-1baf7a?style=flat-square)
![Runtime](https://img.shields.io/badge/runs%20on-CPython%20or%20PyPy-4a3aa7?style=flat-square)
![Tests](https://img.shields.io/badge/tests-171%20passing-1baf7a?style=flat-square)
![mypy](https://img.shields.io/badge/mypy-checked-2a78d6?style=flat-square)
![ruff](https://img.shields.io/badge/ruff-clean-d7ff64?style=flat-square)

<p align="center">
  <img src="docs/images/review.png" alt="The game review screen: evaluation bar, graded move list, and a best-move arrow on the board" width="820">
</p>

## How strong is it

| Measured by | Result |
| --- | --- |
| Stockfish limited to a set Elo (`calibrate.py`) | **~2300** (50% against Stockfish at 2300) |
| Lichess rapid, 130 rated games | **2187** |
| Lichess blitz, 114 rated games | **2050** |

Quote the rapid number. Blitz is ~140 lower because the engine is
**depth-starved**, not because it mismanages the clock: it searches ~43,000
positions per second on PyPy, where a C engine does millions. The
[build log](docs/BUILD_LOG.md#7-the-ceiling) has the four checks behind that.

> [!NOTE]
> This is v1.0.0, finished on 2026-08-05. The bot still works and can be brought
> back online. A v2 is in progress on its own branch: a faster engine core
> compiled with Numba, then a web interface.

## Quickstart

Install [uv](https://docs.astral.sh/uv/) (`brew install uv` on macOS,
`winget install astral-sh.uv` on Windows). It handles Python 3.14 and every
dependency.

```bash
git clone https://github.com/pdloc06/PyCheckmate.git
cd PyCheckmate
uv sync
uv run main.py
```

Optional: install PyPy and the engine runs in a faster subprocess automatically.

```bash
uv python install pypy3.11
```

<details>
<summary><b>Windows:</b> <code>uv sync</code> fails with "An Application Control policy has blocked this file"</summary>

Smart App Control blocks the unsigned Python that `uv` downloads. Use a signed
one instead:

```powershell
winget install --id=Python.Python.3.14 -e
uv sync --no-managed-python
```

Any Python 3.10+ works: `uv sync --no-managed-python -p 3.13`.
`setx UV_NO_MANAGED_PYTHON 1` makes that the default.

</details>

## What it does

| | |
| --- | --- |
| **Play** | Against the engine or a friend. Full rules, promotion picker, clocks. |
| **Review** | After a game: eval bar, grades from brilliant to blunder, best-move arrow, accuracy per player. |
| **Analyze** | Paste a FEN or PGN from the menu to review any game. |
| **Explore** | Play a different move mid-review and the analysis follows the side line. |
| **Bot** | The engine speaks UCI, so it runs on Lichess. Setup: [`deploy/`](deploy/README.md). |

| Action | Control |
| --- | --- |
| Move | Click a piece, then a square |
| Undo / restart | `Ctrl`/`Cmd` + `Z` / `R` |
| Flip | **Flip** (vs the computer, this also swaps your color) |
| Browse moves | Click the move log, or the arrow buttons |

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/architecture-dark.png">
  <img src="docs/images/architecture.png" alt="Architecture: the pygame GUI and lichess-bot both speak UCI to one engine process, whose modules import one way: search, eval, movegen, board" width="760">
</picture>

- **`engine/` never imports pygame.** That is what lets it run under PyPy, in its
  own process. The GUI gets its moves from the same `uci.py` that lichess-bot
  uses, so the bot and the desktop opponent are the same engine. Review analysis
  and PGN import run in-process.
- **Imports go one way**: `search → eval → movegen → board`. If PyPy is missing,
  the GUI calls the search in-process instead.
- **Two move pipelines.** The GUI uses rich `Move` objects with full logs; the
  search uses bare 5-tuples and incremental updates. They meet at one function,
  `Move.from_ai_tuple()`.

The board is an 8x8 list of small ints (0 empty, 1–6 White, 7–12 Black, row 0 =
rank 8), so `0 < piece < 7` tests color in one comparison.

<details>
<summary><b>What is inside the search and evaluation</b></summary>

| Layer | What it does |
| --- | --- |
| Alpha-beta, iterative deepening, aspiration windows | The base search, narrowed around the last score |
| Transposition table | Reuses work across move orders (Zobrist-keyed) |
| Quiescence + static exchange evaluation | Searches captures to a quiet position, skips losing ones |
| MVV-LVA, killers, history | Tries good moves first, which is what makes pruning work |
| Null move, futility, late move reductions | Spend less time on moves unlikely to matter |
| Check extension | Searches one ply deeper when in check |
| Opening book | 13,230 positions from elite games, played without searching |

Evaluation: material, piece-square tables, mobility, pawn structure, rook
activity, king safety and a mop-up term for won endings. 24 of its constants are
Texel-fitted on 725,000 labeled positions.

</details>

## How changes were measured

An engine improves in steps of 10–30 Elo, far too small to see by watching
games. So each kind of change gets its own instrument:

| Instrument | Question | Time |
| --- | --- | --- |
| `bench.py` | Did a speedup leave play unchanged? (node counts must match exactly) | seconds |
| perft | Is move generation still exactly right? | seconds |
| `sprt.py` | Is version B stronger than A? (stops when the evidence is decisive) | hours |
| `calibrate.py` | How strong is it against Stockfish at a set Elo? | ~1 hour |
| `sf_watch.py` | Where did each bot game go wrong? (Stockfish grading) | per game |

The costliest lesson: three times, a measurement never ran the thing it was
meant to measure. The clearest case:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/measurement-trap-dark.png">
  <img src="docs/images/measurement-trap.png" alt="Bar chart: Lichess assumed a provisional rating of 3000 and matched the bot against opponents averaging 2928, while the engine was actually about 2133" width="760">
</picture>

The bot played casual games, so its rating never left the provisional 3000 and
it kept meeting much stronger bots. The fix was one config line.

## Development

```bash
uv run pytest tests/ -q                              # tests
uv run mypy main.py config.py engine/ gui/ tests/    # types
uv run ruff check .                                  # lint
uv run --no-project python -m engine.tools.bench     # node counts + speed
uv run --no-project python -m engine.uci             # talk UCI to the engine
```

The first three gate every change. Contributor notes are in
[CLAUDE.md](CLAUDE.md); the README diagrams are generated by
[`docs/diagrams/build.py`](docs/diagrams/build.py).

| Path | Purpose |
| --- | --- |
| `main.py`, `config.py`, `gui/` | The desktop game: event loops, layout, drawing, review screen |
| `engine/board.py`, `movegen.py` | Board state, make/unmake, attack detection, legal moves |
| `engine/eval.py`, `search.py`, `tt.py` | Evaluation, search, transposition-table layout |
| `engine/book.py`, `analysis.py`, `pgn.py` | Opening book, game review, PGN/FEN import |
| `engine/uci.py`, `uci_client.py` | The engine as a process, and the GUI's side of it |
| `engine/tools/` | Measurement: bench, sprt, calibrate, sf_watch, tune, build_book |
| `deploy/`, `bot` | Lichess bot setup and control |
| `docs/` | [Build log](docs/BUILD_LOG.md), [bot manual](docs/LICHESS_BOT.md), [open work on v1.0.0](docs/FUTURE_PLAN.md) |

## Credits

| | |
| --- | --- |
| [Stockfish](https://stockfishchess.org/) | The referee: grades bot games and is the calibration opponent |
| [fastchess](https://github.com/Disservin/fastchess) | Runs the SPRT matches |
| [lichess-bot](https://github.com/lichess-bot-devs/lichess-bot) | Bridge to the Lichess API (separate clone, see `deploy/`) |
| [python-chess](https://github.com/niklasf/python-chess) | Not a dependency; the bitboard baseline in one benchmark |
| [Lichess Elite Database](https://database.nikonoel.fr/) | Games behind the opening book |
| [quiet-labeled.epd](https://github.com/KierenP/ChessTrainingSets) | Positions for the Texel fit |
| [Stockfish books](https://github.com/official-stockfish/books) | UHO openings sampled into `books/uho_5000.epd` |
| [Inter](https://rsms.me/inter/) | GUI font, by Rasmus Andersson (SIL OFL 1.1, `assets/fonts/OFL.txt`) |
| `pieces/standard/` | By Uray M. János, from the Cburnett set (CC BY-SA, terms kept in each SVG) |
| [Chess Programming Wiki](https://www.chessprogramming.org/) | Where most of these techniques are documented |

Texel tuning is Peter Österlund's method. The win-percentage and accuracy model
follows the one Lichess publishes. Also built with pygame-ce, PyPy, uv, pytest,
mypy and ruff.

## License

MIT for the code and the `evaluate_icons/` badges. The piece set is CC BY-SA and
the Inter font is OFL; both stay under their own terms. See [LICENSE](LICENSE).
