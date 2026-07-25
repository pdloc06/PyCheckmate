# PyCheckmate — Build Log

A running record of how this engine was built: what was added, what broke, what
was measured, and what got thrown away. Kept incrementally, not reconstructed at
the end.

**Status legend:** ✅ shipped · ❌ measured and reverted · ⏳ in progress

---

## Project Overview

**What it is.** A chess engine written from scratch in Python, with three faces:
a Pygame desktop game, a chess.com-style post-game review screen, and a UCI
adapter that runs the same engine as a bot on Lichess.

**Stack.**

| Layer | Choice | Why |
|---|---|---|
| Language | Python 3.14 | Learning project — clarity over raw speed |
| Engine core | **Pure stdlib, zero dependencies** | Lets the engine run under PyPy |
| Runtime accel | PyPy 3.11 subprocess | JIT gives a large speedup on the hot search loop; auto-detected, never required |
| GUI | pygame-ce | Desktop game + review screen |
| Tooling | uv, pytest, mypy (strict) | Reproducible env; 160 tests and a clean type check are the gates on every change |
| Deployment | lichess-bot bridge, macOS | Engine speaks UCI, so a standard bridge hosts it |
| Measurement | Stockfish (referee), fastchess (SPRT) | An engine cannot grade itself: it misjudges a position identically when playing and when grading |

**Goal.** Learn search and evaluation by building them rather than reading about
them — and then prove the result is real by making it play rated games against
strangers. A secondary goal became just as important: learn to **measure**
engine changes honestly, because most of the interesting failures in this
project were measurement failures, not coding failures.

**Scale.** ~14,600 lines of Python; ~8,500 in `engine/`, of which `search.py`
(1,341 lines) and `board.py` (1,311) are the core, plus ~2,500 lines of tests.
Roughly a third of `engine/` is measurement tooling rather than chess.
(`search.py` and `board.py` were named `move_finder.py` and `chess_engine.py`
until the 2026-07-20 package split; earlier entries below use the old names.)

**Where it stands.** ~2300 Elo calibrated against Stockfish (2026-07-24), and
~2200 in Lichess rapid over 113 rated games, with every game graded
automatically by an independent engine. Rapid is the number to quote: blitz
performs ~150 points lower, and averaging the two pools describes neither
(see Key Takeaway 9).

---

## Architecture & Algorithms

### Board representation
Board is `list[list[int]]` of small integer piece codes (`0` empty, `1-6` white,
`7-12` black). It began as `'wP'`/`'--'` strings; migrating to ints removed
string comparison from the hot loops. String codes survive only at the FEN,
SAN/UCI and GUI-image boundaries.

**Two parallel move pipelines**, which is the central design decision:

- **UI path** — `get_valid_moves()` returns rich `Move` objects; `make_move()`
  maintains move log, state log, repetition counts, full Zobrist recompute.
- **AI path** — `get_valid_moves(for_ai=True)` returns bare 5-tuples;
  `make_ai_move()` skips all logging, updates Zobrist incrementally, and returns
  a 4-tuple undo package.

The hot loop cannot afford the bookkeeping the UI needs, and the UI cannot work
without it. Keeping them separate — and converting between them at exactly one
seam (`Move.from_ai_tuple`) — is what makes both fast and correct.

### Search (`engine/search.py`)
Built up incrementally, each piece measured before it was kept:

| Technique | Purpose |
|---|---|
| Negamax + alpha-beta | The base search |
| Iterative deepening | Anytime search — gives a usable move whenever the clock stops |
| Transposition table (Zobrist-keyed) | Reuse work across transpositions; depth-preferred replacement with aging |
| Quiescence search | Fixes the horizon effect — never evaluate mid-capture |
| MVV-LVA + killers + history | Move ordering; alpha-beta's benefit depends almost entirely on trying good moves first |
| Static exchange evaluation (SEE) | Prune losing captures in quiescence instead of searching them |
| Null-move pruning | Skip a turn; if still winning, the position is not worth full depth |
| PVS (null-window scouts) | Assume the first move is best, verify siblings cheaply |
| Late move reductions | Search unpromising late moves shallower, re-search if one beats alpha |
| Aspiration windows | Start each iteration in a narrow window around the last score |
| Check extension | Never stop the search inside a forced sequence |
| Futility / reverse-futility pruning | Skip nodes that cannot reach alpha |

### Evaluation
Material + piece-square tables, **tapered** between middlegame and endgame by
material phase (a king belongs in the corner at move 20 and in the centre at
move 60 — one static table cannot say both). Plus mobility, rook activity and
pawn structure terms. Always computed from White's perspective, memoized by
Zobrist key.

### Time management (`engine/uci.py`)
Soft/hard two-bound design: `time_limit` is the target, `hard_limit` funds a
panic extension when the score collapses. The budget divides the remaining clock
by an **estimate of moves still to play**, with two emergency tiers below 25s
and 10s. See the 2026-07-19 entries — this is the part with the most interesting
measurement story.

### Supporting modules
`analysis.py` — chess.com-style move grading (blunder/mistake/brilliant ladder
via win% loss). `pgn.py` — SAN import by *matching* against legal moves rather
than re-implementing rules. `uci.py`/`uci_client.py` — the engine-as-a-process
pair. `book.py` — the opening book, a single Zobrist-keyed dict probe. Under
`engine/tools/`: `bench.py`, `sprt.py`, `calibrate.py`, `selfplay.py`,
`sf_review.py`, `sf_watch.py`, `tune.py`, `build_book.py` — the measurement
toolkit, which grew this large for good reason. (An earlier generation,
`abtest.py`/`tm_replay.py`/`tm_allocate.py`, was retired on 2026-07-20 once
`sprt.py` and `sf_watch.py` superseded it; the entries below were written while
it was still live.)

---

## Timeline & Milestones

### Phase 1 — Rules engine (2026-07-01 → 07-10)
- **07-01** First commit. Board state, piece rendering, `GameState`.
- **07-04→07-06** Move generation, then legality: check detection, pin handling,
  checkmate/stalemate.
- **07-07** Castling and pawn promotion.
- **07-08** En passant, including the hidden-horizontal-pin case (capturing en
  passant removes *two* pawns from a rank, which can expose a king sideways).
- **07-10** 50-move rule, threefold repetition, GUI extracted into `gui/`.

### Phase 2 — Search engine (2026-07-16 → 07-17)
- **07-16** Zobrist hashing and the first real search (`move_finder.py`).
  Alpha-beta, move ordering, iterative deepening.
- **07-16** UCI adapter written — engine becomes hostable as a bot.
- **07-17** ✅ Perft bug found and fixed (see Challenges). Perft suite added.
- **07-17** PyPy UCI subprocess hosting; engine confirmed dependency-free.
- **07-17** Game review screen: eval bar, move grading, variations, FEN/PGN import.

### Phase 3 — Strength tuning (2026-07-18)
Ten measured stages (A–J), each committed separately so it could be reverted alone.
- ✅ Quiescence, persistent TT, extra eval terms.
- ✅ Integer piece codes. Depth-5 search **1.35s → 0.28s**.
- ✅ Eval cache by Zobrist key. Depth-6 **35% faster under PyPy**, 8% CPython.
- ✅ PVS, quiescence TT + delta pruning, log-scaled LMR, tapered eval, mobility.
- ❌ **Late move pruning — reverted.** −60 Elo, and −24 after fixing a broken test.
- ❌ **Countermove + IIR — reverted.** Never measured on its own; unproven code goes.
- **07-18** Deployed to Lichess. Self-play smoke test added.

### Phase 4 — Time management (2026-07-19)
- ✅ **Node-count methodology adopted.** Score-neutral changes verified by exact
  node equality instead of overnight matches.
- ✅ **Ray tables precomputed. 10.4% faster overall**, `_mobility` 43% faster,
  proven safe by identical node counts. Verified in ~30 seconds.
- ✅ **`tm_replay.py`** — grades the bot's 16 real online games to find where it
  actually loses.
- ✅ **Time budget reshaped** (moves-to-go + overhead reserve). Middlegame
  thinking time **+46%**.
- ❌ **Best-move stability — measured worse (1.11x vs 1.34x), reverted.**
- ❌ **400-game clock-mode gate — abandoned twice, unusable.** The absolute
  hoarding thresholds relocate when the test clock is scaled, so a 90+0 match
  measured a partially self-cancelling version of the change and read −45 Elo.
  Recorded as void rather than as evidence.

### Phase 5 — Measurement rebuilt (2026-07-19 → 07-20)
- ✅ **The 1/43 record explained.** All 47 Lichess games were *casual*, so the
  rating never left the provisional 3000 and matchmaking kept pairing the bot
  with ~2930 opponents. Not an engine result at all.
- ✅ **First real strength number: ~2133 Elo**, from three Stockfish
  `UCI_Elo` levels agreeing within 47 points (`engine/tools/calibrate.py`).
- ✅ **Bitboard rewrite considered and rejected on measurement.** python-chess
  (bitboard) benchmarks *slower* than our mailbox engine in Python.
- ✅ **UCI `info` output added** — the engine had been unobservable in
  production. It immediately exposed a depth cap bug.
- ✅ **Clock utilisation 58% → 101%.** Aborted iterations are no longer
  discarded.
- ✅ **Hoarding thresholds made relative** to the starting clock, retiring the
  trap that voided two overnight gates.
- ✅ **SPRT harness** (`engine/tools/sprt.py` over fastchess) replacing fixed-N
  matches.
- ✅ **Automated per-game Stockfish analysis** (`engine/tools/sf_watch.py`), running
  in the bot's idle time and stamped with the engine build.
