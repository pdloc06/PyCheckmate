# Future plan for v1.0.0

What is left to do on the original engine (`engine/`). It ended on 2026-08-05 at
about 2300 on Stockfish's ruler and 2187 in Lichess rapid.

New work goes into v2, a rebuild of the engine core
([why](#the-rewrite-declined-in-august-started-in-december)). This list still
matters for two reasons: v1.0.0 is the baseline v2 is measured against, and v2
should not copy its faults.

Two rules apply to every item:

- **One change in flight at a time.**
- **Name the instrument before writing code.** `bench` for score-neutral changes,
  SPRT (`engine/tools/sprt.py`, 60+0 or longer) for anything that can change a
  move. See [CLAUDE.md](../CLAUDE.md#measuring-engine-changes).

The list was checked against the code in December 2026. Items that turned out to
be stale were removed (see the end).

> [!NOTE]
> At ~43k nodes/s every node saved turns into depth. Items that stop the search
> wasting nodes come first, because they are small and the engine is
> [depth-starved](BUILD_LOG.md#7-the-ceiling).

---

## Already dead: do not retry without a new measurement

| Idea | What the measurement said |
| --- | --- |
| Bitboard board | Slower than the mailbox board in Python: 335k vs 393k perft NPS |
| Incremental eval accumulator | Reaches ~1.3% of search time; the claim was 22% |
| Pawn hash | Ceiling ~3% of search time; pawn terms are fused into the piece loop |
| Staged move ordering | Neutral on both interpreters |
| History malus and gravity | 4.2% more nodes, 31% worse in the middlegame |
| Late move pruning | −24 Elo after fixing a broken test |
| Countermove history + IIR | Never measured alone, so reverted |

A negative result expires when the code it measured changes. The last two could
be retried here with an SPRT. In v2, which searches much deeper, the search ideas
all need a fresh test.

---

## Tier 1: small search fixes (SPRT each)

| # | Change | Why | Effort |
| --- | --- | --- | --- |
| 1 | **No stand-pat in check in quiescence** | `_negamax` sends depth 0 to quiescence *before* the check extension, so a check given on the last ply is scored as if the side to move could pass. Skip stand-pat when `gs.in_check`, or extend before the depth-0 return. | 1 hour + SPRT |
| 2 | **Keep the last proven move when a fail-low pass is aborted** | During a root pass below the aspiration window every score is an upper bound, yet `best_move` still swaps. If the clock stops that pass, `search_position` can play an unproven move (reproduced by scripting `_negamax`). Fix: in `_aspiration_search`, after an abort return `(score, None)` when `score <= alpha`, so the last completed iteration's move stands. | 15 min + SPRT |
| 3 | **Panic on a root fail-low, not after the iteration** | Panic time is granted only after a depth finishes. At this speed a depth takes seconds, and the fail-low is the first sign of trouble. ~10 lines. | half a day + SPRT |
| 4 | **Null-move guard and adaptive R** | Require `static_eval >= beta` (eval is cached) and use R=3 from depth 6. Fewer wasted null searches. | half a day + SPRT |
| 5 | **Mate scores in the TT** | Mate scores are excluded from the TT today. Store them with the usual ply adjustment. Helps mate finding and endgame conversion. | half a day + SPRT |

---

## Tier 2: evaluation and search features

### 6. Passed-pawn quality (the one known eval bug)

Position from game `JvxRHGJa`:

```
5Q2/8/2p1q1k1/2P5/3P2pp/8/1r4PK/5R2 w
```

The engine plays `Qd6`, trading into a lost rook ending (Stockfish: −2.52, vs
−0.41 for `Qf4`). Depth 7 still picks it, so it is the static eval. Measured:
+58 before, **+110 after the trade**, +61 after `Qf4`. The jump is the new d6
passer's endgame bonus (128) with nothing to discount it.

- Add blockade, king-distance and rook-behind terms to the passed-pawn bonus.
- Refit with `engine/tools/tune.py`; the current weights are Texel-fitted.
- Gate: the move on this position changes, *then* SPRT.

Effort: two to three days.

### 7. Correction history

Record the gap between static eval and search score per pawn structure and use
it to correct later static evals. Tcheran measured +21.8 (pawn) and +18.9
(pieces), and it gains more at long time controls, which is where a slow engine
lives.

- Needs a **pawn-only Zobrist key**, maintained in `make_ai_move` (or recomputed
  per node). This is the only board change.
- Table update weighted by depth, applied at ~1/32 and clamped. ~100 lines.

Effort: two days + SPRT. Expected +15–25.

### 8. Fit the search constants

Eval constants were Texel-fitted (+20 Elo). The ~12 search constants (LMR table,
null-move R, futility margins, aspiration width, delta margin) were picked by
hand. They can only be fitted by playing games.

- Start with the LMR table: two free parameters, the most valuable search feature.
- One parameter per SPRT, ~3.5 hours each.

Effort: several days, mostly waiting.

---

## Tier 3: hygiene, no Elo expected

| # | Change | Gate |
| --- | --- | --- |
| 9 | **Collapse the two move pipelines** (`Move` + `make_move` vs tuples + `make_ai_move`). The 50-move bug hid in this seam. | perft + random walk + identical bench nodes |
| 10 | **En-passant file in the Zobrist key only when a capture is possible.** Finds more transpositions and repetitions. Changes play, and `books/book.json` must be rebuilt. | SPRT |
| 11 | **Undo should cancel the GUI's AI worker.** The stale thread keeps searching (or holds the subprocess lock) for up to the move time. | manual |
| 12 | **Read the PGN `[FEN]` header in `sf_review.grade_game`.** A game from a set position is graded from the start position today. (The shared grader and `win_percent` landed in the December audit.) | tests |
| 13 | **`analysis.is_sacrifice` on the search's SEE** instead of its own attacker scan (~55 lines). Gains x-ray handling; some review badges will change. | tests + eyeball a few reviews |

---

## Removed in the December 2026 review

| Old item | Why it went |
| --- | --- |
| Let the opening book prove it exists | Done: it played rated game `uwuPNwac`. Its Elo effect is unmeasured, and with 16 plies of coverage it mostly saves clock. |
| Syzygy tablebases | lichess-bot already probes the online tablebase (`online_egtb`, up to 8 pieces). Probing inside the search with python-chess is too slow per node here. |
| Singular extensions | At depth 6–9 few nodes qualify and the verification search is expensive. The cited Elo comes from engines 50x faster. |
| Parallel search (lazy SMP) | Multiplies strength rather than creating it, and makes every SPRT slower and noisier. |

---

## The rewrite: declined in August, started in December

In August 2026 I looked at rebuilding the engine with Numba-compiled bitboards
and a neural evaluation, and said no:

| Engine | NPS | Evaluation | Lichess blitz |
| --- | --- | --- | --- |
| black_numba | ~1.5M | hand-tuned tables | 1931 |
| Numbfish | ~14k | NNUE | ~2300 |
| PyCheckmate | 43k | Texel-fitted, hand-written | 2050 |

- **Speed is not Elo.** black_numba searches 35x more nodes than this engine and
  rates ~120 lower, because its evaluation is worse.
- **Numba is the only real speed jump** inside Python (machine-word `uint64`),
  but it bans classes, dicts and Python objects in the hot path, and costs 20–45 s
  of compile at startup.
- **PyPy is worth ~27%** on this search (33,777 → 42,917 NPS) and 8.9x on an
  uncached `evaluate()`. It hurt in
  [Hennecke's study](https://hps.vi4io.org/_media/teaching/autumn_term_2024/stud/nthpda/frederick_hennecke.pdf)
  only because that engine used numpy, which PyPy runs through a slow
  compatibility layer.
- **Cost:** a compiled engine with a neural evaluation was 8–11 weeks of work.

On 2026-12-26 a throwaway Numba prototype, with a hand-written evaluation instead
of a neural one, changed the answer:

| Match | Score |
| --- | --- |
| Prototype v v1.0.0, 60 s per side | 40–0 |
| Prototype held to 30,000 nodes per move v v1.0.0, 0.5 s per move | 38 wins, 1 draw, 1 loss |
| v1.0.0 with a small search and eval patch v v1.0.0, 60 s per side | 67.5% over 60 games, +127 ±75 Elo |

In the second match v1.0.0 searched about 14,000 to 24,000 nodes per move, so the
two were close to even on nodes. Better search and evaluation are worth a lot
without the extra speed, more than the August review assumed. These are small
samples, run on a cloud machine. The rebuild lives in `core/` in this
repository, next to `engine/`, which stays.

## Sources

- [Chess Programming Wiki](https://www.chessprogramming.org/):
  [correction history](https://www.chessprogramming.org/Static_Evaluation_Correction_History),
  [LMR](https://www.chessprogramming.org/Late_Move_Reductions),
  [null move pruning](https://www.chessprogramming.org/Null_Move_Pruning),
  [quiescence search](https://www.chessprogramming.org/Quiescence_Search).
- [Tcheran's changelog](https://github.com/tcheran-chess/tcheran/blob/master/CHANGELOG.md):
  SPRT Elo per feature, the source of the Elo figures above.
- [black_numba](https://github.com/Avo-k/black_numba), [Numbfish](https://github.com/dimdano/numbfish).
