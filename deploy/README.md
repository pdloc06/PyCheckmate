# deploy/: setting up the Lichess bot

The engine speaks UCI, so a standard bridge
([lichess-bot](https://github.com/lichess-bot-devs/lichess-bot)) can host it on
Lichess. This page covers installing it and bringing it back. How it works, and
the traps: [`docs/LICHESS_BOT.md`](../docs/LICHESS_BOT.md).

| File | What it is |
| --- | --- |
| `setup.sh` | The installer. Safe to run again: it re-pushes the config and skips what is already done. |
| `config.yml` | The bridge's config: matchmaking, rated play, opponent bounds, time controls. Edit it here, because `setup.sh` overwrites the clone's copy. |
| `rate-limit.patch` | Six lines on `lib/lichess_bot.py`: sleep out a 429 cooldown instead of retrying every second and burying the log in tracebacks. |

## Bring the bot back after a long gap

```bash
cd ~/Projects/PyCheckmate
git pull                       # the engine runs from the working tree
./deploy/setup.sh
bot up && bot status
```

If it does not start, check these. All were true on 2026-08-05:

| Thing | State | Why it matters |
| --- | --- | --- |
| `<clone>/.token` | present, `chmod 600` | The likeliest failure: a revoked or deleted token stops the bot at startup |
| lichess-bot clone | on the `KNOWN_GOOD` commit in `setup.sh`, patch applied | Upstream changes cannot surprise you |
| clone virtualenv | Python 3.12 | `setup.sh` rebuilds it if missing |
| `engines/engine.sh` | runs `engine.uci` from this repo under PyPy | The bot plays whatever is in your working tree, so `git pull` is the whole upgrade |
| `<clone>/game_records` | symlink to `~/.local/share/pycheckmate/game_records` | The PGNs survive a re-clone |
| PyPy 3.11 | installed via uv | `uv python install pypy3.11` if not |

The other failure seen here is an **HTTP 429 lockout** after several restarts in
a row. Batch config edits into one `bot down` / `bot up`, and see
[the rate-limit trap](../docs/LICHESS_BOT.md#the-rate-limit-trap).

## Set up on a new machine

`setup.sh` and `bot` are POSIX shell, for macOS and Linux. On Windows, run them
under WSL, or drive lichess-bot directly with the `config.yml` here.

1. Clone and install:

   ```bash
   git clone https://github.com/pdloc06/PyCheckmate.git
   cd PyCheckmate && uv sync
   ./deploy/setup.sh
   ```

   The script clones lichess-bot to `~/Projects/lichess-bot` (set
   `LICHESS_BOT_DIR` to change that), builds its virtualenv, applies the patch,
   installs the config, links `game_records/` and writes the engine launcher. It
   reports anything it cannot supply.

2. Create an API token at
   [lichess.org/account/oauth/token](https://lichess.org/account/oauth/token)
   with the `bot:play` scope, on a dedicated BOT account. Save it to
   `<clone>/.token` (one line, `chmod 600`) and keep it out of git.

3. Link the control script and start:

   ```bash
   ln -sf "$PWD/bot" ~/.local/bin/bot
   bot up
   ```

You need a polyglot `.bin` in the clone's `engines/` only if you turn
`polyglot.enabled` back on. It is off so that the engine's own book plays
([why](../docs/BUILD_LOG.md#the-book-that-never-played)).