- ✅ **Redeployed rated** with opponent bounds around the calibrated rating.

---

## Challenges & Solutions

### 1. The two-node perft discrepancy
**Problem.** Move generation looked correct and passed every hand-written test.

**Diagnosis.** Perft — count leaf nodes at depth N and compare to published
values. Depth 5 produced **4,865,607 nodes instead of the canonical 4,865,609**.
Two nodes wrong out of 4.8 million: a bug no amount of playing would ever
surface, and no eyeballing would ever find.

**Root cause.** `_is_square_attacked` let sliding attack rays pass *through* an
adjacent enemy pawn whenever that pawn didn't itself attack the probed square.
So a queen could "attack" a square straight through her own blocking pawn,
illegally restricting the enemy king's moves.

**Fix.** One blocking condition, plus perft(4), Kiwipete perft(1–3), and a
direct regression test. **Lesson: a test that produces one exact number beats
any number of tests that produce "looks right."**

### 2. Profiling contradicted the obvious hypothesis
**Problem.** Search was too slow. Everyone "knows" attack detection dominates a
chess engine.

**Diagnosis.** `cProfile` at depth 5 said the hotspots were `evaluate()` and
move generation — **not** `_is_square_attacked`, which is where I'd have spent
the day. A later depth-6 profile put `evaluate` at 31% of runtime, and
`_mobility` alone at 14% (121,789 calls).

**Fix.** Optimized what the profiler pointed at. The `_mobility` cost turned out
not to be its logic but its *bookkeeping*: ray-walking re-tested
`0 <= r < 8 and 0 <= c < 8` at every single step. Board geometry is fixed, so
every ray is enumerable once at import. Result: **43% faster in isolation, 10.4%
overall.**

### 3. A night of measurement that produced nothing
**Problem.** Search stages F–J ran overnight self-play matches. Net result:
**~0 Elo, most of it unresolvable noise.** A whole program of machine time
bought no knowledge.

**Diagnosis.** The instrument was wrong for the question. A 100-game match
resolves nothing finer than **±70 Elo**; 400 games gets to **±35**. Real search
improvements are worth 10–30 Elo. A 100-game verdict on a 20-Elo change is
*noise wearing a number*.

**Fix — the most valuable thing learned in this project.** Match the instrument
to the change:

- **Score-neutral changes** (faster eval, cheaper movegen): use **node count**.
  It is exactly deterministic. Identical node totals prove the search made every
  same decision, so the change *cannot* have altered play. This turns an
  overnight match into a 30-second check — and it's *stronger* evidence, because
  it's a proof rather than a statistic.
- **Behaviour changes**: self-play, 400 games minimum, never two concurrently.

The catch: node determinism only holds because the bench seeds the root RNG. The
root shuffle changes how much the search prunes, so unseeded counts don't
reproduce and the method silently stops working. That's now guarded by
`test_node_count_is_reproducible_for_a_seeded_search`.

### 4. A benchmark that couldn't see improvements
**Problem.** Self-play used a depth cap of 6 as a "safety net," assuming the
clock always stopped the search first.

**Diagnosis.** Measured it: at the 0.2s budget, **depth 6 completed naturally in
4 of 7 realistic positions**. The cap was binding, not the clock.

**Why it mattered.** A faster engine in a cap-bound position has *nowhere to
spend the speed*. Every speed optimization would measure as 0 Elo no matter how
much it really helped. The measuring instrument had a hard ceiling and was
silently reporting it as a result.

**Fix.** `DEPTH` raised to 12 — above what the budget can reach, leaving the
clock as the only binding constraint.

### 5. The engine was playing a faster time control than it was given
**Problem.** Bot was blundering in positions where it had time to spare.

**Diagnosis.** Built `tm_replay.py` to replay all 16 real online games, parse
`%clk` annotations for actual time spent, and grade every move. Two findings:

- It finished **sixty-move games with 28–48% of its clock unspent.**
- **73% of its blunders/mistakes/missed wins fell in moves 21–40** — 8% and 7%
  error rates, against 1% in moves 1–20 where the opening book answers anyway.

**Root cause.** `clock_move_budget` divided the remaining clock by a constant 30.
Dividing by a constant **decays geometrically**, so the clock is never actually
spent — it just asymptotes. Time was being hoarded forever and left on the table
at the end.

**Fix.** Divide by an *estimate of moves remaining* instead. Middlegame budget:

| Time control | Moves 21–40, before | After | Change |
|---|---|---|---|
| 5+0 | 3.7s | 5.4s | **+46%** |
| 10+2 | 9.3s | 12.9s | **+39%** |

Opening damped (5+0 move 1: 10.0s → 5.7s), unspent clock after a 45-move game
cut from ~25% to 18%.

**Near-miss worth recording.** The first draft engaged its safety guard below
60s — which in a 5+0 game means hoarding from about move 35, *precisely inside
the band where the errors happen*. A simulation caught it flagging at move 77.
The shipped version uses 25s/10s tiers and survives a marathon identically to
the old rule (both reach move ~124).

### 6. The heuristic that measured backwards — twice
**Problem.** The headline feature: "know when to think longer." Standard idea —
if the root best move keeps changing between iterations, the position is sharp,
so extend.

**Diagnosis, attempt 1.** Measured a uniform 1.01x. The mechanism **wasn't
firing at all**: I counted every best-move change, but depths 1–3 always flip,
so the signal was drowned. Fixed with a decaying accumulator.

**Diagnosis, attempt 2.** Now it fired — *backwards*, at 0.64x. I traced it
per-iteration and found the fault was in **my test labels, not the code**. I had
hand-picked Kiwipete as "hard" and a rook endgame as "easy." The engine picks
the same move at every depth in Kiwipete (calm) and flaps all search long in the
endgame (unstable). **My labels were exactly inverted.**

**Resolution.** Rebuilt the instrument (`tm_allocate.py`) on *real blunders from
real games* — the only labels not contaminated by my guesses. Against those:

| Rule | Critical/routine time ratio |
|---|---|
| Existing panic rule (binary score-drop) | **1.34x** |
| + continuous response + stability signal | 1.11x |
| + continuous response only | 1.36x (a wash) |

**The planned feature was worse than the crude rule it was meant to replace.**
Reverted; only the negative result is committed, as a comment where the next
person will look.

**Why stability backfires here:** in quiet endgames the root best move flaps
between moves of *identical* score, so it reads as maximally unstable exactly
where there's least to think about.

**The part that matters most:** a self-play match would have called this whole
change "neutral" after a full night, with **no way to distinguish "didn't work"
from "never fired."** Both failure modes were caught in minutes by an instrument
that observed the mechanism directly.

### 7. Production incident — HTTP 429 lockout
**Problem.** Bot appeared online but accepted challenges without ever playing.
Error log full of `RateLimitedError`.

**Diagnosis.** Lichess rate-limits `/api/stream/event`. Restarting the bot
repeatedly while iterating on config tripped a 429 the bridge couldn't recover
from — it retried *faster* than the ~60s cooldown, so it could never escape. Made
worse by orphaned `multiprocessing` children from previous runs holding streams
open, invisible to a normal process check.

**Fix.** Sweep orphans explicitly (`ps aux | grep "lichess-bot/.venv"`), then one
clean start and wait in silence. Operational rule adopted: **batch all config
edits, then exactly one restart cycle.**

---

### 8. Losing 42 of 43 games, and why that was a config bug

The bot went 1/43 against Lichess opponents averaging 2928. Read at face value
that is a damning number, and it triggered a full "the engine is
over-engineered, rebuild it from scratch" review — including a proposal to
migrate to bitboards.

The API told a different story:

```
"count": { "all": 47, "rated": 0, "win": 5, "loss": 42 }
"perfs": { "blitz": { "games": 0, "rating": 3000, "rd": 500, "prov": true } }
```

**`rated: 0`.** Every game had been played casual, so the rating never moved off
Lichess's provisional 3000 — and matchmaking used that 3000 to choose
opponents. It is a closed loop with no exit: casual games → rating never
updates → stays 3000 → paired with ~2900 bots → lose everything → still no
rating feedback.

The setting was mine, chosen as a safety measure when first deploying. I never
asked what it did to the *measurement*.

Two independent instruments then showed the engine was not the problem.
Stockfish at depth 14 over all 43 games put our blunder rate at **0.4%** (5 in
1289 moves) — not an engine that hangs pieces, an engine consistently slightly
worse than a much stronger opponent. And a calibration ladder against
`UCI_LimitStrength` Stockfish returned:

| Stockfish level | Our score | Implied rating |
| --- | --- | --- |
| 1600 | 19.0/20 | ~2112 |
| 2000 | 13.5/20 | ~2127 |
| 2400 | 4.0/20 | ~2159 |

Three levels agreeing within 47 Elo. Against 2928-rated opposition, a 2133
engine is *expected* to score 0.44 points in 43 games. It scored 1.0 — better
than its rating predicted.

**What it cost:** the entire time-management program had been tuned against
those games. Not wrong work, but work whose evidence base could not support any
conclusion — an 1800 engine and a 2400 engine both score ~0% at that gap, so
the sample was structurally incapable of distinguishing them.

**The general lesson, which is the one worth keeping:** I had built three
increasingly sophisticated analysis tools on top of a dataset without ever
checking that the dataset could express the thing being measured. Sophistication
downstream cannot recover a signal that was never sampled. The fix — one config
line, `challenge_mode: rated` — was trivial. Finding it took reading the raw
API response instead of the scoreboard.

### 9. Rejecting the bitboard rewrite on evidence

The natural next move after "the engine is too complex for its performance" was
to rewrite the board representation as bitboards — the standard answer in
chess programming, and the one every reference recommends.

