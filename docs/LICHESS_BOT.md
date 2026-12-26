# PyCheckmate as a Lichess bot

How the deployed bot works, how to run it, and the traps that have already
caught it once. It plays as [@PyCheckmate](https://lichess.org/@/PyCheckmate).
To install it or bring it back after a long gap, start with
[`deploy/README.md`](../deploy/README.md).

1. [Running it](#running-it)
2. [How it fits together](#how-it-fits-together)
3. [The rate-limit trap](#the-rate-limit-trap)
4. [Game records and version labels](#game-records-and-version-labels)
5. [Bridge configuration](#bridge-configuration)
6. [Hosting on a laptop](#hosting-on-a-laptop)
7. [Testing before going online](#testing-before-going-online)

---

## Running it

```bash
bot up         # start the bot and the Stockfish watcher
bot down       # wait for the game and its analysis, then stop everything
bot down now   # stop without waiting; forfeits a game in progress
bot status     # running or stopped, process count, rate-limit lines, log tail
bot log        # tail -f bot.log
```

- **Restart once, never in a burst.** Batch config changes into a single
  `bot down` / `bot up`. Every restart counts against Lichess's rate limit.
- **Never commit engine changes while it runs.** Each game starts the engine from
  the working tree, but records carry the revision read at startup.
- **Only one bot at a time.** `bot up` refuses to start if another
  `~/Projects/lichess-bot*` clone is running, because two engines distort each
  other's clocks.
- **A crashed bot stays down.** Nothing restarts it automatically, on purpose.

`bot` finds the clone through `LICHESS_BOT_DIR` (default
`~/Projects/lichess-bot`) and keeps its pidfile and `bot.log` there. `bot down`
waits only on the bot's own engine, which runs as `engine.uci lichess-bot`; the
GUI's `engine.uci` does not hold it up.

## How it fits together

Lichess has a **Bot API**: a program logs in with a token, listens to an event
stream over HTTPS, accepts challenges and posts moves in UCI notation (`e2e4`,
`e7e8q`). The [lichess-bot](https://github.com/lichess-bot-devs/lichess-bot)
bridge does all of that and talks to the engine over stdin/stdout.

```
Lichess  <-- HTTPS/JSON -->  lichess-bot  <-- UCI text -->  engine/uci.py  -->  search
```

`engine/uci.py` implements the commands the bridge needs: `uci`, `isready`,
`ucinewgame`, `position startpos|fen … moves …`, `go depth/movetime/wtime…` and
`quit`. Try it by hand:

```
$ uv run --no-project python -m engine.uci
position startpos moves e2e4 e7e5
go depth 4
quit
```

Parts of the engine that exist for the bot:

| Part | What it does |
| --- | --- |
| Clock budget | `clock_move_budget()` turns `wtime`/`btime`/`winc`/`binc` into time for this move, so the clock ends the search, not a depth cap. `go depth N` and `go movetime MS` still win. |
| Persistent transposition table | One table for the whole game, cleared on `ucinewgame` and capped at `TT_MAX_ENTRIES`. |
| Opening book | `handle_go` plays from `books/book.json` without searching, after checking the move is legal. |
| Dead-draw detection | `_insufficient_material` scores K vs K, a lone minor and KNN vs K as exact draws. |
| Repetition tracking | Zobrist keys, so the bot sees threefold draws coming. |
| PyPy | ~1.3x faster search and ~2.3x faster move generation than CPython, and the JIT stays warm across a game. |

## The rate-limit trap

**Symptom.** The bot shows online and accepts challenges but never plays. The log
fills with `RateLimitedError: /api/stream/event is rate-limited`.

**Cause.** Lichess limits how often a client may open the event stream, and
answers with HTTP 429 when it happens too often. The only cure is
[a full minute of silence](https://lichess.org/page/api-tips). Restart bursts
trip it, but the bad case was **orphaned child processes**: lichess-bot watches
the stream from a `multiprocessing.Process`, and if the main process is killed
uncleanly that child survives and reconnects forever. Six orphans once kept the
penalty alive for 16 hours while every fresh start got a 429 within seconds.

**What protects against it now**

- `bot down` kills every process running the clone's `.venv`, not only the main
  pid.
- `bot up` runs the same sweep if it finds strays, then waits 60 seconds.
- `deploy/rate-limit.patch` makes the bridge sleep out the whole cooldown and
  reconnect once.

**If `bot status` still shows rate-limit lines two minutes after a start**

1. Run `bot down`.
2. Check that `ps aux | grep "lichess-bot/.venv"` shows no leftover process.
3. Wait a couple of minutes, then run `bot up` once.

## Game records and version labels

All bot data lives in `~/.local/share/pycheckmate/`, outside both repositories.

| File | Written by |
| --- | --- |
| `game_records/*.pgn` | lichess-bot, one per game, through a symlink in the clone |
| `game_analysis.jsonl` | `engine/tools/sf_watch.py`, which grades each finished game with Stockfish before the next one starts |
| `version_cuts.json` | `sf_watch`, when each engine version was first deployed |

`sf_watch` labels every record with the git revision read at startup. **Never
average results across two labels.** The label ends in `-dirty` when tracked
files under `engine/` or `books/` have uncommitted edits; untracked files and
docs do not count.

**Pinning a label.** A commit that touches only docs or `engine/tools/` moves
HEAD without changing the engine, and would split one run into two labels. Pin
the old one:

```bash
BOT_ENGINE_VERSION=fd9ebc0 bot up
```

Do this only when `git diff <pinned-rev> HEAD -- engine/` shows nothing outside
`engine/tools/`. Otherwise new games get filed under the old engine. `bot up`
remembers the pin for `bot down`, and starting without it goes back to HEAD.

To learn from the games, skim the losses and turn blunders into regression tests
with `GameState.from_fen`.

## Bridge configuration

The source of truth is [`deploy/config.yml`](../deploy/config.yml). Edit it there
and run `./deploy/setup.sh` to copy it into the clone. The API token is never in
the config: the clone's `run.sh` reads it from `.token`.

| Setting | Value | Why |
| --- | --- | --- |
| Incoming challenges | Casual only; standard; blitz, rapid, classical | Only the bot's own challenges count toward its rating |
| Outgoing challenges | `challenge_mode: rated`, opponents 1800–2500 | Casual games never move the rating, which once led to [42 losses in 43 games](BUILD_LOG.md#losing-42-of-43-games-was-a-config-line) |
| Time controls sent | 5 or 10 minutes, with a 0 or 2 second increment | Matches the accepted ones |
| Bullet | Off | 1 s of `move_overhead` plus Python and network delay risks losing on time |
| `accept_bot` | `true` | Other bots can challenge back |
| `polyglot.enabled` | `false` | The bridge's book would [hide the engine's own](BUILD_LOG.md#the-book-that-never-played) |
| `ponder` | `false` | The adapter does not support it |
| `challenge_timeout` | 2 minutes | See below |

**Why `challenge_timeout` is 2.** At 5, the bot sat idle for 45% of a 101-game
run. The limit is `sf_watch`: it needs 0.42 to 1.42 minutes to grade a game and
does not stop once started. At 1, Stockfish would still be using the CPU when 2%
of the games began. At 2, none overlap.

## Hosting on a laptop

The bot needs only outbound HTTPS. This one runs on a MacBook Air (M2) that
travels, and that shaped three choices:

- **Sleep.** The bridge survives network drops, but full system sleep suspends it
  and loses the game. `bot up` wraps it in `caffeinate -s`, which blocks system
  sleep only while the bot runs and only **on AC power**. Keep the Mac plugged
  in. Display sleep and screen lock are harmless.
- **No launchd.** An earlier LaunchAgent started the bot on whatever Wi-Fi the
  laptop had joined and relaunched it in a tight loop when it crashed, which
  tripped the rate limit. The `bot` script replaced it.
- **Log rotation.** `run.sh` logs at debug level, including every UCI `info` line,
  because [two bugs stayed invisible without them](BUILD_LOG.md#an-engine-nobody-could-see).
  That once reached 129 MB, so `bot up` moves a `bot.log` over 50 MB to
  `bot.log.1` and keeps one old copy.

## Testing before going online

1. `uv run pytest tests/ -q`: rules, hashing and search sanity.
2. `uv run --no-project python -m engine.tools.selfplay`: 20 full games between
   two engine processes. It exits non-zero on any illegal move or crash, and
   covers the UCI round trip that perft cannot.
3. Casual games against your own Lichess account.
4. Rated games.
