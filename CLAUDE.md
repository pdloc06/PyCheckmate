# CLAUDE.md

Guidance for Claude Code (claude.ai/code) in this repository.

## Project

PyCheckmate is a personal **learning project**: a Pygame chess game with a from-scratch engine, plus a UCI adapter that runs it as a Lichess bot.

| Version | State | Where |
| --- | --- | --- |
| **v1.0.0** | Finished; the bot and the game run on it | `engine/`, `gui/`, `main.py` (tag `v1.0.0`) |
| **v2** | Being built: Numba engine core, then a web interface. Stages 1 (board and moves) and 2 (a small playable engine) are done, stage 3 (a stronger search) is next | `core/`, tests in `tests/core/` |

**v2 rules.** The plan is `handoff/HANDOFF.md` (local only, never commit it; in a worktree, read it from the main checkout); read it before any v2 work.

- `engine/`, `gui/` and `main.py` stay as the baseline. Never delete or overwrite them without Loc's agreement.
- `core/` imports nothing else from this project, and may use Numba and NumPy. The "pure stdlib" rule below is for `engine/` only.
- No web page code until Loc approves a Figma design.

**Loc's decisions of 2026-12-26. They win where the handoff differs:**

1. **No `docs/ENGINE_GUIDE.md`.** Explanations go in the Obsidian v2 notes only. Match results and rejected ideas go in `docs/BUILD_LOG.md`.
2. **Run `/impeccable init` before the Figma step**, not after the first page exists.
3. **The approved Figma design is final.** Skip `impeccable`'s own round of layout choices; use it to build and polish that design.
4. **Split functions by job, never by line count.** The handoff's 40-line limit does not apply.
5. **No `shortcut:` or `ponytail:` markers in code.** Write `# Known limitation: <the limit>, <when to upgrade>`.
6. **v2 plays on the same Lichess account**, as a new release under the same name. Label the published ratings as v1.0.0's before it plays rated games, and never mix the two versions' results.

**Skills for v2**

| Skill | Use it for |
| --- | --- |
| `ponytail` | All code: the smallest change that fully works |
| `study-notes` | The Obsidian notes after each stage |
| `rederive` | Helping Loc work out a stage's design decisions before reading the answer |
| `figma-use` + `figma-generate-design` | Figma screens; load `figma-use` before every `use_figma` call |
| `figma-generate-library` | The Figma variables and components, once a direction is chosen |
| `impeccable` | Building, checking and polishing the web page |

Leave `taste-skill` out: it overlaps with `impeccable`, and the two give conflicting directions.

| Document | Read it for |
| --- | --- |
| `README.md` | The public tour |
| `docs/BUILD_LOG.md` | History, measurements and the reasons behind the rules below |
| `docs/FUTURE_PLAN.md` | Open work on v1.0.0, and ideas already measured and rejected |
| `deploy/README.md` | Setting up the bot, or bringing it back after a long gap |
| `docs/LICHESS_BOT.md` | How the bot works and its operational traps |

## Writing rules

- US English in code, comments, docs, commits and the vault notes for this project.
- **Comments are concise and straight to the point.** Keep one when it states a non-obvious invariant, an optimization or a measured decision. No war stories, dates or anecdotes; those go in the build log.
- Docstrings are **NumPy style**: a one-line summary when that is the whole story, `Parameters`/`Returns` only when they add something the signature does not.
- Commits: `type(scope): subject`, 72 characters or fewer. Branches: `polish/<topic>`.

## Study notes (Obsidian)

Vault: `~/Library/Mobile Documents/iCloud~md~obsidian/Documents/pdl_obsidian`. Load the `study-notes` skill before touching it, and follow its format.

| Folder in the vault | Covers | When to update |
| --- | --- | --- |
| `Projects/PyCheckmate/` | v1.0.0: hub `PyCheckmate.md`, notes `01` to `08` | Any change to how `engine/` works, as part of that change |
| `Projects/PyCheckmate v2/` | v2: hub `PyCheckmate v2.md` | After each stage is finished, from the final code |

- Never put v2 material in the v1.0.0 notes.
- Link code to GitHub, never to local paths. History goes in `08 Lessons`, not in the topic notes.

## Commands

uv-managed (`pyproject.toml`, `uv.lock`, `.python-version`); `uv sync` builds `.venv` with CPython 3.14, pygame-ce, pytest, mypy and ruff. Run everything from the repository root.