Measured first, same perft, make/unmake at every ply:

| Engine | Representation | Host | Nodes/sec |
| --- | --- | --- | --- |
| python-chess | **bitboard** | CPython | 335,510 |
| PyCheckmate | mailbox + piece-sets | CPython | **392,994** |
| PyCheckmate | mailbox + piece-sets | PyPy | **958,410** |

Our mailbox engine is already 17% faster than a mature bitboard library on
CPython. The reason is that the bitboard advantage is a *C* advantage:
`attacks & ~own` is one machine instruction over 64 squares, but in Python every
`&` allocates a heap integer, and Python has no `uint64` — bit 63 silently
promotes into arbitrary-precision arithmetic. Meanwhile mailbox with piece-sets
iterates only the ~16 pieces that exist.

Profiling closed the argument: move generation is **37%** of search time, so by
Amdahl's law even an infinitely fast generator caps out at a 1.6× speedup —
roughly half a ply. Weeks of work on the most correctness-critical code in the
project, in a direction the benchmark said was slower.

**The instinct behind the request was right, the mechanism wasn't.** The real
levers for depth are searching *fewer* nodes (ordering) and incremental
evaluation, not visiting nodes faster.

### 10. An engine nobody could see

The UCI adapter emitted no `info` lines at all — no depth, no score, no nodes.
Lichess showed nothing, and no record existed of what depth a real game reached.
Every diagnostic in this document had to be reconstructed offline from finished
PGNs, which cannot see what the engine actually thought at the time.

Adding them took an hour, and the first run exposed a bug they would have caught
weeks earlier: `go movetime 4000` returned after **452ms**, having stopped at
depth 5. The clock path set an unlimited depth; the `movetime` path fell through
to `DEFAULT_DEPTH = 5`. Lichess was unaffected (the bridge sends `wtime`/`btime`),
but every movetime-driven test had been measuring a depth-capped engine.

Fixing it changed the move played on the test position.

**Observability is not a nice-to-have on a system you are trying to measure.**
The whole project had been running instruments against a black box.

### 11. A third of the clock, thrown away

With `info` lines available, the search turned out to be spending 58% of a 3s
budget and 69% of a 5s one.

Two rules combined to cause it. `_search_root` discarded a timed-out iteration
*wholesale*, and because starting an iteration you couldn't finish was therefore
pure waste, the soft-stop gate refused to begin one past 45% of the budget. The
second rule was a rational response to the first.

The first is the real defect. Root moves are ordered best-first from the
previous iteration, so a partial pass has already examined the most promising
candidates — it either confirms the previous best or replaces it with a move
that outscored it a ply deeper. Both are strictly better information than
stopping early. Keeping the partial result let the gate move to 0.9:

| Budget | Before | After |
| --- | --- | --- |
| 3.0s | 1.73s (58%) | 3.03s (101%) |
| 5.0s | 3.44s (69%) | 5.01s (100%) |

That then exposed a second-order problem: the clock was sampled every 2048
nodes (~58ms), an error that is near-constant in *time* and therefore only
bites when the budget is small — a 0.1s budget overran by 41%, exactly the
situation a nearly-flagged clock produces. Sampling every 512 nodes quartered
it for 0.6% on the benchmark, **with the node count unchanged** — which is the
proof that the search itself was untouched.

### A negative result expired without anyone noticing (2026-07-21)

Best-move stability — narrowing the time gate when successive search
iterations keep returning the same root move — was built, measured, and
deleted months earlier. It scored 1.11x against the crude panic rule's 1.34x
on the question "does the engine think longer on positions it actually
blundered". A comment was left in front of `PANIC_SCORE_DROP` recording both
the verdict and the reason:

> in quiet endgames the root best move flaps between moves of *identical*
> score, so it reads as maximally unstable exactly where there is least to
> think about

When the Phase 1 plan called for building it again, that comment was the
reason to *check* rather than the reason to skip. The check said the premise
was gone. Ties can no longer displace the incumbent: `_search_root` compares
with a strict `score > best_score` and searches the previous iteration's best
move first, so an equal-scoring rival is examined second and loses. Measured
over 12 positions and 84 iteration transitions:

| positions | best-move change rate | equal-score changes |
| --- | --- | --- |
| quiet | 2% | **0** |
| sharp | 24% | **0** |

The flapping the note describes is now literally zero, and the signal
discriminates 12x in the direction it was supposed to. Nobody set out to fix
it — it fell out of an unrelated change that reordered root moves best-first
so aborted iterations could be kept.

Rebuilt on that basis, the gate now slides from 0.9 down to 0.5 of the budget,
one step per consecutive stable iteration, with panic overriding it outright.
Share of a 3s budget actually spent:

| | off | on |
| --- | --- | --- |
| quiet | 100.3% | **71.9%** |
| sharp | 100.4% | 95.5% |

It takes clock from positions with nothing left to find and leaves sharp ones
alone — which is the behavior the first attempt was aiming at and got
backwards.

**The transferable lesson is about the shape of the record, not about chess.**
A measured negative result is only valid while the code it measured still
exists, and nothing announces when that stops being true. What made the
expiry detectable was that the note recorded the *mechanism* rather than the
verdict. Had it said "tried best-move stability, measured worse, don't
rebuild", skipping would have been correct on the evidence available and wrong
in fact — and the error would have been invisible, because a thing not built
produces no symptom.

One caveat kept deliberately: this measures **clock reallocation, not Elo**.
The original experiment's 1.36x-vs-1.34x result is a fair warning that the
signal working does not mean the change is worth anything. Returning time to
the endgame only pays if the endgame spends it well, and only the rated-games
run can say.

### Staged move ordering: built, measured, reverted (2026-07-21)

`docs/ENGINE_V2_PLAN.md` §5.3 lists staged generation — "yield TT move → captures →
killers → quiets, so a cutoff on the TT move never pays for generating quiets
at all… a node-count win *and* a time win". Instrumenting the search first
turned that from a slogan into numbers, over 13,534 generating nodes:

| | share of generating nodes |
| --- | --- |
| any beta cutoff | 71.0% |
| cutoff on the first move tried | 62.8% |
| cutoff on the **TT move** specifically | 18.2% |
| **cutoff before any quiet was needed** | **46.0%** |
| quiet share of generated moves | 93.3% |

The TT-move framing undersells it by 2.5x — only 25% of nodes have a TT move
at all, and most first-move cutoffs come from MVV-LVA and killers rather than
the table.

**Two measurements then redirected the work, and a third killed it.**

*Staged generation is worth little here.* A noisy-only pass costs **78-80%** of
a full pass in typical positions, because the generator walks every piece and
every ray either way — `captures_only` merely declines to append. So skipping
quiets saves ~20% of generation, and `0.46 x 0.20 x 0.37 ≈ 3%` of search time,
before paying for a second stage on the other 54% of nodes.

*Ordering looked like the better target.* Scoring and sorting costs **35-41%**
of combined generate-and-order time, and unlike generation it is entirely
skippable for moves never searched. Estimated ~9%. So the build became staged
*ordering*: partition by a board lookup per move, score and sort only what
outranks a killer, and score the remaining ~93% lazily.

*It measured neutral.* Best-of-5 back to back, CPython 3.29-3.33s against a
3.27-3.59s baseline; PyPy 2.59-2.68s against 2.60-2.88s. Overlapping ranges on
both interpreters, so by this project's own rule there is nothing to believe.
Reverted.

**Why the 9% did not appear** — the part worth keeping, because it tells the
next attempt what to fix. The saving lands on 46% of nodes, but the machinery
is paid on 100% of them: a generator's per-yield cost, a partition pass over
every move, and a scorer promoted from a closure to a six-argument module
function so both paths could share one definition. Python call overhead on
every node cancelled the scoring skipped on some of them. A version that keeps
the closure and avoids the generator might still win; this one had its cost in
exactly the place its benefit was supposed to come from.

**One sub-result is solid and worth reusing.** Staged *yielding* with eager
scoring reproduces the old order exactly — 59,410 nodes against 59,410 — which
proves the band partition is sound (first stage >= 900,000, losing captures
held back below killers at `300_000 + SEE`). The node count only moved once
scoring went lazy, to 59,092: stage-2 quiets get scored against a history table
that stage-1 subtrees have already updated. Fresher information, 0.5% fewer
nodes, and a reminder that lazy scoring is not automatically behavior-neutral
even when lazy *ordering* is.

### Texel tuning: the tool works, the dataset does not (2026-07-22)

Mistake M7 is that ~34 evaluation constants were hand-picked and never fitted,
and §7.5 put Texel tuning at 50-100 Elo — the highest-value strength item never
attempted. `engine/tools/tune.py` now implements it: replay the bot's PGNs into
positions labeled by game result, fit the sigmoid constant K, then coordinate
descent on the weights against mean squared error.

Two safeguards were built in from the start rather than added after a bad
result, and they are the reason this entry exists:

- **Split by game, not by position.** Positions within one game share pawn
  structure, material and result, so a position-level split leaks the answer
  across it.
- **Keep only what improves error on games the fit never saw.** Training error
  always falls; that is what fitting means.

**Run to convergence, it overfits outright.** Training error fell 33% (0.0871
-> 0.0587) while held-out error bottomed at round 3 and then climbed to 0.1401
— worse than not tuning at all. The converged weights were chess nonsense:
bishop below knight, knight outposts penalized, isolated pawns rewarded, every
passed-pawn bonus negative.

**Early stopping rescued a plausible-looking 5.9% held-out improvement — and
that turned out to be noise too.** Repeating the entire fit across four
different game splits:

