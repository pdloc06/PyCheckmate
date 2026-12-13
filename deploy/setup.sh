#!/bin/bash
# Stand the PyCheckmate Lichess bot up on a fresh machine.
#
# lichess-bot is a third-party AGPL-3.0 project that updates itself, so it is
# *not* vendored into this repo. What lives here instead is the three-item
# delta that makes a stock clone play PyCheckmate — a config, a patch, and a
# launcher — plus this script to apply them. Re-running it is safe: every step
# checks before it writes.
#
#   ./deploy/setup.sh            # clone (or reuse) ~/PycharmProjects/lichess-bot
#   LICHESS_BOT_DIR=/somewhere ./deploy/setup.sh
#
# Afterwards, `bot up` / `bot down` / `bot status` drive it (see docs/LICHESS_BOT.md).
set -euo pipefail

PYCHECKMATE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LICHESS_BOT_DIR="${LICHESS_BOT_DIR:-$HOME/PycharmProjects/lichess-bot}"
UPSTREAM="https://github.com/lichess-bot-devs/lichess-bot"
# The revision this delta was captured against. A newer upstream is usually
# fine, but if the patch below fails to apply, this is the commit that works.
KNOWN_GOOD="b95d251725ee30051fe9eb0ca83a20127c8dbaa6"

say() { printf '\n== %s\n' "$1"; }

say "PyCheckmate: $PYCHECKMATE_DIR"
say "lichess-bot: $LICHESS_BOT_DIR"

# 1. The clone -----------------------------------------------------------
if [ ! -d "$LICHESS_BOT_DIR/.git" ]; then
    say "Cloning lichess-bot (upstream $KNOWN_GOOD known good)"
    git clone "$UPSTREAM" "$LICHESS_BOT_DIR"
else
    say "Clone already present, leaving it alone"
fi

# 2. Its virtualenv ------------------------------------------------------
# lichess-bot manages its own venv with plain pip; PyCheckmate's uv venv is a
# separate thing and the two must not be crossed (the `bot` script identifies
# bot processes by which venv's python they run).
if [ ! -x "$LICHESS_BOT_DIR/.venv/bin/python" ]; then
    say "Creating lichess-bot's venv and installing its requirements"
    python3 -m venv "$LICHESS_BOT_DIR/.venv"
    "$LICHESS_BOT_DIR/.venv/bin/pip" install --quiet --upgrade pip
    "$LICHESS_BOT_DIR/.venv/bin/pip" install --quiet -r "$LICHESS_BOT_DIR/requirements.txt"
else
    say "venv already present"
fi

# 3. The rate-limit patch ------------------------------------------------
# Six lines: sleep out a 429 cooldown instead of retrying every second. Without
# it a rate-limit event buries the log in tracebacks. See rate-limit.patch.
say "Applying the rate-limit patch"
if git -C "$LICHESS_BOT_DIR" apply --check "$PYCHECKMATE_DIR/deploy/rate-limit.patch" 2>/dev/null; then
    git -C "$LICHESS_BOT_DIR" apply "$PYCHECKMATE_DIR/deploy/rate-limit.patch"
    echo "   applied"
elif git -C "$LICHESS_BOT_DIR" apply --reverse --check "$PYCHECKMATE_DIR/deploy/rate-limit.patch" 2>/dev/null; then
    echo "   already applied, skipping"
else
    echo "   !! patch does not apply cleanly — upstream has moved."
    echo "      Either reapply the change by hand (it is six lines) or:"
    echo "      git -C '$LICHESS_BOT_DIR' checkout $KNOWN_GOOD"
fi

# 4. The config ----------------------------------------------------------
# Overwritten every run on purpose: this repo is the source of truth for it,
# so a tweak made in the clone is a tweak that will be lost. Edit
# deploy/config.yml and re-run instead.
say "Installing config.yml (this repo is its source of truth)"
cp "$PYCHECKMATE_DIR/deploy/config.yml" "$LICHESS_BOT_DIR/config.yml"

