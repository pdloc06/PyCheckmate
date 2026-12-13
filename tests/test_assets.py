"""
Every SVG asset must rasterize to something visible.

The loaders in `gui.graphics` fail quietly: a missing file only warns, and the
caches are never cleared, so a broken set leaves the previous set's surfaces
in place. A blank SVG is quieter still — SDL_image returns a fully transparent
surface for a file it cannot parse, such as one using a `<style>` block, and
nothing downstream complains.

So the assertion that matters is not "did a surface come back" but "does it
have any opaque pixels".
"""

import os
from pathlib import Path

import pytest

# Must be set before pygame initializes its video backend, so that these tests
# run on a machine with no display attached.
os.environ.setdefault('SDL_VIDEODRIVER', 'dummy')

import pygame as pg

import config
from gui import graphics

PIECES = ['bB', 'bK', 'bN', 'bP', 'bQ', 'bR', 'wB', 'wK', 'wN', 'wP', 'wQ', 'wR']


@pytest.fixture(scope='module', autouse=True)
def display():
    """Give pygame a video surface; loading images requires one."""
    pg.init()
    pg.display.set_mode((64, 64))
    yield
    pg.quit()


def has_opaque_pixels(surface: pg.Surface) -> bool:
    """
    Does this surface hold any non-transparent pixel?

    Sampling every second pixel is plenty to tell a drawn piece from an empty
    surface, and keeps the suite under a second.
    """
    width, height = surface.get_size()
    return any(
        surface.get_at((x, y)).a > 0
        for x in range(0, width, 2)
        for y in range(0, height, 2)
    )


@pytest.mark.parametrize('piece_set', graphics.list_piece_sets())
def test_every_piece_set_renders(piece_set):
    """Each discovered set supplies all 12 pieces, at both cached sizes."""
    graphics.load_pieces_images(piece_set)

    for piece in PIECES:
        for cache, name in ((config.IMAGES, 'IMAGES'),
                            (config.SMALL_IMAGES, 'SMALL_IMAGES')):
            assert piece in cache, f"{piece_set}/{piece} missing from {name}"
            surface = cache[piece]
            assert surface.get_width() > 0 and surface.get_height() > 0
            assert has_opaque_pixels(surface), (
                f"{piece_set}/{piece}.svg rasterized to a blank surface in {name}"
            )


def test_piece_sets_are_discovered():
    """
    Discovery finds the sets actually on disk, whatever they are named.

    Naming an optional set would test what happens to be shipped rather than
    the mechanism, and would break the moment that set was removed.
    """
    sets = graphics.list_piece_sets()
    assert 'standard' in sets, sets
    assert sets == sorted(p.name for p in Path('pieces').iterdir()
                          if p.is_dir() and not p.name.startswith('.')), sets


def test_assets_load_from_any_working_directory(tmp_path, monkeypatch):
    """
    Assets resolve against the package, not the shell's working directory.

    A relative `Path('pieces')` would only work when launched from the repo
    root, where a broken path still looks fine — hence the temp directory.
    """
    monkeypatch.chdir(tmp_path)

    assert 'standard' in graphics.list_piece_sets()

    graphics.load_pieces_images('standard')
    assert has_opaque_pixels(config.IMAGES['wK'])

    graphics.load_eval_icons()
    assert has_opaque_pixels(config.EVAL_ICONS_LOG['best'])


def test_every_eval_icon_renders():
    """Every review badge named by EVAL_ICON_NAMES loads at both sizes."""
    graphics.load_eval_icons()

    for name in graphics.EVAL_ICON_NAMES:
        for cache, cache_name in ((config.EVAL_ICONS_LOG, 'EVAL_ICONS_LOG'),
                                  (config.EVAL_ICONS_BOARD, 'EVAL_ICONS_BOARD')):
            assert name in cache, f"{name} missing from {cache_name}"
            surface = cache[name]
            assert surface.get_width() > 0 and surface.get_height() > 0
            assert has_opaque_pixels(surface), (
                f"{name}.svg rasterized to a blank surface in {cache_name}"
            )


def test_every_button_icon_renders():
    """Every button icon loads and keeps its tint color."""
    from gui import ui

    color = pg.Color('#629924')
    for name in ui.ICON_NAMES:
        surface = ui._icon_surface(name, 16, (color.r, color.g, color.b, color.a))
        assert has_opaque_pixels(surface), f"{name}.svg rasterized to a blank surface"
        # Anti-aliased strokes may have no fully opaque pixel; take the densest
        densest = max((surface.get_at((x, y)) for x in range(16) for y in range(16)),
                      key=lambda pixel: pixel.a)
        assert densest[:3] == (color.r, color.g, color.b), (name, densest)


# --- Two-click move entry ---
# Shared by the live game and the review screen (main.run_game / main.run_review),
# which both keep their own selection state. Pure functions precisely so this
# can be checked without a window or an event loop.
def test_square_click_selects_toggles_and_pairs():
    """Clicking selects, re-clicking the same square clears, a second pairs."""
    sq, clicks = graphics.apply_square_click(None, [], (6, 4))
    assert sq == (6, 4) and clicks == [(6, 4)]

    # Re-clicking the selected square deselects and drops the pending pair
    assert graphics.apply_square_click(sq, clicks, (6, 4)) == (None, [])

    # A different square completes the pair
    sq, clicks = graphics.apply_square_click(sq, clicks, (4, 4))
    assert sq == (4, 4) and clicks == [(6, 4), (4, 4)]


def test_match_click_move_finds_the_legal_move_or_none():
    """A click pair resolves to the matching legal move, else None."""
    from engine.board import GameState
    from engine.movegen import generate_legal

    gs = GameState()
    moves = generate_legal(gs)

    matched = graphics.match_click_move(moves, [(6, 4), (4, 4)])  # 1. e4
    assert matched is not None
    assert matched.get_uci_notation() == 'e2e4'

    # e2-e5 is not legal from the start position
    assert graphics.match_click_move(moves, [(6, 4), (3, 4)]) is None