| split | start valid | best valid | change |
| --- | --- | --- | --- |
| 1 | 0.0938 | 0.0909 | -3.1% |
| 2 | 0.1089 | 0.1022 | -6.2% |
| 3 | 0.1285 | 0.1285 | **+0.0%** |
| 4 | 0.0661 | 0.0543 | **-17.8%** |

The answer ranges from nothing to 18% depending only on which 32 games are held
out, and the *starting* error varies 2x across the same splits. The 5.9% was one
draw from that distribution.

The cause is volume: 127 usable games give **3,231 quiet positions**, about 111
per parameter, where the method wants thousands. **The tuned values were not
applied.**

This is the ±70-Elo-instrument mistake in a new costume — a number that looks
like a result because it came out of an optimizer, on a sample too small to
carry it. The difference this time is that the check was built before the
number existed, so it cost one afternoon instead of a night of matches. The
tool is kept and re-runs cheaply; the gate for believing it is that the
split-to-split spread above collapses.

### The dataset did exist — the loader was the limit (2026-07-22)

The entry above concluded "re-run it once the bot has played several hundred
more games", and the plan duly carried that as one of three reasons the
validation run needed ~600 games. Lucas asked the obvious question — *why are
we not using an existing dataset?* — and the answer was that nobody had
checked.

`load_positions()` reads PGNs out of the bot's `game_records`. Nothing else
about the method requires that; it was simply the input format the tool was
born with, and it quietly turned **"we need more data" into "we need to play
more games"**. `quiet-labeled.epd` is 725,000 already-quiet labeled positions
in a 39 MB download that has been public for years. Texel's own paper used 8.8M
positions from 64,000 games.

The arithmetic that should have been done first: 600 bot games is roughly 15,000
positions, still **~50x short** of what the method wants. The eight days would
have bought a second noisy fit.

What it actually took, all inside `engine/tools/tune.py` with `engine/`
untouched:

| | |
| --- | --- |
| `GameState.from_fen` on a 4-field EPD FEN | already worked — accepts >=4 fields, defaults the clock |
| new code | `load_epd()`, ~60 lines, plus a per-position result label so both loaders feed one splitter |
| uncached `evaluate()` | 20.1 us CPython vs **2.25 us PyPy** — 1.6 s per pass over 725k |
| memory | **6.6 KB per `GameState`**, so 725k would need ~4.6 GB; the default samples 200,000 (~1.3 GB) |

Sampling takes every Nth *block* of 512 lines rather than every Nth line, which
keeps both properties that matter: blocks stay contiguous, so neighbouring
positions from one game do not straddle the train/validation cut, and the blocks
taken are spread through the file instead of being a prefix of it.

Two cores go to running different `--seed` values side by side rather than into
a worker pool inside one fit. The verification needs 3-4 seeds either way, so
both spend the same hour, and seed-level parallelism costs no code and loses
only one result if something crashes.

**Nothing is applied yet.** Applying the values is a behavior change, and
`PIECE_VALUES` is shared with the search's SEE, so it moves move ordering as
well as scoring — that needs an SPRT, after the current validation run. The fit
itself waits for the bot to be down, because ~30 min of a saturated core would
starve the engine in the rated games that run exists to collect.

The transferable lesson is not about chess: **when a tool appears to need data
you do not have, check what its loader can read before going to collect any.**
The measurement discipline in this repo is aimed at not believing bad numbers,
and it worked — but it had nothing to say about a question that was never asked.

### The fit on 725k positions: the spread collapsed (2026-07-22)

Four seeds, 200,000 sampled positions each, **5,155 training positions per
parameter** against 106 before. Logs kept in
`~/.local/share/pycheckmate/tune-runs/`.

| seed | start valid | best valid | change |
| --- | --- | --- | --- |
| 1 | 0.065585 | 0.063511 | -3.16% |
| 2 | 0.066302 | 0.064384 | -2.89% |
| 3 | 0.066325 | 0.064223 | -3.17% |
| 4 | 0.064771 | 0.063169 | -2.47% |

**This was the gate.** The previous run answered -3.1%, -6.2%, +0.0% and
-17.8% depending only on which games were held out, with the *starting* error
varying 2x; the answer was a draw from a distribution, not a measurement. The
spread is now 0.7 points and the starting errors agree within 2.4%. Volume was
the blocker, exactly as suspected — but the fix was the loader, not more games.

Two results matter more than the error:

**`PIECE_VALUES` did not move, in any seed.** The hand-picked 320/330/500/900
were already at the fit's optimum. This also removes the change's main risk:
the search shares `PIECE_VALUES` with static exchange evaluation, so a shift
there would have moved move ordering as well as scoring. It does not.

**The values are coherent as chess**, which the last run's were not. Passed
pawns are the clearest case, and they read as nonsense until you check the
indexing — index 1 is *one step from promotion*, not one step advanced:

- Endgame passers keep their weight (`_END[1]` 180 -> 156-172).
- Middlegame passers lose most of theirs (`[1]` 120 -> 40-72), and the ranks
  furthest from promotion go slightly *negative* (`[4..6]` 30/20/10 -> about
  -18/-12/-22).

That is the eval's own comment, fitted: *"with heavy pieces still on, the same
passer is often just a target."* The hand-picked column never expressed it.
Compare the previous run, where *every* passed-pawn bonus went negative
including the endgame column — that was noise, this is a shape.

Two terms to treat as open questions rather than results:

- **`ROOK_ON_SEVENTH_BONUS` 20 -> 4**, all four seeds agreeing. A rook on the
  seventh is a real and well-known asset, so either the dataset's quiet filter
  removes the positions where it pays, or the term overlaps something already
  scored. Agreement across seeds means the fit is consistent, not that it is
  right.
- **`MOBILITY_BONUS[2]` (knight) 4 -> 1** while rook goes 2 -> 4 and queen
  1 -> 4. Coherent as a redistribution toward sliding pieces, but it is the
  other place the fit contradicts received wisdom.

**Nothing is applied.** Held-out error is not Elo: it says the evaluation
predicts game outcomes better, not that the engine plays better, and the two
come apart when a term also feeds search behavior. Applying these needs an
SPRT, and the machine cannot run one while the bot plays.

**Correction, same day: all four seeds read the same biased 82% of the file.**
A cold review of the new loader found that `blocks[::stride][:wanted]` does not
thin a file out — integer division always over-strides, so the truncation
discards exactly the tail the stride existed to reach. At the 200k default the
last 17.6% of `quiet-labeled.epd` was unreachable, and `--seed` could not
rescue it because the seed reshuffles blocks *after* selection. So the four
seeds above are four splits of one biased sample, which weakens the
spread-collapse argument they were run to make. The values are parked
unapplied on branch `texel-tuned`; the fit was re-run on the fixed sampler
before anything was measured. Worth stating plainly: the check that would have
caught this is the one the test file did have — it asserted the right property
with the one input size that cannot expose the bug (6 blocks, 2 wanted, where
the stride happens to be exact).

### The re-fit: the bias did not change the answer (2026-07-22)

Four seeds again, this time reading the whole file.

| | starting-error spread | answer spread |
| --- | --- | --- |
| original fit, 3.2k positions from our PGNs | 2x | **17.8 points** |
| EPD fit, biased to 82% of the file | 2.4% | 0.7 points |
| **EPD fit, whole file** | **1.0%** | **0.38 points** |

Held-out error fell 2.73%, 2.57%, 2.92%, 2.95%. Seventeen of the 24 moved
parameters have three or more seeds agreeing *exactly*, and `PIECE_VALUES`
again did not move in any seed — which is what keeps this change out of the
search, since static exchange evaluation shares those values.

**The sampling bias turned out not to matter.** The values land essentially on
top of the biased fit: `ROOK_ON_SEVENTH_BONUS` 20 -> 8 in all four seeds, the
same mobility redistribution toward sliding pieces, the same passed-pawn shape.
The file was homogeneous enough that the missing 17.6% carried no distinct
signal.

That is worth being careful about rather than relieved by. The fix was still
necessary, because *without it there was no way to know* — "the tail probably
looks like the rest of the file" is an assumption about someone else's dataset,
and the point of the exercise was to stop assuming things about the input. A
bug that would have mattered and a bug that happened not to are
indistinguishable until you remove it. What the agreement does buy is
confidence in the earlier run's conclusion, which was drawn before anyone knew
the sampler was broken.

Applied as `94efc2d` on branch `texel-tuned`, unmerged: held-out error is not
Elo. The SPRT decides.

### Contaminating a live SPRT while documenting how not to (2026-07-22)

The rule in `CLAUDE.md` is explicit and predates all of this: *the bot and any
timing instrument cannot run together — `sprt`, `calibrate` and `bench` timings
all need the machine to themselves.* It was broken anyway, during the very
session that added the memory-budget rule it exists to protect.

While an SPRT was live at concurrency 2, the following ran alongside it: two
`bench` invocations, several depth-7 PyPy search probes with 30-second limits,
and repeated test suites. Each probe holds its own transposition table and
evaluation cache, so this is the concurrency-4 memory failure again, arriving
through a side door.

The damage, from the match log:

- **22 time forfeits out of 436 games**, none before game 201, and clustered
  from 384 to 417 — exactly the measurement window.
- Overruns of 261s, 540s, **925s** on a 60-second clock: the swap signature,
  not any plausible search behaviour.
- Asymmetric: `new` lost 15 of them, `base` 7, so the corruption biased the
  result *against* the change under test.

Recomputing from the PGN over the 416 games that finished normally:

