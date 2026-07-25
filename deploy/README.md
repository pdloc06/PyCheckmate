# deploy/ — running the Lichess bot

The engine speaks UCI, so a standard bridge ([lichess-bot](https://github.com/lichess-bot-devs/lichess-bot))
can host it on Lichess. This directory holds the configuration and the setup
script for that.

## Setup

`setup.sh` and the `bot` control script are POSIX shell, so this path is
macOS/Linux. On Windows, run them under WSL, or drive lichess-bot directly with
the `config.yml` here — the engine itself is plain UCI and platform-neutral.

```bash
git clone https://github.com/pdloc06/PyCheckmate.git
cd PyCheckmate && uv sync

./deploy/setup.sh
```

`setup.sh` clones lichess-bot, builds its virtualenv, applies the patch below,
installs the config, and generates the launcher that points it at this engine.
It is idempotent, so re-running it is safe, and it reports anything it cannot
supply itself. Set `LICHESS_BOT_DIR` to put the clone somewhere other than
`~/PycharmProjects/lichess-bot`.

Two things it cannot do for you:

1. **The API token.** Create one at
   [lichess.org/account/oauth/token](https://lichess.org/account/oauth/token)
   with the `bot:play` scope, on a dedicated BOT account, and save it to
   `<clone>/.token` (one line, `chmod 600`). It is a credential: keep it out of
   git.
2. **A polyglot book**, if you leave `polyglot.enabled: true` in the config.
   Either drop a `.bin` into the clone's `engines/`, or set it to `false`.

Then link the control script and start:

```bash
ln -sf "$PWD/bot" ~/.local/bin/bot
bot up
```

## What is in here

| File | What it is |
| --- | --- |
| `config.yml` | The tuned lichess-bot config: matchmaking, rated play, opponent bounds, time controls. 91 lines of deliberate divergence from upstream's default, each commented. **This repo is its source of truth** — `setup.sh` overwrites the clone's copy, so edit it here. |
| `rate-limit.patch` | Six lines on `lib/lichess_bot.py`: sleep out a 429 cooldown rather than retrying every second and burying the log in tracebacks. |
| `setup.sh` | The installer described above. |

## Operating it

`bot up` / `bot down` / `bot status` / `bot log`, from the control script at the
repo root. Two things happen automatically:

- **Game records write themselves.** `bot up` also starts
  `engine/tools/sf_watch.py`, which grades each finished game with Stockfish in
  the idle gap before the next one begins and appends a record to
  `~/.local/share/pycheckmate/game_analysis.jsonl`. `bot down` waits for the
  current game *and* its analysis before stopping; `bot down now` skips both.
- **The engine version stamps itself.** `sf_watch` reads the git revision at
  startup and labels every record with it, writing the cut to
  `version_cuts.json`. Never average results across two labels. Override with
  `BOT_ENGINE_VERSION=<rev> bot up` when a run spans a docs-only commit; the
  `bot` script explains exactly when that is correct.

Full operations manual, including the traps: [`docs/LICHESS_BOT.md`](../docs/LICHESS_BOT.md).

## Known issue: the polyglot book shadows the engine's own

`config.yml` sets `polyglot.enabled: true` with `engines/komodo.bin` and
`max_depth: 20`. lichess-bot consults that book **before** it asks the engine
(`lib/engine_wrapper.py`, `get_book_move` at the top of `search`), so for the
first ~39 plies of every game the polyglot book chooses the move and
`books/book.json` — the 13,230-position book this project built for itself —
is never reached.

The engine's own book has therefore never been under test in rated play. To
let it play, set `polyglot.enabled: false` here and re-run `setup.sh`. It is
left as-is because changing it changes what the bot plays, which is a
measurement decision rather than a deployment one.
