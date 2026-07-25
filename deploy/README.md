# deploy/ — standing the Lichess bot back up

Everything the bot needs that is *ours*, so that a fresh machine takes one
command:

```bash
git clone <this repo> && cd PyCheckmate && uv sync
./deploy/setup.sh
# drop a token in ~/PycharmProjects/lichess-bot/.token
ln -sf "$PWD/bot" ~/.local/bin/bot && bot up
```

## Why lichess-bot is not vendored here

The bot half of this project is [lichess-bot](https://github.com/lichess-bot-devs/lichess-bot),
a third-party program that speaks the Lichess API and drives a UCI engine.
Copying it into this repo was considered and rejected for three reasons:

1. **It is AGPL-3.0.** This repo is a personal learning project under its own
   terms. Keeping lichess-bot as a separate clone keeps that boundary clean
   rather than pulling its license across the whole tree.
2. **It updates itself.** Its own commit log is a run of "Auto update version
   to …" bumps. Vendoring freezes a fork that then has to be maintained by
   hand, forever, for no benefit.
3. **It is mostly bulk we do not own** — a venv, a 9 MB opening book, and
   hundreds of megabytes of logs.

What is actually irreplaceable is small, and until now it existed **only** on
one Mac. That is the real risk this directory removes:

| File | What it is |
| --- | --- |
| `config.yml` | The tuned lichess-bot config — matchmaking, rated play, opponent bounds, time controls, the `challenge_timeout: 2` reasoning. 91 lines of deliberate divergence from upstream's default, each commented. **This repo is its source of truth**; `setup.sh` overwrites the clone's copy every run, so edit it here. |
| `rate-limit.patch` | Six lines against `lib/lichess_bot.py`: sleep out a 429 cooldown instead of retrying every second and burying the log in tracebacks. |
| `setup.sh` | Clones, builds the venv, applies the patch, installs the config, generates the launcher, and reports what is missing. Idempotent. |

Not here, deliberately: **`.token`** (a secret — it belongs in
`~/PycharmProjects/lichess-bot/.token`, mode 600, and nowhere in git) and
`engines/komodo.bin` (a third-party binary; see below).

## Once it is up

`bot up` / `bot down` / `bot status` / `bot log` — the control script at the
repo root, symlinked to `~/.local/bin/bot`. It already automates the two things
that would otherwise need doing by hand:

- **Game records write themselves.** `bot up` also starts
  `engine/tools/sf_watch.py`, which grades each finished game with Stockfish in
  the idle gap before the next one and appends a record to
  `~/.local/share/pycheckmate/game_analysis.jsonl`. `bot down` waits for the
  current game *and* its analysis before stopping (`bot down now` skips both).
- **The engine version stamps itself.** `sf_watch` reads the git revision at
  startup and labels every record with it, writing the cut to
  `version_cuts.json`. Never average results across two labels. Override with
  `BOT_ENGINE_VERSION=<rev> bot up` when a run spans a docs-only commit — the
  `bot` script explains exactly when that is correct.

Full operations manual, including the traps: `docs/LICHESS_BOT.md`.

## Known issue: the polyglot book shadows our own

`config.yml` currently sets `polyglot.enabled: true` with `engines/komodo.bin`
and `max_depth: 20`. lichess-bot consults that book **before** it ever asks the
engine (`lib/engine_wrapper.py`, `get_book_move` at the top of `search`), so for
the first ~39 plies of every game the Komodo book is choosing the moves and
`books/book.json` — the 13,230-position book this project built for itself — is
never reached.

That means the engine's own book has effectively never been under test in rated
play. To let it play, set `polyglot.enabled: false` here and re-run `setup.sh`.
Left as-is for now because changing it changes what the bot plays, and that is a
measurement decision, not a deployment one.
