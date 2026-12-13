"""
Global configuration and asset caches: dimensions, framerate, theme colors,
AI limits, and the image/text surface caches used for rendering.
"""
import functools
from pathlib import Path

import pygame as pg

# Board dimensions and layout
BOARD_WIDTH = BOARD_HEIGHT = 640
MOVE_LOG_PANEL_WIDTH = 300

# Player info bars (rendered above and below the board)
PLAYER_BAR_HEIGHT = 52
BOARD_TOP = PLAYER_BAR_HEIGHT  # Vertical pixel offset where the board starts

# Left edge of the board. 0 during play; the review screen sets it to
# EVAL_BAR_WIDTH for the eval-bar gutter. Mutated at runtime on purpose —
# board_to_screen()/screen_to_board() read it every call.
BOARD_LEFT = 0
EVAL_BAR_WIDTH = 40

# Total window dimensions
WIDTH = BOARD_WIDTH + MOVE_LOG_PANEL_WIDTH
HEIGHT = BOARD_HEIGHT + 2 * PLAYER_BAR_HEIGHT
MOVE_LOG_PANEL_HEIGHT = HEIGHT

# Board properties
DIMENSION = 8  # Dimensions of a chess board are 8x8
SQ_SIZE = BOARD_WIDTH // DIMENSION

# Framerate settings
# 60, not 20: macOS window drags felt laggy at 20 on a measured A/B. A frame
# draws in under 2.5 ms, so the cost is small.
MAX_FPS = 60
ANIMATION_FPS = 60

# AI search settings
AI_MAX_DEPTH = 4       # Maximum iterative-deepening depth for the move finder
AI_TIME_LIMIT = 5.0    # Soft time limit (seconds) per AI move

# Game review searches every position, so it runs far shallower than live
# play: a 40-move game is already ~80 searches.
REVIEW_MAX_DEPTH = 3
REVIEW_TIME_LIMIT = 0.4

# Menu time controls: name -> (initial_seconds, increment_seconds).
# `None` initial seconds disables the clocks entirely.
GAME_MODES: dict[str, tuple[int | None, int]] = {
    'Bullet': (60, 0),
    'Blitz': (5 * 60, 0),
    'Rapid': (10 * 60, 0),
    'Classical': (30 * 60, 0),
    'No Clock': (None, 0),
}

# Host the search in a PyPy UCI subprocess, whose JIT is ~2x faster (see
# uci_client.py). Needs PyPy on PATH or via uv; falls back silently to the
# in-process search when unavailable.
AI_USE_UCI_ENGINE = True

# Subdirectory of pieces/ to load graphics from; cycled by the main menu.
PIECE_SET = 'standard'

# Global caches
IMAGES: dict[str, pg.Surface] = {}  # Storing chess pieces' images
SMALL_IMAGES: dict[str, pg.Surface] = {}  # Downscaled piece images for the captured-material row
CAPTURED_ICON_SIZE = 20
# Pre-rendered rank/file labels, keyed by the color of the square they sit on
COORD_SURFACES: dict[str, dict[str, pg.Surface]] = {'light': {}, 'dark': {}}

# Move-quality badges (evaluate_icons/), pre-scaled: small for move-log
# rows, large for the badge drawn on the moved piece.
EVAL_ICONS_LOG: dict[str, pg.Surface] = {}
EVAL_ICONS_BOARD: dict[str, pg.Surface] = {}
EVAL_ICON_LOG_SIZE = 18
EVAL_ICON_BOARD_SIZE = 28

# Light and dark squares, indexed by (row + col) % 2
board_colors: list[pg.Color] = [pg.Color('#f0d9b5'), pg.Color('#b58863')]

# Board overlays, RGBA
LAST_MOVE_TINT = (155, 199, 0, 105)
SELECTED_TINT = (20, 85, 30, 128)
MOVE_HINT = (20, 85, 30, 90)
CHECK_GLOW = (230, 40, 30)

# Shared UI theme colors (lichess-inspired dark panel palette)
THEME: dict[str, pg.Color] = {
    'panel_bg': pg.Color('#262421'),
    'panel_row': pg.Color('#2b2927'),
    'panel_select': pg.Color('#4c4a48'),
    'button': pg.Color('#3c3a38'),
    'button_hover': pg.Color('#4c4a48'),
    'button_press': pg.Color('#302e2c'),
    'border': pg.Color('#5c5a58'),
    'text': pg.Color('white'),
    'text_dim': pg.Color('#c9c8c7'),
    'text_muted': pg.Color('#989795'),
    'accent': pg.Color('#629924'),
    'bar_bg': pg.Color('#1f1d1b'),
    'bar_active': pg.Color('#333130'),
    'clock_bg': pg.Color('#3c3a38'),         # Idle clock (not this player's turn)
    'clock_active_bg': pg.Color('#e8e6e3'),  # Ticking clock, light so it reads as "live"
    'clock_low_bg': pg.Color('#c0392b'),     # Ticking clock under 20 seconds remaining
    'accent_hover': pg.Color('#77b52e'),
    'accent_press': pg.Color('#4f7a1d'),
    'danger': pg.Color('#e06c5c'),
}

FONTS_DIR = Path(__file__).resolve().parent / 'assets' / 'fonts'


@functools.cache
def font(size: int, bold: bool = False) -> pg.font.Font:
    """Inter at `size` px, SemiBold when `bold`; a system font if the file is missing."""
    path = FONTS_DIR / ('Inter-SemiBold.ttf' if bold else 'Inter-Regular.ttf')
    if path.exists():
        return pg.font.Font(path, size)
    return pg.font.SysFont('Helvetica,Arial', size, bold=bold)
