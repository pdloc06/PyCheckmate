# PyCheckmate build log

How the engine was built, what broke, what was measured, and what got thrown
away. July to August 2026, plus a code audit in December. The
[README](../README.md) is the tour; this file is the story behind it.

**Where it ended:** about **2300** on Stockfish's `UCI_Elo` ruler and **2187**
in Lichess rapid (130 rated games). Blitz sits at 2050. Development of
v1.0.0 stopped on 2026-08-05; what is left is in [FUTURE_PLAN.md](FUTURE_PLAN.md).

> [!NOTE]
> Most of the time lost in this project went to **measurement mistakes, not
> engine bugs**. If you read one section, read [Measurement](#3-measurement).

---

## Contents

1. [Timeline](#1-timeline)
2. [Correctness](#2-correctness)
3. [Measurement](#3-measurement)
4. [Time management](#4-time-management)
5. [Speed: what worked and what did not](#5-speed-what-worked-and-what-did-not)
6. [Strength](#6-strength)
7. [The ceiling](#7-the-ceiling)
8. [Operations](#8-operations)
9. [Lessons](#9-lessons)
10. [v2 measurements](#10-v2-measurements)

`search.py` and `board.py` were called `move_finder.py` and `chess_engine.py`
until 2026-07-20.

---

## 1. Timeline

| Dates (2026) | Phase | Main result |
| --- | --- | --- |
| 07-01 to 07-10 | Rules engine | Legal moves incl. en-passant pins, castling, 50-move rule, threefold |
| 07-16 to 07-17 | Search | Zobrist, alpha-beta, iterative deepening, UCI adapter, PyPy subprocess, review screen |
| 07-18 | Strength stages A–J | Quiescence, TT, PVS, LMR, tapered eval, integer pieces (depth 5: 1.35 s → 0.28 s). Deployed to Lichess. |
| 07-19 | Time management | Node-count method, ray tables (+10.4%), moves-to-go budget |
| 07-19 to 07-20 | Measurement rebuilt | Casual-games trap found, first calibration (~2133), SPRT harness, auto Stockfish grading, rated play |
| 07-21 to 07-23 | Phase 1 + tuning | Endgame bundle, Texel fit (+20), king safety (+30), calibration ~2300 |
| 07-24 to 08-05 | Book and close-out | Own opening book, final ratings, project stopped |
| December | Audit and polish | Pinned en-passant bug fixed, game records moved, GUI polish, v1.0.0 tagged |
| 12-26 | v2 decided | Numba prototype beat v1.0.0 40–0, so the engine core gets [rebuilt](FUTURE_PLAN.md#the-rewrite-declined-in-august-started-in-december) |

---

## 2. Correctness

### Two nodes wrong out of 4.8 million

| | |
| --- | --- |
| **Symptom** | None. Every hand-written test passed. |
| **Found by** | Perft (count leaf nodes, compare to published values): depth 5 gave 4,865,607, the answer is 4,865,609. |
| **Cause** | `_is_square_attacked` let a sliding ray pass through an adjacent enemy pawn that did not itself attack the square. A queen "attacked" through her own blocker, wrongly limiting the enemy king. |
| **Fix** | One blocking condition, plus perft 1–4, Kiwipete and a regression test. |

**Lesson:** a test with one exact answer beats any number of "looks right" tests.

### A legal move perft never reached (December audit)

| | |
| --- | --- |
| **Symptom** | None. Every test, perft included, passed. |
| **Found by** | Reading the pin code during an audit. |
| **Cause** | A pinned pawn could capture only *away* from its king along the pin ray. In `8/2K5/8/3pP3/5b2/8/8/k7 w - d6`, `exd6` e.p. moves toward the king but stays on the c7–f4 diagonal, so it is legal and was missing. Had an opponent played it, the bot would have rejected the move and lost the game. |
| **Fix** | Accept both directions along the ray, plus a FEN test. Bench nodes unchanged (110,203). |

**Lesson:** perft only proves the positions it visits.

### The 50-move rule the search could not see

The AI path (`make_ai_move`) did not maintain `halfmove_clock`. In a won
position with no progress move the search scored +300 forever while the game
drifted to a draw, and because equal root moves get shuffled, it played what
looked like random moves. Fixed as part of the Phase 1 endgame bundle, which
also added the mop-up term for pawnless wins. Together they were worth about
**+200 Elo** (see [Strength](#6-strength)).

---

## 3. Measurement

In every entry here, **the instrument measured something other than the
question.**

```mermaid
flowchart TD
    A["Surprising result"] --> B{"Did the test run<br/>the real code path?"}
    B -->|no| F["Fix the harness first"]
    B -->|yes| C{"Did the machine have<br/>the resources?"}
    C -->|no| F
    C -->|yes| D{"Is the sample big enough<br/>for the effect size?"}
    D -->|no| E["SPRT, or more data"]
    D -->|yes| G["Now suspect the code"]
```

### A night of matches that bought nothing (stages F–J)

Overnight self-play returned roughly 0 Elo of noise. A 100-game match resolves
±70 Elo and 400 games ±35, while a real search improvement is worth 10–30.

**Fix: match the instrument to the change.**

| Change | Instrument | Why it works |
| --- | --- | --- |
| Score-neutral (faster code) | `bench` node count | Exact. Identical totals prove every search decision was the same. 30 s instead of a night. |
| Changes play | SPRT (`sprt.py`) | Stops as soon as the evidence is decisive, declines when neutral |
| Absolute strength | `calibrate.py` vs limited Stockfish | A foreign opponent our eval cannot flatter |

Node counts only reproduce because the bench seeds the root shuffle.
`test_node_count_is_reproducible_for_a_seeded_search` guards that.

### A depth cap that hid every speedup

Self-play capped depth at 6 as a safety net. At its 0.2 s budget, depth 6
finished on its own in 4 of 7 positions, so a faster engine had nowhere to
spend the speed and every optimization measured 0 Elo. Raised to 12.

### Losing 42 of 43 games was a config line

The bot went 1/43 against opponents averaging 2928, which triggered a "rebuild
everything" review. The raw API response said `"rated": 0`.

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/measurement-trap-dark.png">
  <img src="images/measurement-trap.png" alt="Lichess assumed 3000, opponents averaged 2928, the engine was about 2133" width="700">
</picture>
</p>

- Casual games never move the rating, so it stayed at the provisional 3000.
- Matchmaking used that 3000, so the bot met ~2930 bots, so it lost, so nothing changed.
- Stockfish grading of the same 43 games: 0.4% blunder rate (5 in 1,289 moves).
- Calibration against Stockfish: ~2133, three levels agreeing within 47 Elo.

At a 795-point gap Elo predicts 0.44 points from 43 games. It scored 1.0. The
time-management work tuned on those games had no usable evidence under it.
**Fix:** `challenge_mode: rated`, with opponent bounds 1800–2500.

### The clock-fidelity trap

The low-clock "hoarding" tiers were absolute seconds (25 s, 10 s). On a 5+0
clock they engage around move 60; on a 90-second test clock, around move 39,
inside the band being tested. A scaled test match therefore ran different code
from the bot and read −45 Elo for that reason alone. Two overnight gates were
voided. **Fix:** tiers are fractions of the starting clock, and SPRT runs at 60+0
or longer, because fixed overheads (1.15 s per game) distort anything shorter.

### The SPRT harness starved itself

Both engines overran a 60 s clock by 130–210 s and forfeited, worse as games got
longer. That looks like a search bug. It was memory: each engine holds a 2M-entry
TT plus a 1M-entry eval cache, 460–625 MB partway through a game. Concurrency 4
put eight engines on 8 GB and the machine swapped. `sprt.py` now defaults to 2.

Two later runs died the same way for different reasons:

| Symptom | Real cause | Fix |
| --- | --- | --- |
| 22 forfeits in one SPRT | I ran bench and probes alongside the live match | Nothing else runs during a match |
| 100–160 s overruns, one 856 s freeze | macOS throttled the processes when the display slept | `caffeinate` |
| Run died at game 338 after 4 clean hours | The harness reaped its own background task | `nohup`, re-parented to launchd (`setsid` does not exist on macOS) |

**Lesson:** when a long unattended job keeps dying, check the environment (memory,
sleep, the supervisor) before the job.

### The book that never played

`books/book.json` shipped on 07-24 and was never consulted in a rated game.
lichess-bot asks its own polyglot book first, and with `max_depth: 20` that book
covered the whole opening. A shadowed book and a useless book produce identical
evidence. **Fix:** `polyglot.enabled: false` (08-05). The first game after it,
`uwuPNwac`, opened from our book (`e2e4`, `g1f3`, `f3e5`, a real Petrov line)
and won.

**Lesson:** before measuring a feature, ask "by what path does this code run in
the system I am measuring?"

---

## 4. Time management

### Dividing by 30 never spends the clock

| | |
| --- | --- |
| **Symptom** | Blunders with time to spare. Sixty-move games ended with 28–48% of the clock unused. |
| **Cause** | `budget = remaining / 30`. A constant fraction shrinks geometrically and never reaches zero. |
| **Fix** | Divide by an estimate of moves still to play, with an overhead reserve. |

| Moves 21–40 budget | Before | After |
| --- | --- | --- |
| 5+0 | 3.7 s | 5.4 s (+46%) |
| 10+2 | 9.3 s | 12.9 s (+39%) |

A first draft hoarded below 60 s, which in 5+0 starts at move 35, right where
the errors were. A simulation caught it flagging at move 77.

### "Think longer when the best move keeps changing" failed, then came back

| Attempt | Result | Why |
| --- | --- | --- |
| 1 | 1.01x | Never fired: depths 1–3 always flip and drowned the signal |
| 2 | 0.64x | Fired backwards. My hand labels were inverted: Kiwipete is calm, the rook ending flaps. |
| 3, on real blunders | 1.11x vs 1.34x for the crude panic rule | Worse. In quiet endgames the best move flapped between equal-scored moves. Reverted. |

The revert left a comment naming the **mechanism** (equal scores flapping), not
just the verdict. Weeks later an unrelated change (root moves ordered best-first,
strict `>` comparison) made equal-score changes literally zero. Rebuilt, the gate
now slides from 90% to 50% of the budget with each stable depth:

| Share of a 3 s budget spent | Off | On |
| --- | --- | --- |
| Quiet positions | 100.3% | **71.9%** |
| Sharp positions | 100.4% | 95.5% |

**Lesson:** a negative result is only valid while the code it measured exists.
Record why it failed, so someone can tell when that stops being true.

### An engine nobody could see

The UCI adapter printed no `info` lines. Adding them took an hour and exposed
two bugs at once:

1. `go movetime` fell through to `DEFAULT_DEPTH = 5`, so every movetime test had
   measured a depth-capped engine.
2. A timed-out iteration was thrown away, so the gate refused to start one past
   45% of the budget. The engine used 58% of a 3 s budget.

Root moves are searched best-first, so a partial iteration is still better
information. Keeping it moved the gate to 90%:

| Budget | Before | After |
| --- | --- | --- |
| 3.0 s | 1.73 s (58%) | 3.03 s (101%) |
| 5.0 s | 3.44 s (69%) | 5.01 s (100%) |

Checking the clock every 512 nodes instead of 2,048 cut the overrun on a 0.1 s
budget from 41% to 11%, with the node count unchanged.

### Settling a clock constant offline

`MIN_MOVES_TO_GO` went from 18 to 28 to move time into the endgame, where 47% of
blunders happened on 8–12% of the clock. Instead of ~600 games, `clock_replay`
recomputed the allocation over the 41 games already played, in a second: moves
46+ gained 1.4 points of clock share. The tool's first version held the clock
trajectory fixed, the one thing the change alters, and reported the opposite.
It was caught because it contradicted a prediction with a mechanism behind it.

---

## 5. Speed: what worked and what did not

Profile at depth 6: move generation 37%, evaluation 22%, the rest 41%.
`cProfile` pointed at `evaluate()` and `_mobility`, not attack detection.

| Idea | Result | Kept? |
| --- | --- | --- |
| Integer piece codes | Depth 5: 1.35 s → 0.28 s | Yes |
| Zobrist eval cache | 35% faster on PyPy, 8% on CPython | Yes |
| Precomputed rays in eval | +10.4% overall, `_mobility` 43% faster, nodes identical | Yes |
| Precomputed rays in board and movegen | ~16% faster, nodes identical | Yes |
| Bitboards | python-chess bitboards: 335k perft NPS; our mailbox: 393k (CPython), 958k (PyPy) | No |
| Incremental eval accumulator | Reaches 5.8% of `evaluate()`, ~1.3% of search. Claimed 22%. | Not built |
| Pawn hash | 92% hit rate, but the pawn terms share one loop with mobility. Ceiling ~3%. | Not built |
| Staged move ordering | Neutral (overlapping time ranges on both interpreters) | Reverted |
| History malus + gravity | +4.2% nodes, +31% in the middlegame; first-move cutoff rate 88.4% → 88.6% | Reverted |

<details>
<summary><b>Why bitboards lose in Python</b></summary>

- `attacks & ~own` is one instruction in C. In Python every `&` allocates a heap
  integer, and there is no `uint64`, so bit 63 spills into big-int arithmetic.
- The mailbox board with piece sets only visits the ~16 pieces that exist.
- Amdahl's law: move generation is 37% of search time, so even an infinitely
  fast generator caps the gain at 1.6x, about half a ply.

</details>

<details>
<summary><b>Where move ordering stood</b></summary>

88.4% of beta cutoffs come on the first move (22,681 cutoffs). Captures: 97.2%.
Quiet moves: 68.4%, and they make up 83% of the late cutoffs. So capture history
would buy nothing; quiet ordering is where the headroom is. The malus attempt
punished moves for being ordered early (killers sit there) rather than for being
bad.

</details>

**Lesson:** estimate an optimization's ceiling before building it. The
accumulator's ceiling took 30 lines to measure and retired days of delicate
make/unmake work.

---

## 6. Strength

| Change | Measured by | Gain |
| --- | --- | --- |
| Phase 1 endgame bundle (50-move rule in search, mop-up, two smaller fixes) | Calibration, before vs after on the same Stockfish | ~+200 |
| Texel-fitted eval (24 constants) | 1,300-game match, 60+0 | +20 |
| King safety (attackers on the king ring) | SPRT, 338 clean games | +30 |
| Opening book | One rated game; strength effect unmeasured | ? |

The endgame fixes shipped as one bundle on purpose, to save four 3.5-hour
SPRTs. The known cost: a bad result could not be traced to one change.

### Texel tuning: the data, not the method

| Attempt | Data | Answer across splits | Verdict |
| --- | --- | --- | --- |
| 1 | 3,231 positions from the bot's own games | −0% to −18% | Noise. Converged weights were nonsense (bishop < knight). |
| 2 | 725k public positions (`quiet-labeled.epd`) | −2.5% to −3.2% | Stable. Piece values unchanged; passed pawns matter in endgames, much less with heavy pieces on. |
| 3 | Same, sampler bug fixed (last 17.6% was unreachable) | −2.6% to −3.0% | Same answer. Merged after the match. |

The tool had read only the bot's games, which turned "need more data"
into "play more games", and the plan scheduled 8 days for it. A public dataset
had existed for years. **Lesson:** when a tool seems to need data you lack,
check what its loader can already read.

Lower prediction error is not Elo: −2.7% error came out as +20 Elo, a tenth of
what the endgame fixes were worth.

### King safety

Six of the seven worst middlegame blunders were attacks on our own king. The term
counts enemy-attacked squares around each king, penalizes that count squared
(an attack is a threshold, not a sum), and only applies while the enemy has a
queen.

- A cheaper proxy (attackers on the king's own rays) read 0 on all six blunders.
  The attacks came from the side.
- The naive version cost 26% of search time; one pass over the attacker list got
  it to ~17%. Precomputed rays in `board` and `movegen` then won back ~16%, with
  identical node counts.
- Net of its speed cost: +30 Elo, LOS 97%.

### Calibration

| Date | Engine | Stockfish 50% point |
| --- | --- | --- |
| 07-19 | v1 | ~2133 |
| 07-23 | v1 again, today's Stockfish | ~2180 (ruler is stable) |
| 07-23 | after Phase 1 + Texel | ~2300–2400 |
| 07-24 | after king safety + book | ~2300 (50.0% at 2300) |

20 games per level, so each point is ±150. Re-running the old engine on the same
day is what ruled out a drifting ruler.

---

## 7. The ceiling

113 rated games on one build, every move graded by Stockfish:

| Time control | Performance |
| --- | --- |
| 5+0 blitz | 2027 |
| 5+2 blitz | 2084 |
| 10+0 rapid | 2214 |
| 10+2 rapid | 2235 |

Halving the clock cost ~160 Elo, about double the usual. Four checks ruled out a
clock bug:

- The clock was never in trouble: median lowest clock 72 s of 300, one forfeit in 113.
- The blunder rate was flat however much of the budget a move used.
- Critical blunders used 85% of their budget vs 68% for clean moves: slow, not rushed.
- Games with a critical blunder scored the same as games without (0.486 vs 0.474).

**Verdict: depth-starved.** The search runs ~43k nodes/s on PyPy (34k on
CPython) where a C engine does millions. Every remaining cheap lever was measured
empty (section 5). That is why the successor, CPyCheckmate, is in C++.

---

## 8. Operations

**HTTP 429 lockout.** The bot accepted challenges and never played. Lichess
rate-limits the event stream; repeated restarts tripped it, and orphaned
`multiprocessing` children from old runs kept reconnecting for hours. `bot down`
now sweeps every process, and config edits are batched into one restart.

**Engine commits while the bot runs lie.** `sf_watch` stamps records with the
revision read at startup, but each game starts the engine from the working tree.
So: `bot down`, commit, `bot up`.

**The GUI could block `bot down` (December audit).** `bot down` and `sf_watch`
waited while any `engine.uci` process ran, and the GUI keeps its own for the
whole session. With the GUI open, both would have waited forever. The bot's
engine now runs as `engine.uci lichess-bot`, and only that counts. The same
audit stopped untracked files from marking records `-dirty`.

**Game records moved out of the clone.** The 313 PGNs sat in lichess-bot's
`game_records/`, where a re-clone or `git clean` would delete them.
`deploy/setup.sh` now moves them to `~/.local/share/pycheckmate/game_records/`
(modification times kept, since version cuts read them) and leaves a symlink.

---

## 9. Lessons

| # | Rule | Evidence |
| --- | --- | --- |
| 1 | Match the instrument to the change | Stages F–J: a ±70 instrument on 20-Elo changes |
| 2 | Prefer a check with one possible answer | Perft found 2 nodes in 4.8M; node counts replace overnight matches |
| 3 | Ask whether the measurement runs the real thing | Casual games, the scaled clock, the shadowed book |
| 4 | Check the machine before the code | Swapping, display sleep and a supervisor all posed as engine bugs |
| 5 | Record why a negative result failed | Best-move stability came back once its cause was gone |
| 6 | Measure the ceiling before building | Bitboards, accumulator, pawn hash: all retired by one measurement |
| 7 | You cannot debug what you cannot see | Two bugs surfaced within an hour of adding `info` lines |
| 8 | A technique's value depends on its environment | Bitboards are a C win; Python cannot collect it |

---

## 10. v2 measurements

### Move generator on the Mac, 2026-12-26

`core/` at `7d35661`, on a MacBook Air (M2) on AC power. Three runs of
`python -m core.perft`, every count exact:

| Position | Depth | Million positions per second |
| --- | --- | --- |
| Start | 5 | 9.4 to 10.0 |
| Kiwipete | 4 | 9.3 to 10.0 |
| Endgame | 6 | 7.3 to 8.7 |
| Promotions | 5 | 9.1 to 9.6 |
| Middlegame | 5 | 8.8 to 9.6 |

- The stage 1 target was 5 million. The 3.2 to 3.7 million measured earlier came
  from a slower cloud machine.
- On the same Mac, v1.0.0 runs the start position at 1.03 million on PyPy and
  0.67 million on CPython, so `core/` is about 9 times faster than its best.
- On 28,370 positions from 150 random games, legal moves matched v1.0.0 with no
  difference.

### Stage 2 engine against v1.0.0, 2026-12-26

100 games at 60+0, two at a time, 50 openings played from both sides, on the
same MacBook Air. v2 has material and piece-square tables only, and none of the
stage 3 pruning.

| | v2 as White | v2 as Black | Total |
| --- | --- | --- | --- |
| Wins | 20 | 23 | 43 |
| Draws | 9 | 9 | 18 |
| Losses | 21 | 18 | 39 |

- **52%, +14 ±68 Elo: about equal.** The sample cannot separate the two.
- No crash, illegal move or time loss. All 13,372 moves replay under v1.0.0's
  rules. The least time v2 had left was 1.6 s.
- v2 searches about 1.9 million positions per second, yet its median depth was 8
  against v1.0.0's 9: v1.0.0 has null move and late move reductions.
- `stop` during `go infinite` was answered in 0.1 ms at worst over 21 tries.
- Bench fingerprint: 5,950,313 positions.

**A first match was stopped after about 13 games.** v2 lost game 11 on time by
6 ms, at move 171. The clock rules came from v1.0.0, whose 0.05 s minimum per
move uses up the last second of a long game without increment. In that last
second a v2 move now takes 1% of what is left. v1.0.0 still has the old rule.

**Cached code crashed where fresh code worked.** `search_root` passed a literal
`1` to the recursive `negamax`. Compiled in the same process it ran; loaded from
Numba's cache it crashed. `test_compile_modes.py` now runs the search twice.