| | games | score | Elo |
| --- | --- | --- | --- |
| as reported by fastchess (all games) | 436 | 54.17% | +29.0 ± 29.5 |
| **excluding time forfeits** | **416** | **55.05%** | **+35.2, CI [+1.9, +69.2]** |

Two things follow, and the second matters more than the first.

**The filtered number is evidence, not a verdict.** Dropping games after seeing
them is exactly how analyses get biased, even when — as here — the exclusion
criterion is environmental rather than chess-related. It is quoted as a
sanity check on direction, and the SPRT's own LLR, which still contains the
corrupted games, remains the thing that decides.

**A conservative contamination is survivable; the reverse would not be.** The
bias runs against the change, so if the SPRT still concludes H1, that
conclusion is safe. Had it run the other way, the whole run would have to be
discarded. That asymmetry is luck, not design, and the rule exists precisely
because the direction of contamination is not something you get to choose.

The general lesson is one this log keeps re-learning in new costumes: **an
instrument sharing a machine is not an instrument.** Twice now the harness has
quietly changed what it measured — the clock-fidelity trap, the concurrency-4
memory failure — and this is the third, differing only in that the interference
came from the person watching the experiment.

### Move ordering: where the headroom is, and why history malus failed (2026-07-22)

With the evaluation's optimization space measured out, the remaining lever is
searching *fewer* nodes rather than making each node cheaper — move ordering.
The standard metric is the share of beta cutoffs found on the **first** move
tried, since that is what alpha-beta needs to prune a whole subtree.

**Baseline: 88.4%**, over 22,681 cutoffs across three depth-7 searches (97.2%
within the first three, mean rank 0.34). Strong engines target 90-95%, so there
was a few points of headroom. Splitting it by move type says exactly where:

| cutoff move | on 1st try | later | first-move rate |
| --- | --- | --- | --- |
| captures | 15,302 | 449 | **97.2%** |
| quiet | 4,739 | 2,191 | **68.4%** |

**Capture ordering is already near-perfect** — TT move plus MVV-LVA plus SEE
demotion leaves almost nothing on the table, so `capture history`, the item the
plan carried from `ENGINE_V2_PLAN.md` §7.5, would buy essentially nothing. 83%
of all late cutoffs are quiet moves. That is a plan item retired by five
minutes of instrumentation.

So the change built instead was for the quiet table: **history gravity**
(scores saturate towards a ceiling rather than accumulating forever) plus
**history malus** (quiet moves searched *before* the cutoff move are evidence
against themselves, and were previously ignored entirely — only the winner was
rewarded, so refuted moves kept whatever stale score they arrived with).

**It measured worse and was reverted.**

| position | baseline | with malus | |
| --- | --- | --- | --- |
| opening | 34,528 | 35,976 | +4.2% |
| middlegame | 23,423 | 30,627 | **+30.8%** |
| tactical | 33,872 | 34,016 | +0.4% |
| endgame | 19,705 | 15,585 | -20.9% |
| **total** | **111,528** | **116,204** | **+4.2%** |

First-move rate moved 88.4% -> 88.6%, i.e. not at all. Node counts are exact
here rather than noisy, because the bench seeds `_root_rng`.

Two mechanisms are worth recording, since a future attempt will meet both.
`HISTORY_MAX` at 16,384 against a bonus of `depth * depth` (≤49 at these
depths) makes the gravity term almost inert — `current * bonus / 16384` rounds
to nothing until a score is already huge — so what actually got measured was
the malus alone. And the malus as written debits *every* earlier quiet move by
the full bonus, which punishes moves for having been ordered early rather than
for being bad; killers and previously-good moves are exactly the ones sitting
in that list. The endgame's -21% suggests the idea is sound where the quiet
move count is small, and the middlegame's +31% that it is actively harmful
where it is large.

Stopped here deliberately rather than tuning the malus, on a stop rule agreed
before the work started: ship at >=90%, revert otherwise. The alternative is an
open-ended search over a metric that is a *diagnostic*, not a deliverable.

### The evaluation accumulator: measured before building, and dropped (2026-07-22)

The plan's headline remaining item was an incremental evaluation accumulator —
track which pieces a move changed and adjust a running score, instead of
recomputing `evaluate()` at every node. The claim was that it "kills the 22%
evaluation slice, makes the 1M-entry `_EVAL_CACHE` deletable, ~+0.3 ply".

Decomposing `evaluate()` under PyPy over four representative positions, by
stubbing one term at a time:

| slice | cost | share | decomposable per piece? |
| --- | --- | --- | --- |
| mobility (ray walking) | 0.87 µs | 43.2% | **no** |
| **material + PST** | **0.12 µs** | **5.8%** | **yes** |
| pawns / rooks / king / outposts | 1.03 µs | 50.9% | **no** |
| total | 2.02 µs | | |

**An accumulator reaches 5.8% of the evaluation**, which is about 1.3% of
search time. Not 22%.

The reason is structural rather than incidental. Material and piece-square
values are the *only* terms that are a pure sum over pieces, and the loop that
collects them has to run anyway — mobility needs it, the pawn lists need it,
the rook and knight lists need it. So the accumulator does not remove a loop;
it removes two array lookups from inside a loop that keeps running. Everything
costly depends on the whole board configuration: move one piece and every
sliding piece whose ray crosses the vacated or occupied square has different
mobility.

All three original claims fail. Not 22%; `_EVAL_CACHE` stays plainly worth
having against a ~1.9 µs evaluation; and +0.3 ply does not follow from 1.3%.

The obvious next candidate was a **pawn hash** — the classic answer for pawn
structure, which depends only on pawn placement, and pawns move far less often
than pieces. Measured rather than assumed, and it does not rescue this either:

- **Pawn-structure hit rate: 92.4%** over 49,546 evaluations across three
  depth-6 searches, so the cache would work.
- But **the post-loop terms it could serve are only 0.32 µs — 16% of
  `evaluate()`**. Stopping the evaluation right after the two piece loops costs
  1.70 µs against the full 2.02 µs.
- And it cannot skip the loops, because they are fused: the same pass that
  collects pawn files and square colours also does mobility and the rook,
  knight and bishop lists. In engines where a pawn hash pays, the pawn
  evaluation is a *separate* pass that can be skipped whole.

Ceiling on a pawn hash here: roughly 0.3 µs, ~15% of the evaluation, ~3% of
search time — better than the accumulator and still not worth delicate new
caching machinery.

**The honest conclusion is that `evaluate()` has no large safe win left.** Its
dominant cost is mobility at 43%, which sits inside the loop and depends on
whole-board occupancy, so it is cacheable only by something keyed on the entire
position — which is what `_EVAL_CACHE` already is. The architecture-level
optimization has already been done.

That redirects the effort rather than ending it: the remaining lever is
searching **fewer nodes** rather than making each node cheaper, which is move
ordering — and it is verified by exactly the same 8-second node count.

The transferable part is the sequencing. This took one measurement of about
thirty lines, and it retired a feature that would have been days of delicate
make/unmake plumbing — the exact code path where the 50-move clock bug hid for
months. **Estimate the ceiling of an optimization before building it**, because
the ceiling is usually cheaper to measure than the optimization is to write.

### Settling a clock constant offline (2026-07-22)

`MIN_MOVES_TO_GO` was raised 18 → 28 to push thinking time into the endgame,
where 32% of our moves and **47% of our blunders** were being played on 8–12%
of the clock. The plan's way of checking that was ~600 rated games: eight days,
±28 Elo.

But "did the clock move where we aimed it" is a **mechanism** question, not a
strength question, and the two have wildly different costs. A win rate is one
bit per game, so it needs hundreds of games. A clock allocation is one number
per move — ~60 observations per game — and every game we have ever played
already carries per-move timings in `game_analysis.jsonl`, lifted from the
PGN's `%clk` tags. `engine/tools/clock_replay.py` recomputes the allocation for
any value of the constant, over games that already happened, in about a second.

On the 41 games of the current build:

| phase | actual | MMTG=18 | MMTG=28 | MMTG=40 |
| --- | --- | --- | --- | --- |
| 1–15 | 20.2% | 33.4% | 35.2% | 38.2% |
| 16–30 | 41.7% | 32.8% | 33.5% | 30.2% |
| 31–45 | 25.4% | 23.0% | 19.1% | 17.9% |
| **46+** | 12.7% | **10.8%** | **12.2%** | **13.7%** |

The change does what it claims — moves 46+ gain 1.4 points of clock share,
2.80s → 3.00s per move — and it is **smaller than the plan implied**. That
estimate came from simulating a 90-move 5+0 game; our games run ~62 moves on
600s, and an absolute move-count floor binds much later there.

**The first version of the tool was wrong, and the error is the interesting
part.** It reconstructed the clock from what the games *actually spent*, which
pins every setting to the same trajectory — and that breaks the exact feedback
loop the change relies on, since a bigger divisor is a thinner slice *now* but
leaves a larger clock alive *later*. Measured against a fixed history, a bigger
divisor can only look worse at every phase, by construction. The tool duly
reported that raising the constant **hurt** the endgame by 4.1 points.

It was caught only because that answer contradicted a prediction that had a
mechanism behind it. An instrument disagreeing with a mechanistic prediction is
a reason to audit the instrument first, not the prediction — and here the
instrument was simulating a counterfactual while holding fixed the very
quantity the counterfactual changes.
`test_a_higher_floor_moves_time_into_the_endgame` pins the direction now.

Two things it deliberately will not judge: whether the reallocation *helps*,
and anything about the best-move stability exit, whose gate depends on a
stability count the records do not carry.

### The SPRT harness was starving itself (2026-07-22)