```bash
uv run main.py                                              # the game (needs a display)
SDL_VIDEODRIVER=dummy uv run pytest tests/ -q               # all tests, headless
uv run pytest tests/test_search.py -q                       # one file
uv run mypy main.py config.py engine/ gui/ tests/ core/     # types (mypy.ini)
uv run ruff check .                                         # lint (pyproject.toml)
uv run --no-project python -m engine.uci                    # UCI REPL
uv run python -m core.perft                                 # v2: exact move counts + speed
uv run python -m core.uci                                   # v2: UCI REPL
uv run python -m core.tools.bench                           # v2: node fingerprint + speed

# Measurement
uv run --no-project python -m engine.tools.bench            # node counts + speed (-p pypy3.11 to compare)
uv run --no-project python -m engine.tools.selfplay         # 20 full games over UCI; fails on an illegal move
uv run --no-project python -m engine.tools.sprt /tmp/baseline   # SPRT vs a baseline worktree
uv run --no-project python -m engine.tools.sprt . --new-command ".venv/bin/python -m core.uci" --games 100   # v2 vs v1.0.0
uv run --no-project python -m engine.tools.calibrate        # strength vs limited Stockfish
uv run --no-project python -m engine.tools.sf_review        # grade game records with Stockfish
uv run --no-project python -m engine.tools.sf_watch --once  # drain the analysis backlog
uv run --no-project -p pypy3.11 python -m engine.tools.tune        # Texel-fit eval constants
uv run --no-project -p pypy3.11 python -m engine.tools.build_book  # rebuild books/book.json
```

On Windows PowerShell, set `$env:SDL_VIDEODRIVER = "dummy"` instead of the prefix.

**Quality gates: run `pytest`, the full `mypy` command and `ruff check .` before finishing any change.** GitHub runs the same three on every pull request (`.github/workflows/checks.yml`). Ruff's rules are pinned in `pyproject.toml`, which gives the reason for each one that is off. Import sorting is off too: engine imports are grouped by hand along the dependency chain.

**External tools**

- PyPy (`uv python install pypy3.11`) hosts the AI subprocess and can run any `engine/` module. Auto-detected, never required.
- `stockfish` (`brew install stockfish`) and `fastchess` (built into `~/.local/bin`; `sprt.py` prints the recipe).
- `tune.py` needs `quiet-labeled.epd` and `build_book.py` needs `lichess_elite.zip`, both in `~/.local/share/pycheckmate/` and not committed. Each tool prints its `curl` line. `books/book.json` **is** committed.
- README diagrams are generated by `docs/diagrams/build.py` and exported with the diagram-design skill.
- Git pushes use SSH (`git@github.com:pdloc06/PyCheckmate.git`); `gh` is available for PRs.

**Bot:** `bot up` / `bot down` / `bot status` / `bot log` (`~/.local/bin/bot`). `bot up` also starts the Stockfish watcher; `bot down` waits for the current game and its analysis (`bot down now` skips both). **Never commit engine changes while the bot runs**: games start the engine from the working tree but records carry the revision read at startup. Docs-only commits are safe.

## Architecture (v1.0.0)

`engine/` is pure stdlib (**never import pygame there**; that is what lets it run under PyPy). `gui/`, `main.py` and `config.py` are the pygame side. `engine/tools/` imports the engine but is never imported by it.

Engine imports form a strict chain; keep it acyclic:

```
board  <-  movegen  <-  eval  <-  search
```

**`board.py`**: `GameState`, board as `list[list[int]]` (`0` empty, `1-6` white P/N/B/R/Q/K, `7-12` black, row 0 = rank 8).

- `0 < piece < 7` tests color; `PIECE_TYPE[piece]` gives a 1-6 type. `CODE_TO_INT`/`INT_TO_CODE` convert to `'wP'`/`'--'` only at FEN, SAN/UCI and image boundaries.
- Attack detection (`check_pins_checks`, `is_square_attacked`, `squares_safe_for_castle`) lives here because `make_move` needs it for SAN check marks.
- Zobrist tables are module-level and deterministically seeded.
- `refresh_derived_state()` rebuilds caches from a hand-set board (test fixtures use it).

**`movegen.py`**: `generate_legal(gs, for_ai=..., captures_only=...)` is a free function, so `board` never imports `movegen`. Two pipelines:

- *UI path*: returns `Move` objects, applied only via `gs.make_move()` (keeps `move_log` and `zobrist_history`, on which threefold is counted). Undo with `unmake_move()`.
- *AI path* (`for_ai=True`): 5-tuples `(sr, sc, er, ec, type)`, type 0 normal, 1 castle, 2 en passant, 3-6 promotion Q/R/B/N. `make_ai_move`/`unmake_ai_move` skip logs, update Zobrist incrementally, and **do maintain `halfmove_clock`** (the search needs it to see the 50-move rule).
- They meet at `Move.from_ai_tuple()` / `to_ai_tuple()`. **Never apply `make_ai_move` to the real game state.** Both make/unmake paths must keep `white_pieces`/`black_pieces` exact (movegen iterates them); a random-walk test guards this.

**`search.py`**: iterative-deepening negamax on tuples, alpha-beta, TT keyed by `gs.zobrist_key`, quiescence, MVV-LVA/killers/history, null move, futility, LMR, check extension.

- Entry: `find_best_move(gs, max_depth, time_limit, ...)`; `search_position()` also returns the score.
- Mate scores are excluded from the TT.
- The 50-move rule is handled here (hard draw at 100, `_fade_toward_draw()` from 40), never in `evaluate()`.
- `_root_rng` shuffles equal root moves, so node counts reproduce only when it is seeded (bench does this).

