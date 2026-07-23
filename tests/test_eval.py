"""Evaluation-term checks. Perft/search correctness lives elsewhere; this file
guards the static evaluation's positional terms."""
from engine import eval as ev
from engine.board import GameState


def _score(fen: str) -> int:
    """Evaluate a FEN with the eval cache cleared, so a monkeypatched constant
    actually takes effect instead of returning a stale memoized score."""
    ev._EVAL_CACHE.clear()
    return ev.evaluate(GameState.from_fen(fen))


def test_king_attacker_term_penalizes_a_surrounded_king(monkeypatch):
    # White king on g1 with a black queen (h4) and knight (g4) bearing down on
    # its ring; Black is up material, so the score is negative either way. The
    # king-attacker term must make it *more* negative than with the term off —
    # that extra penalty is the whole point, and its sign must favour the side
    # doing the attacking (here, Black).
    swarm = "6k1/8/8/8/6nq/8/5PPP/5RK1 w - - 0 1"

    with_term = _score(swarm)
    monkeypatch.setattr(ev, "KING_ATTACKER_WEIGHT", 0)
    without_term = _score(swarm)

    assert with_term < without_term


def test_king_ring_clips_to_the_board():
    # Interior king: eight neighbours. Corner king: three.
    assert len(ev._king_ring(4, 4)) == 8
    assert len(ev._king_ring(0, 0)) == 3
    assert (0, 0) not in ev._king_ring(0, 0)  # never the king's own square