The first attempt to SPRT anything failed in a way that looked like an engine
bug and was not. Every game ended with **both** engines overrunning the 60s
clock — by 131s to 212s — and forfeiting, and the overrun grew with the length
of the game. fastchess's trace ended on "Engine base is thinking" and never
came back.

Ruled out one at a time, all negative: the tuned values (the untouched
baseline hangs too), the interpreter (PyPy resolves correctly), time
management (clocks stepped 60s down to 50ms, every reply under 0.94s), and the
opening book (12 sampled positions, all ~1.1s).

The cause is memory. Each engine holds a transposition table of up to
`uci.TT_MAX_ENTRIES` = 2,000,000 entries plus `eval._EVAL_CACHE` at 1,000,000,
and sampling RSS through a real game shows **460-625 MB per process partway
through 114 plies, still climbing**. Concurrency N runs 2N engines, so the
default of 4 put eight of them on this machine's 8 GB. It swapped; every
search slowed by orders of magnitude; the clock is simply what noticed first.
And because the caches grow as a game goes on, so did the overrun — the one
symptom that had looked most like a search bug is the plainest evidence for
memory.

Verified at concurrency 1: two complete games, 45 moves each, longest search
1.26s, both terminated normally with no forfeit. `sprt.py` now defaults to 2
(four processes, ~2.5 GB), which also sits under the CPU limit already
recorded here.

The transferable lesson is that **the instrument's own resource budget is part
of the measurement design.** This project has now lost time twice to a
measurement harness that quietly changed what it was measuring — first the
clock-fidelity trap, where scaled test clocks moved the hoarding tiers to a
different point in the game, and now this. Both presented as engine defects.
Neither was.

---

### The Texel fit, judged and merged — and the gap it exposed (2026-07-23)

The fitted constants finally got their SPRT. `texel-tuned` (24 fitted eval
constants) vs master, 60+0, concurrency 2, run unattended to a **pre-committed
1,300 games** — the target fixed in advance precisely so the run could not be
stopped the moment the interval first cleared zero (optional stopping is the
bias that fixed target exists to defeat).

**Result: +19.5 ± 17.0 Elo, LOS 98.8%**, pentanomial [92, 92, 240, 103, 123] —
123 double-wins against 92 double-losses. As pre-committed, this is a
fixed-size match, not an SPRT pass: the LLR was 1.03 against the ±2.94 bound at
1,300 games and would have needed the full 2,000-game cap to resolve formally.

Then the clean recompute. A stretch of the early games was contaminated by
running bench and PyPy probes alongside the live match (documented above);
parsing the PGN and dropping the **28 time forfeits plus one illegal move**
leaves 1,287 clean games reading **+20.0 Elo**. The contamination biased
*against* the change — the forfeits fell on the tuned side — so the raw match
was conservative, and the clean number is the one to quote: **+20 Elo, real.**

**The calibration that followed is the more interesting finding.** Running
`calibrate.py` on the merged engine bracketed the 50% crossover at Stockfish
**~2400** (75% at 2200, 62.5% at 2300, 52.5% at 2400) — far above the ~2133 the
project measured in July. A +20-Elo tune cannot account for a +270 jump, so the
gap demanded an explanation, and the two hypotheses were *real engine
improvement* versus *instrument drift* (a newer Stockfish playing differently at
a given `UCI_Elo`).

The decisive test holds the instrument fixed and swaps only the engine:
re-calibrate the **July v1 engine** under *today's* Stockfish. It read **~2180**
(72.5% / 42.5% / 27.5% at 2000 / 2200 / 2400) — the same engine on the same
ruler as its original ~2133, consistent within the ±150 that 20 games per level
allows. **Drift is ruled out; the instrument is stable.** The jump is therefore
real: v1 ~2180 → tuned ~2400 on the same day is **≈ +220 Elo**, of which the
tune is +20 and the remaining **≈ +200 is the Phase 1 bundle** — the
50-move-rule-in-search and mop-up fixes chief among them, which stop the engine
scoring won-but-drawn endgames as wins it never converts. Those four changes
shipped unvalidated in July; this measurement retroactively vindicates them.

Two honest limits on that number. The +200 is a *bundle* — four changes
measured together, so it names no single culprit — read at n=20, so "≈ +220" is
"large and real", not a precise figure. And `UCI_Elo` is Stockfish's own soft
ruler, not a portable Lichess rating. What is solid: the endgame work was worth
far more than the tune, and the classical evaluation is now genuinely ~2300+ on
a foreign opponent that our own evaluation cannot flatter.

### King safety, and the score-neutral speedups that paid for it (2026-07-23)

The plan's next candidate was king safety, and for once it was pre-justified by
data: the post-Phase-1 blunder hotspot had moved onto the **middlegame (moves
16-32, 41.5% of blunders)**, and it was not a clock problem — that phase gets
the most time per move and still blundered most, which points at an evaluation
blind spot rather than shallow search. Before building, the cheap de-risk:
reconstruct the seven worst middlegame blunders from the game record and read
Stockfish's refutations. **Six of seven were our own king** — four clean attacks
on a castled king (Rxg7+, Qg4+ hunt, Bh6+Ng5, Qh6), two an uncastled king caught
in the centre. The engine kept walking its queen off to grab a pawn while an
enemy queen+minor+rook massed on the king's ring, and `evaluate()` had a pawn
*shelter* term but nothing for enemy *attackers*. So the term to build was not
shelter — it was king danger by attacker count.

**The term:** count the squares ringing each king that the enemy attacks,
penalise that count *squared* (a mating attack is a threshold, not a sum of
independent threats), gate it on the enemy still having a queen. The first cut
tested each of the eight ring squares with `is_square_attacked`, which re-walks
eight ray directions per square — a profile put it at ~26% of the whole search,
~34% NPS. Rewriting it as a single pass over the *attacker* list (each piece
marks the ring squares it hits, with an alignment pre-filter that rejects any
slider not sharing a rank/file/diagonal with the 3x3 king box) held it to ~17%
NPS, verified byte-identical to the naive version on 240 random positions. A
cheaper *approximate* metric — attackers on the king's own rays — was tried and
measured **0 on every real blunder position**; the attacks come from
perpendicular lines the king's own rays miss, so the exact ring scan is
required. The weight was Texel-fit in isolation (a new `tune.py --only` flag,
so the already-validated constants stay fixed): **3 → 7**, and held-out error
*fell*, so the term carries real signal even on quiet positions.

**Paying the NPS bill first.** A 17% eval tax wants a faster search to spend it
against, so a whole-repo performance audit ran before the SPRT. Its top find was
that `board` and `movegen` — the two modules the search touches at every node —
never got the precomputed-ray treatment `eval` and `search` already had; every
call re-tested `0 <= r < 8` at each step of each ray. Moving that trick down into
`board` (`_ATTACK_RAYS`/`_SLIDE_RAYS`/`_KNIGHT_ATTACKS`, built once at import)
plus three micro-opts (skip the castle-rights repack when rights cannot have
changed, `abs(x) < T` → range comparisons, `defaultdict` for the get-or-zero
counters) measured **~16% faster** — and, being provably score-neutral, was
verified by **identical bench node counts**, no SPRT spent. That is the
node-count check earning its keep again: a 30-second proof standing in for an
overnight match.

**Result:** king term vs the sped-up master, 60+0: **+30.5 ± 31.5 Elo, LOS
97.2%** over 338 clean games. Accepted pragmatically at 97% rather than driven to
the formal +2.94 LLR (it reached 0.45) — coherent with every prior, and the +30
is *net* of the 17% NPS cost, so the king-safety knowledge clears the slowdown
and gains on top. Merged.

**The operational lesson, recorded because it cost the evening.** The SPRT died
and restarted three times before one survived, and each cause was different and
each masqueraded as another. Overruns of 100-160s looked like the documented
memory-vs-concurrency swap; they were actually **macOS throttling the engine
processes when the display slept** (`caffeinate` fixes it, an 856s freeze on a
two-engine game — impossible from memory — is what finally named it). A run that
died at game 338 after four clean hours looked like the engine; it was the
**harness reaping its own tracked background task**. The fix that ended the cycle
was launching the match **fully detached** (`nohup`, re-parented to launchd) so
no supervisor can reap it — and `setsid`, the obvious tool, silently does not
exist on macOS, which is why the first two detach attempts failed without a word.
The general shape: *when a long unattended job keeps dying, suspect the
environment running it — sleep, the supervisor, the OS — before the job.*

---

### An opening book of the engine's own (2026-07-24)

The engine had no opening theory: from the start position it just searched —
the slowest place to search (the tree is at its widest) and the least rewarding
(the lines are known theory every strong opponent has *memorised*). A book fixes
both at once.

`engine/tools/build_book.py` reads the Lichess Elite Database (2400+ rated
games), replays the first 16 plies of each, and tallies how often each move was
played *from each position*. Positions are keyed by the **Zobrist key the search
already maintains**, so the runtime lookup is one dict probe — no new position
representation, no parsing at play time. Two filters keep it small and sound: a
position is kept only if ≥ 8 games reached it (`MIN_POS`), and within a kept
position a move seen < 2 times is dropped as noise (`MIN_MOVE`). 80,000 games →
291k raw positions → **13,230 kept, 700 KB of JSON**, small enough to commit, so
the engine ships self-contained. The build runs in 26 s under PyPy.

At runtime (`engine/book.py`, probed by `handle_go` in `uci.py`) a booked
position returns a move **weighted at random** by how often the corpus played it
— favouring the mainline while varying our openings so a repeat opponent cannot
memorise our replies — and does so with **zero search**, banking that clock for
the middlegame where depth actually changes results. Off-book, `book_move`
returns `None` and the search runs exactly as before. The probe checks the
book move is legal in the exact position first, so a stale book can never make
us forfeit on an illegal `bestmove`.