**`eval.py`**: material + PSTs (White's view), mobility, pawn structure, rooks, minor pieces, king safety, mop-up. **`evaluate()` must stay a pure function of the position**, because `_EVAL_CACHE` is keyed on the Zobrist key alone.

**Other engine modules**

| Module | What to know |
| --- | --- |
| `tt.py` | Entry `(depth, flag, score, best_move, generation)`; deliberately not a class |
| `pgn.py` | SAN resolved by matching `generate_legal()` |
| `book.py` | One dict probe on the Zobrist key; `in_book()` also tags review moves as theory |
| `analysis.py` | Win%-loss move grading on a daemon thread; tag strings double as `evaluate_icons/` file stems |
| `uci.py` | stdin/stdout adapter, the bot path |
| `uci_client.py` | Spawns `engine.uci` under PyPy |

**GUI rules (`main.py`, `gui/`)**

- All flip and pixel math goes through `gui/graphics.board_to_screen()`/`screen_to_board()` only. `config.BOARD_LEFT` is 0 in play; `run_review()` sets it to `EVAL_BAR_WIDTH` and restores it.
- Fonts come from `config.font(size, bold)` (Inter in `assets/fonts/`, system fallback). Layout and colors come from `config.py`.
- Reviews run on a copy (`_clone_game_for_review`), never the live game. Variations get their own `GameAnalysis`; the mainline list is never mutated.
- All art is SVG, rasterized per size with `pg.image.load_sized_svg()`. Use square viewBoxes, and no `<style>` or `<text>` (nanosvg renders those blank). Run `tests/test_assets.py` after adding a piece set.
- Player 1 plays the bottom color (`'b' if board_flipped else 'w'`); flipping mid-game swaps colors vs the AI, by design.
- The AI runs on a daemon thread against a copy: the PyPy UCI subprocess when `config.AI_USE_UCI_ENGINE`, else in-process `find_best_move` on `GameState.from_fen(...)` plus copied `zobrist_history`. Results carry a generation number; undo, flip and restart bump it. The worker writes `move` before `generation`.

## Architecture (v2, `core/`)

```
bitboard <- attacks <- position <- movegen <- evaluate <- search <- engine <- uci
                                               table <-
```

- Everything up to `search.py` is compiled. `engine.py` (iterative deepening, limits, the stop switch) and `uci.py` are plain Python.
- Only `core/jit.py` calls `njit`; use `@compiled`. The cache folder is keyed by the source of the whole package.
- **Never pass a literal number to a recursive compiled function** from outside it: use `to_int64(...)`. The code works when compiled and crashes when loaded from the cache.
- Mixing `uint64` and `int64` silently changes the type; convert first.
- `tests/core/test_compile_modes.py` runs the engine cached, bounds-checked and as plain Python. Run it after any change to compiled code.

## Tests

- Fixtures in `tests/conftest.py`: `gs` (start position), `custom_gs(board, white_turn=...)` (calls `refresh_derived_state()`), `empty_kings_gs`.
- The safety net for any change to move generation or make/unmake is perft (start position depths 1-4: 20 / 400 / 8,902 / 197,281, plus Kiwipete) and the random-walk tests in `tests/test_ai_interface.py`.
- Perft never reaches rare positions (a pinned pawn capturing en passant toward its king), so a rules fix also gets a FEN test.

## Measuring engine changes

Judge every engine change by measurement, with the instrument that fits the kind of change. v1.0.0 baseline: **~2300** on the `calibrate.py` ruler (2026-07-24).

| Kind of change | Instrument | Rule |
| --- | --- | --- |
| Score-neutral (speedups, provably equivalent pruning) | `bench` | Node totals must be **identical** (110,203 on CPython; PyPy counts differ). Time: best-of-5, back to back, trust only disjoint ranges. |
| Changes play (eval, pruning, ordering, clock) | SPRT via `sprt.py` against `git worktree add /tmp/baseline master` | Never a fixed-size match. One change in flight at a time. |
| Absolute strength | `calibrate.py` | After every milestone |

SPRT settings that matter:

- **Concurrency is capped by memory**: each engine is 460-625 MB, concurrency N runs 2N engines. Default 2; going higher swaps and looks like a search bug.
- **60+0 is the floor.** `MOVE_OVERHEAD` + `CLOCK_RESERVE` (1.15 s) distort shorter clocks.
- `LOW_CLOCK_FRACTION` and `PANIC_CLOCK_FRACTION` must stay **fractions of the starting clock**; as seconds they test different code at scaled clocks.
- Nothing else runs on the machine during a match; `caffeinate` long runs.

Real games: use rated ones only (`challenge_mode: rated`, opponents 1800-2500). All bot data lives in `~/.local/share/pycheckmate/`: game PGNs in `game_records/` (the clone's folder is a symlink to it, made by `deploy/setup.sh`), and `sf_watch`'s version-stamped records in `game_analysis.jsonl`. **Never average across `engine_version`.**
