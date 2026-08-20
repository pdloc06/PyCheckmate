"""
Measurement and operations tooling: everything that *studies* the engine
rather than being part of it.

`engine/` proper stays pure stdlib so it can run under PyPy. These modules
carry no such constraint — they shell out to `stockfish` and `fastchess`, read
game records, and only ever run by hand or from the `bot` script.

The dependency runs one way: tools import the engine, never the reverse.

Modules
-------
bench     : node-count determinism check and interpreter speed comparison
calibrate : absolute strength against UCI_Elo-limited Stockfish
sprt      : fastchess wrapper for sequential probability ratio tests
selfplay  : engine-vs-engine games
sf_review : Stockfish grading of a directory of games
sf_watch  : background watcher that grades each game as the bot finishes it
tune      : Texel fitting of the evaluation constants
build_book: build books/book.json from a PGN corpus
"""