**What it is not.** It does not make the search or evaluation any stronger — it
is a lookup table bolted on the front. Its value is clock economy and not
fumbling known theory (our naive opening eval is weakest exactly where the book
is strongest), plus unpredictability. And crucially it is **invisible to
`calibrate.py`**, which forces a random 8-ply opening on every game for variance
reduction — from those junk positions the elite book never fires. So the book's
payoff shows only in real start-position games (the bot); calibration measures
the engine *without* it. That is a property of the instrument, not a defect of
the book.

**Recalibration (2026-07-24), the reason the book work was paired with it.** A
fresh bracket confirms the engine sits at **~2300 Elo**, holding the post
king-safety gains with no regression from the new code path:

| Stockfish level | Score | Implied rating |
| --- | --- | --- |
| 2100 | 16.5/20 (82.5%) | ~2369 |
| 2300 | 10.0/20 (50.0%) | **~2300** (the clean anchor) |
| 2500 | 9.0/20 (45.0%) | ~2465 |

20 games/level is noisy (the three points span ~165 Elo), but the 2300 level
landing on *exactly* 50% is the tightest read and pins the estimate at ~2300 —
consistent with the ~2300+ measured on 2026-07-23. The book contributed nothing
to these numbers by construction (forced openings); this run's job was to prove
the engine is unregressed and refresh the stale figure, both of which it did.

---

## Performance Benchmarks

Measured with `engine.tools.bench` (4 positions: opening / middlegame / tactical /
endgame), seeded RNG, best-of-5 back-to-back runs.

| Date | Change | Metric | Before | After | Gain |
|---|---|---|---|---|---|
| 07-18 | Integer piece codes + search cuts | Depth-5 search | 1.35s | 0.28s | **~4.8x** |
| 07-18 | Zobrist eval cache (PyPy) | Depth-6 search | — | — | **35% faster** |
| 07-18 | Zobrist eval cache (CPython) | Depth-6 search | — | — | 8% faster |
| 07-19 | Precomputed ray tables | Bench total (best-of-5) | 3.471s | 3.111s | **10.4%** |
| 07-19 | Precomputed ray tables | `_mobility` isolated (56k calls) | 0.053s | 0.030s | **43%** |

**Safety proof for the ray-table change:** both versions visited **113,218 nodes
— exactly**. Identical node counts across all four positions mean every search
decision was unchanged, so the optimization provably cannot have altered play.
Sample ranges were disjoint (3.471–3.499 vs 3.111–3.210), so the timing result
is real and not the ~29% run-to-run noise this machine shows.

**Time allocation** (`tm_replay` over 16 real games):

| Metric | Before | After |
|---|---|---|
| Moves 21–40 budget, 5+0 | 3.7s | 5.4s (+46%) |
| Moves 21–40 budget, 10+2 | 9.3s | 12.9s (+39%) |
| Clock unspent after 45-move game | ~25% | 18% |
| Opening move 1 budget, 5+0 | 10.0s | 5.7s (damped) |

_Not yet measured: nodes/second, and depth-reached-in-fixed-time over the project's
history. Both would strengthen this table; neither was recorded early enough to
reconstruct honestly._

---

### Representation: mailbox vs bitboard (2026-07-19)

Perft from the start position, make/unmake at every ply:

| Engine | Representation | Host | Nodes/sec |
| --- | --- | --- | --- |
| python-chess | bitboard | CPython | 335,510 |
| PyCheckmate | mailbox + piece-sets | CPython | **392,994** |
| PyCheckmate | mailbox + piece-sets | PyPy | **958,410** |

### Where search time goes (`cProfile`, depth 6, middlegame)

| Component | Share |
| --- | --- |
| Move generation | 37% |
| Evaluation | 22% |
| Ordering, SEE, make/unmake, overhead | 41% |

### Clock utilisation (2026-07-20)

| Budget | Before | After |
| --- | --- | --- |
| 3.0s | 1.73s (58%) | 3.03s (101%) |
| 5.0s | 3.44s (69%) | 5.01s (100%) |

Overrun at a 0.1s budget: 141% → 111% (clock sampled every 512 nodes instead
of 2048; benchmark cost 0.6%, node count unchanged).

### Move quality by game phase (Stockfish depth 12, 43 games, our moves)

| Moves | ACPL | Blunders |
| --- | --- | --- |
| 1–15 | 13.3 | 1 |
| 16–30 | **30.2** | 5 |
| 31–45 | 28.1 | 3 |
| 46+ | 24.1 | 1 |

The opening is clean — the polyglot book is doing its job. Play degrades
sharply the moment it runs out while the position is still complex.

---

## Testing & Validation

**160 tests, plus strict mypy across 43 source files.** Both gate every change.

| Method | What it proves | Result |
|---|---|---|
| **Perft** (depths 1–4: 20 / 400 / 8,902 / 197,281, plus Kiwipete) | Move generation is exactly correct | Byte-exact. Caught the 2-node ray bug at depth 5 |
| **Random-walk make/unmake** | `white_pieces`/`black_pieces` sets stay exact through thousands of random moves | Passing — guards the subtlest class of bug in the codebase |
| **Node-count reproducibility** | The measurement method itself still works | Passing — protects the seeded-RNG invariant |
| **Self-play smoke test** | Whole games hold together over the real UCI round-trip; referee rejects illegal moves | Passing |
| **A/B self-play matches** (`abtest.py`, *retired 2026-07-20 for `sprt.py`*) | Strength changes, 400 games ≈ ±35 Elo | Used to reject LMP (−60/−24 Elo) |
| **Blunder replay** (`tm_replay.py`, *retired for `sf_watch.py`*) | Where the engine actually loses, from real games | 73% of errors in moves 21–40 |
| **Allocation probe** (`tm_allocate.py`, *retired; question closed 2026-07-25*) | Whether a time rule spends more where games were lost | Rejected the stability heuristic (1.11x vs 1.34x) |
| **Live Lichess play** | Everything, against real opponents | Deployed and playing |

**Measurement instruments** (the part that took longest to get right):

| Instrument | Question it answers |
| --- | --- |
| `engine/tools/bench.py` | Did a score-neutral change stay score-neutral? *Node counts must be identical* — a proof, not a p-value |
| `engine/tools/sprt.py` | Is version B stronger than version A? Sequential test over fastchess, stops when decisive, declines when neutral |
| `engine/tools/calibrate.py` | How strong are we in absolute terms? Stockfish pinned by `UCI_LimitStrength` |
| `engine/tools/sf_review.py` | Where did we go wrong in these games? Independent Stockfish grading |
| `engine/tools/sf_watch.py` | Same, automatically, in the bot's idle time, stamped with the engine build |
| perft suite | Is move generation still exactly correct? |

Two design rules were learned the hard way and now govern all of them: **one
change in flight at a time** (five features landing together with a net zero
teaches nothing about any of them), and **never average across engine
versions** (a mean over two engines describes neither).

**Known limitations.**
- No endgame tablebases.
- Single-threaded search — no SMP.
- The opening book covers only lines ≥ 8 elite games reached, ≤ 16 plies deep;
  off that path (fast, against unusual bot openings) it contributes nothing.
- 34 hand-picked search/evaluation constants, none ever fitted to data.
- Self-play at a scaled clock is no longer used as a verdict at all; see the
  clock-fidelity trap. The historical caveat below applies to the abandoned
  gate: it used self-play games averaging 72 moves per side, while real
  online games average 45 — so it exercises the time schedule's tail harder than
  deployment does.
- Zero flagged games observed so far in the gate, meaning the *overspend
  protection* half of time management remains untested by self-play.

---

## Results & Current Status

**Deployed on Lichess as `PyCheckmate`** (blitz 5+0 and rapid 10+2; bullet
disabled — move overhead is too tight to be safe there yet), playing **rated**
games against opponents bracketed to 1800–2500.

**Strength: ~2300+ Elo** on Stockfish's `UCI_LimitStrength` ruler (2026-07-23,
crossover bracketed at ~2400), up from ~2133 in July. The current bracket:

| Stockfish level | Score | Implied rating |
| --- | --- | --- |
| 2000 | 15.0/20 (75.0%) | — |
| 2200 | 15.0/20 (75.0%) | — |
| 2300 | 12.5/20 (62.5%) | — |
| 2400 | 10.5/20 (52.5%) | ~crossover |

The July ~2133 figure was not wrong — re-running that same v1 engine under
today's Stockfish still reads ~2180, so the ruler is stable. The gain is real
engine improvement: ≈ +200 Elo from the Phase 1 endgame bundle (50-move rule in
search, mop-up) plus +20 from the Texel fit. See the 2026-07-23 log entry above
for the full decomposition and its caveats — chiefly that `UCI_Elo` is a soft
internal ruler, not a portable Lichess rating.

**Quality, graded by Stockfish** over 43 games (depth 14): ACPL 19.5, blunder
rate 0.4% (5 in 1289 moves). For scale, the ~2930-rated opponents in that set
averaged 6.8 ACPL.

> **📌 Lichess rating — pending.** The first 47 games were casual, so no rated
> rating exists yet. The bot was redeployed rated on 2026-07-20; a provisional
> figure needs ~10 games and a stable one a few dozen. Fill in once available:
> - Blitz / Rapid rating: `________`
> - Rated games played / W-L-D: `________`
> - Profile: https://lichess.org/@/PyCheckmate

**What's left**
- ~~Texel tuning of the eval constants.~~ **Done (2026-07-23): +20 Elo, SPRT,
  merged.** 24 constants fitted on 725k public labeled positions.