# 5. The game records ---------------------------------------------------
# lichess-bot writes a PGN per game into the clone's game_records/. Inside a
# third-party clone they die with a re-clone or `git clean`, so that folder is
# a symlink into the data directory sf_watch already uses. A real folder left
# by an older setup is moved over first; mv keeps each file's mtime, which
# sf_watch's version cuts depend on.
RECORDS_DIR="$HOME/.local/share/pycheckmate/game_records"
RECORDS_LINK="$LICHESS_BOT_DIR/game_records"
mkdir -p "$RECORDS_DIR"
if [ -L "$RECORDS_LINK" ]; then
    say "game_records already links to $(readlink "$RECORDS_LINK")"
else
    if [ -d "$RECORDS_LINK" ]; then
        say "Moving $(find "$RECORDS_LINK" -mindepth 1 -maxdepth 1 | wc -l | tr -d ' ') game record(s) to $RECORDS_DIR"
        # -n never overwrites; a name clash stays behind and rmdir stops the script
        find "$RECORDS_LINK" -mindepth 1 -maxdepth 1 -exec mv -n {} "$RECORDS_DIR"/ \;
        rmdir "$RECORDS_LINK"
    fi
    ln -s "$RECORDS_DIR" "$RECORDS_LINK"
    say "Linked game_records -> $RECORDS_DIR"
fi

# 6. The launcher --------------------------------------------------------
# lichess-bot wants an executable, not a Python module, so this shim cd's into
# PyCheckmate and execs the UCI adapter under PyPy (~1.3x the search speed).
# Generated rather than committed because it has to carry an absolute path.
# The trailing `lichess-bot` is ignored by engine.uci; it marks this process so
# `bot down` and sf_watch wait on the bot's engine, not the GUI's.
say "Writing engines/engine.sh"
mkdir -p "$LICHESS_BOT_DIR/engines"
cat > "$LICHESS_BOT_DIR/engines/engine.sh" <<EOF
#!/bin/sh
# Generated by PyCheckmate's deploy/setup.sh — edit that, not this.
cd "$PYCHECKMATE_DIR" && exec uv run --no-project -p pypy3.11 python -m engine.uci lichess-bot
EOF
chmod +x "$LICHESS_BOT_DIR/engines/engine.sh"

# 7. Things this script cannot supply ------------------------------------
say "Checks"
if [ ! -s "$LICHESS_BOT_DIR/.token" ]; then
    echo "   !! MISSING: $LICHESS_BOT_DIR/.token"
    echo "      A Lichess bot-account API token, on one line, no newline needed."
    echo "      Create at https://lichess.org/account/oauth/token (scope: bot:play)"
    echo "      Then: chmod 600 '$LICHESS_BOT_DIR/.token'"
else
    echo "   .token present"
fi

if grep -q '^\s*enabled: true' <(sed -n '/polyglot:/,/min_weight/p' "$LICHESS_BOT_DIR/config.yml") \
   && [ ! -f "$LICHESS_BOT_DIR/engines/komodo.bin" ]; then
    echo "   !! config.yml enables the polyglot book but engines/komodo.bin is absent."
    echo "      Either drop a polyglot .bin there, or set polyglot.enabled: false"
    echo "      to let the engine's own books/book.json play (see deploy/README.md)."
fi

command -v uv >/dev/null || echo "   !! 'uv' not on PATH — needed to run the engine"
uv python find pypy >/dev/null 2>&1 || echo "   note: PyPy not found; engine falls back to CPython (~1.3x slower). 'uv python install pypy3.11'"
command -v stockfish >/dev/null || echo "   note: stockfish not on PATH — the sf_watch analysis pass needs it ('brew install stockfish')"

say "Done. Link the control script, then start:"
echo "   ln -sf '$PYCHECKMATE_DIR/bot' ~/.local/bin/bot"
echo "   bot up"
