"""The Game Analysis import screen rejects positions the engine cannot play."""
import pytest

import main


def test_import_rejects_side_not_to_move_in_check():
    """White to move while Black's king is attacked: the engine would take it."""
    with pytest.raises(ValueError, match='not to move is in check'):
        main._parse_imported_game('4k3/4R3/8/8/8/8/8/4K3 w - - 0 1')


def test_import_accepts_side_to_move_in_check():
    gs = main._parse_imported_game('4k3/4R3/8/8/8/8/8/4K3 b - - 0 1')
    assert gs.in_check and not gs.white_to_move