- ~~King safety in the evaluation.~~ **Done (2026-07-23): +30 Elo self-play,
  LOS 97%, merged.** The de-risk confirmed the theme (6 of 7 worst middlegame
  blunders were our own king), so the term is attacker count on the king ring,
  not pawn shelter. Verified net of its ~17% NPS cost. See the 2026-07-23 log
  entry.
- **Endgame evaluation — passed-pawn races and when to trade into a pawn
  ending.** A live strength weakness, not a bug, surfaced by rated game
  `JvxRHGJa` (2026-07-24, lost to GNUPassant). From
  `5Q2/8/2p1q1k1/2P5/3P2pp/8/1r4PK/5R2 w` the engine played `Qd6`, trading
  queens into a rook-and-pawn ending; Stockfish@24 scores that **−2.52** against
  **−0.41** for keeping queens on with `Qf4` — a two-pawn swing that lost the
  game. The engine **still chooses `Qd6` at full depth**, so it is the static
  evaluation, not the horizon effect: it overvalues its own blockade-able c/d
  passers and undervalues Black's connected, far-advanced g+h passers sitting
  next to White's king. The later moves that looked like blunders (`59.Ra1`,
  `70.Ra1` hanging the rook) were already-lost positions and in-game time
  pressure — at a clean 3s search the engine finds Stockfish's top move there.
  Candidate fix: a passed-pawn term scaling with rank and king proximity, and a
  signal discouraging trades into a worse pawn structure — validated by SPRT the
  way king safety was, not merged on intuition.
- Incremental evaluation, updating material/PST deltas inside make/unmake
  instead of rescanning — removes the 22% evaluation slice at its root. (The
  2026-07-23 ray-table work took ~16% off the *rest* of the search first, which
  raises evaluation's share of what remains.)
- Collapsing the dual move pipeline (`for_ai` + `make_ai_move` alongside `Move`
  + `make_move`; 64 references, every invariant maintained twice).
- ~~Opening book owned by the engine rather than the bridge.~~ **Done
  (2026-07-24):** `books/book.json`, 13,230 positions from the Lichess Elite
  Database, Zobrist-keyed, weighted-random. See the 2026-07-24 log entry.
- **Let the engine's own book actually play — it has never been tested.**
  Found 2026-07-25 while capturing the bot's config into `deploy/`. The book
  was built, committed and shipped, and then measured *nothing*, because the
  bridge answers first: lichess-bot's `config.yml` sets `polyglot.enabled:
  true` with `engines/komodo.bin` and `max_depth: 20`, and
  `lib/engine_wrapper.py` calls `get_book_move` at the top of its search — if
  that returns a move, the engine is never asked. `max_depth: 20` is 39 plies,
  so for the entire opening of every rated game the *Komodo* book chose the
  move and `books/book.json` was never probed.

  This is the same class of error as the casual-games trap and the scaled test
  clock, and it is the third time it has appeared: **a measurement that
  silently never exercised the thing it was supposed to measure.** The
  2026-07-24 entry's closing line — "its payoff will show in real games, not
  the ruler" — was wrong in a way nothing in the game records could reveal,
  because a shadowed book and a useless book produce identical evidence. What
  would have caught it is one question asked before collecting anything: *by
  what path does this code get executed in the thing I am about to measure?*
  The book was verified end-to-end under `python -m engine.uci`, which is
  exactly the path lichess-bot bypasses.

  Fix is one line — `polyglot.enabled: false` in `deploy/config.yml` — but it
  changes what the bot plays, so it is a measurement decision and is left
  deliberately unflipped rather than quietly changed. Whoever picks this up:
  flip it, take a fresh version cut, and the book finally gets its own answer.
  Documented in `deploy/README.md`.

**What "done" looks like.** The engine plays rated blitz unattended without
crashing, flagging, or hanging pieces to the horizon effect, at a stable rating
I can actually quote. The engineering side of that is met, and the strength
number now exists (~2300+ on Stockfish's ruler, up from ~2133); what remains is
letting the rated deployment produce a public Lichess rating to match it.

---

## Key Takeaways

1. **The hardest problem was measurement, not chess.** Writing alpha-beta is a
   weekend. Knowing whether your change *helped* is the actual discipline. I
   burned a full night of self-play on search stages F–J for ~0 Elo of
   unresolvable noise, because I was asking a ±70-Elo instrument about a 20-Elo
   change.

2. **Deterministic checks beat statistical ones whenever you can get them.**
   Node count is exact: identical totals *prove* a change didn't alter play. That
   replaced an overnight match with a 30-second check for the ray-table
   optimization — and it's stronger evidence, since it's a proof rather than a
   p-value. The lesson generalizes past chess: prefer the check that can only
   have one answer.

3. **My intuitions about my own code were wrong more often than they were
   right.** I expected attack detection to be the hotspot; it was evaluation. I
   expected best-move stability to identify hard positions; at the time it
   identified quiet endgames flapping between equal moves (it does now identify
   hard positions — see takeaway 4). I hand-labelled two test positions and
   got both *backwards*. Every one of those was caught by measuring, and none of
   them would have been caught by reading the code.

4. **Negative results are worth committing — and they expire.** Three features
   were built, measured, and deleted — LMP (−60 Elo), countermove+IIR
   (unproven), best-move stability (1.11x vs the crude rule's 1.34x). Each left
   behind a comment explaining *why* it failed, and that "why" is the load-
   bearing part. In 2026-07 best-move stability was rebuilt and worked, because
   an unrelated change had removed the exact mechanism the old comment blamed —
   and the comment naming that mechanism is the only reason anyone noticed. A
   note saying "tried it, measured worse, don't rebuild" would have been
   obeyed, correctly on the evidence and wrongly in fact. **A negative result
   is a statement about code that existed at the time, not a law**, and a thing
   not built produces no symptom to alert you.

5. **Check that your data can answer your question before analysing it.** I
   built three increasingly sophisticated analysis tools on top of 43 games
   that were structurally incapable of measuring anything — every one played
   casual, so matchmaking paired a 2133 engine against 2928 opponents, where an
   1800 and a 2400 engine both score ~0%. No amount of downstream
   sophistication recovers a signal that was never sampled. The fix was one
   config line; finding it meant reading the raw API response instead of the
   scoreboard.

6. **"Rewrite it in the faster representation" is a hypothesis, not a plan.**
   The obvious fix for a slow Python engine is bitboards. Measured, our mailbox
   engine is *17% faster than python-chess's bitboards* on CPython — because
   the bitboard win is a C win, and in Python every bitwise op allocates.
   Profiling then capped the entire theoretical gain at 1.6× anyway. The
   instinct behind the request was right; the mechanism would have made things
   worse.

7. **You cannot debug what you cannot see.** The engine shipped without a
   single UCI `info` line. Adding them took an hour and immediately surfaced a
   bug that had been silently capping every movetime-based test at depth 5 —
   and then a second one, where the search was discarding a third of its clock.
   Both had been invisible for weeks while I ran ever-more-elaborate offline
   analysis against a black box.

8. **The bug that mattered was invisible to playing the game.** Two nodes wrong
   out of 4.8 million — undetectable by watching games, unhittable by
   hand-written tests, found instantly by one number that had a known correct
   value. Since then, every subsystem got an exact-value test if one existed.

9. **The ceiling is the language, and it shows up as a time-control gap.**
   113 rated games on `c2f0117` score 0.513 overall, but Lichess rates blitz and
   rapid in separate pools and the two describe different engines: rapid
   performs **2214-2235**, blitz **2027-2084**. That is a **~160 Elo gap between
   10+x and 5+x**, roughly double the normal cost of halving a time control, and
   it is concentrated in the middlegame (blitz ACPL 28.3 against 22.3, blunder
   rate 1.4% against 0.6%) — the phase where the branching factor is widest and
   depth is worth the most.

   The tempting read is a time-management bug, and it is wrong. Four checks
   across 7,163 graded moves all came back negative: the clock is never in
   trouble (minimum remaining is a median 72s of a 300s game, one time forfeit
   in 113); the blunder rate is *flat* against fraction of budget spent
   (1.3/1.0/0.5/1.2/1.1% across quintiles); the 52 critical blunders used **85%**
   of their budget against 68% on clean moves, so they were the opposite of
   rushed; and games containing one score 0.486 against 0.474 for games without
   — no predictive power at all. The late-game moves that look instant are
   mate-score breaks in already-decided positions: in *contested* late positions
   the sub-second moves blunder at 0.6%.

   So the engine is not misplaying its clock. It is depth-starved. Measured
   2026-07-25 on this machine, the search sustains 33,777 nodes/s under CPython
   and 42,917 under PyPy, which is the interpreter that actually hosts it in
   deployment; a C engine does millions. PyPy earns its place (raw move
   generation goes 467k -> 1.07M nodes/s on perft) but it narrows the gap
   rather than closing it, because the search is dominated by evaluation
   rather than by move generation. Every Elo the search wins has to be
   bought back out of nodes — this is the same wall takeaway 6 hit from the
   other side, where the "obvious" bitboard rewrite turned out to be a C win
   that Python cannot collect. **For the README: the honest framing of this
   project's strength is a rapid-time-control number, and the language is the
   binding constraint on the rest.**

---

_Last updated: 2026-07-24 — the engine gained an opening book of its own
(`books/book.json`, 13,230 Zobrist-keyed positions from the Lichess Elite
Database, weighted-random, zero search in known theory). A fresh calibration
holds the engine at ~2300 Elo (anchor: exactly 50% vs Stockfish@2300); the book
is invisible to that instrument by construction — its forced openings never let
the book fire — so its payoff will show in real games, not the ruler._
