"""
Rendering the board, the pieces, and the interaction highlights.

This module also owns the two coordinate translations every other module uses,
`board_to_screen` and `screen_to_board`, so board flipping and the bar offsets
are handled in exactly one place. Never compute pixel coordinates elsewhere.
"""
import functools
from pathlib import Path

import pygame as pg
import config
from engine.board import BP, EMPTY, GameState, INT_TO_CODE, Move

# Resolved from this file, not the working directory, so the art loads however
# the game was launched.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
PIECES_DIR = PROJECT_ROOT / 'pieces'
EVAL_ICONS_DIR = PROJECT_ROOT / 'evaluate_icons'


def board_to_screen(row: int, col: int, board_flipped: bool) -> tuple[int, int]:
    """
    Board (row, col) -> the pixel coordinates of that square's top-left corner.

    Accounts for the flip, the top player bar, and the eval-bar gutter.

    Parameters
    ----------
    row : int
        Board row; 0 is rank 8.
    col : int
        Board column; 0 is file a.
    board_flipped : bool
    """
    draw_row = (7 - row) if board_flipped else row
    draw_col = (7 - col) if board_flipped else col
    return (
        config.BOARD_LEFT + draw_col * config.SQ_SIZE,
        config.BOARD_TOP + draw_row * config.SQ_SIZE,
    )


def screen_to_board(x: int, y: int, board_flipped: bool) -> tuple[int, int] | None:
    """
    Pixel (x, y) -> board (row, col).

    Returns
    -------
    tuple of int or None
        None when the click landed off the board, on a player bar or the
        move-log panel.
    """
    if not (config.BOARD_LEFT <= x < config.BOARD_LEFT + config.BOARD_WIDTH):
        return None
    if not (config.BOARD_TOP <= y < config.BOARD_TOP + config.BOARD_HEIGHT):
        return None

    clicked_col = (x - config.BOARD_LEFT) // config.SQ_SIZE
    clicked_row = (y - config.BOARD_TOP) // config.SQ_SIZE

    row = 7 - clicked_row if board_flipped else clicked_row
    col = 7 - clicked_col if board_flipped else clicked_col
    return row, col


Square = tuple[int, int]


def apply_square_click(sq_selected: Square | None, player_clicks: list[Square],
                       clicked_square: Square) -> tuple[Square | None, list[Square]]:
    """
    Advance the two-click move entry by one click.

    Clicking the selected square clears the selection; any other square
    becomes the new selection and joins the click pair. A pure function of the
    selection state rather than a closure over it, because the live game and
    the review screen each keep their own pair.

    Parameters
    ----------
    sq_selected : tuple of int or None
        The current selection.
    player_clicks : list of tuple of int
        Squares clicked so far this move, at most two.
    clicked_square : tuple of int
        The square just clicked.

    Returns
    -------
    tuple of (tuple of int or None, list of tuple of int)
        The new `(sq_selected, player_clicks)`.
    """
    if sq_selected == clicked_square:
        return None, []
    return clicked_square, [*player_clicks, clicked_square]


def match_click_move(valid_moves: list[Move],
                     player_clicks: list[Square]) -> Move | None:
    """
    The legal move spanning a completed two-click selection.

    Parameters
    ----------
    valid_moves : list of Move
    player_clicks : list of tuple of int
        Exactly two squares, origin and destination.

    Returns
    -------
    Move or None
        None when the pair is not a legal move; the caller then treats the
        second click as a fresh selection.
    """
    start, end = player_clicks
    return next(
        (
            move for move in valid_moves
            if (move.start_row, move.start_col) == start
            and (move.end_row, move.end_col) == end
        ),
        None,
    )


def load_pieces_images(pieces_type: str | None = None) -> None:
    """
    Load a piece set into the global image caches.

    Parameters
    ----------
    pieces_type : str, optional
        Subdirectory of pieces/ to load. Defaults to `config.PIECE_SET`.
    """
    if pieces_type is None:
        pieces_type = config.PIECE_SET
    pieces = ['bB', 'bK', 'bN', 'bP', 'bQ', 'bR', 'wB', 'wK', 'wN', 'wP', 'wQ', 'wR']
    for piece in pieces:
        img_path = PIECES_DIR / pieces_type / f'{piece}.svg'
        if img_path.exists():
            # Rasterize the vector once per cached size rather than scaling
            # one bitmap down, which is what keeps the tiny captured-material
            # icon sharp instead of a blurred downsample.
            config.IMAGES[piece] = pg.image.load_sized_svg(
                img_path, (config.SQ_SIZE, config.SQ_SIZE)
            )
            # A tiny copy for the captured-material row
            config.SMALL_IMAGES[piece] = pg.image.load_sized_svg(
                img_path, (config.CAPTURED_ICON_SIZE, config.CAPTURED_ICON_SIZE)
            )
        else:
            print(f"Image not found for piece: {piece}")
    config.PIECE_SET = pieces_type


def list_piece_sets() -> list[str]:
    """
    The piece sets available under pieces/, sorted.

    A directory counts as a set when it holds a white king image, which
    filters out stray folders and OS metadata.
    """
    pieces_dir = PIECES_DIR
    if not pieces_dir.is_dir():
        return [config.PIECE_SET]
    sets = sorted(
        entry.name for entry in pieces_dir.iterdir()
        if entry.is_dir() and (entry / 'wK.svg').exists()
    )
    return sets or [config.PIECE_SET]


# Every review quality tag plus the end-of-game badges drawn on the kings.
# Values are the evaluate_icons/ file stems.
EVAL_ICON_NAMES: tuple[str, ...] = (
    'brilliant', 'great_find', 'best', 'excellent', 'good', 'book',
    'inaccuracy', 'mistake', 'missed_win', 'blunder', 'forced',
    'checkmate_white', 'checkmate_black', 'draw_white', 'draw_black',
    'winner',
)


def load_eval_icons() -> None:
    """
    Load the move-quality badges, cached at two sizes: small for the move-log
    rows, larger for the badge drawn on the moved piece.
    """
    for name in EVAL_ICON_NAMES:
        icon_path = EVAL_ICONS_DIR / f'{name}.svg'
        if not icon_path.exists():
            print(f"Icon not found: {icon_path}")
            continue
        # Rendered from the vector at each size, as the pieces are.
        # `load_sized_svg` preserves the source aspect ratio instead of
        # stretching to the requested box, which is why these use a square
        # viewBox — a non-square one comes back narrower than tall.
        config.EVAL_ICONS_LOG[name] = pg.image.load_sized_svg(
            icon_path, (config.EVAL_ICON_LOG_SIZE, config.EVAL_ICON_LOG_SIZE)
        )
        config.EVAL_ICONS_BOARD[name] = pg.image.load_sized_svg(
            icon_path, (config.EVAL_ICON_BOARD_SIZE, config.EVAL_ICON_BOARD_SIZE)
        )

def cache_coordinate_fonts(coord_font: pg.font.Font) -> None:
    """Pre-render rank and file labels in each square color's contrasting color."""
    for name, text_color in (('light', config.board_colors[1]), ('dark', config.board_colors[0])):
        for label in [str(rank) for rank in range(1, 9)] + [chr(ord('a') + f) for f in range(8)]:
            config.COORD_SURFACES[name][label] = coord_font.render(label, True, text_color)


def draw_game_state(
    screen: pg.Surface,
    gs: GameState,
    valid_moves: list[Move],
    sq_selected: tuple[int, int] | None,
    board_flipped: bool,
    coord_font: pg.font.Font
) -> None:
    """Draw the board, highlights, check glow, pieces, and the selection's targets."""
    draw_board(screen, coord_font, board_flipped)
    highlight_last_move(screen, gs, board_flipped)
    highlight_check(screen, gs, board_flipped)
    highlight_selection(screen, gs, sq_selected, board_flipped)
    draw_pieces(screen, gs.board, board_flipped)
    draw_move_hints(screen, gs, valid_moves, sq_selected, board_flipped)


def draw_board(screen: pg.Surface, coord_font: pg.font.Font, board_flipped: bool) -> None:
    """Draw the checkered squares and the edge coordinates."""
    inset = 4
    for row in range(config.DIMENSION):
        for col in range(config.DIMENSION):
            color_index = (row + col) % 2
            x, y = board_to_screen(row, col, board_flipped)
            rect = pg.Rect(x, y, config.SQ_SIZE, config.SQ_SIZE)
            pg.draw.rect(screen, config.board_colors[color_index], rect)

            labels = config.COORD_SURFACES['light' if color_index == 0 else 'dark']
            draw_row = (7 - row) if board_flipped else row
            draw_col = (7 - col) if board_flipped else col
            if draw_col == 0:
                screen.blit(labels[str(8 - row)], (rect.x + inset, rect.y + inset - 2))
            if draw_row == 7:
                text = labels[chr(ord('a') + col)]
                screen.blit(text, (rect.right - text.get_width() - inset,
                                   rect.bottom - text.get_height() - inset + 2))


def draw_pieces(screen: pg.Surface, board: list[list[int]], board_flipped: bool) -> None:
    """Draw every piece on the board."""
    for row in range(config.DIMENSION):
        for col in range(config.DIMENSION):
            piece = board[row][col]
            if piece != EMPTY:
                x, y = board_to_screen(row, col, board_flipped)
                screen.blit(config.IMAGES[INT_TO_CODE[piece]], (x, y))


@functools.cache
def _square_overlay(rgba: tuple[int, int, int, int], size: int) -> pg.Surface:
    surface = pg.Surface((size, size), pg.SRCALPHA)
    surface.fill(rgba)
    return surface


@functools.cache
def _hint_overlays(size: int) -> tuple[pg.Surface, pg.Surface]:
    """(dot for an empty target, corner ring for a capture), built once per size."""
    dot = pg.Surface((size, size), pg.SRCALPHA)
    pg.draw.circle(dot, config.MOVE_HINT, (size // 2, size // 2), round(size * 0.16))
    ring = pg.Surface((size, size), pg.SRCALPHA)
    pg.draw.circle(ring, config.MOVE_HINT, (size // 2, size // 2), size // 2, round(size * 0.09))
    return dot, ring


@functools.cache
def _check_glow(size: int) -> pg.Surface:
    """A red radial glow, strongest at the center, for a king in check."""
    glow = pg.Surface((size, size), pg.SRCALPHA)
    steps = size // 2
    for i in range(steps, 0, -1):
        alpha = round(230 * (1 - i / steps) ** 0.8)
        pg.draw.circle(glow, (*config.CHECK_GLOW, alpha), (size // 2, size // 2), i)
    return glow


def highlight_selection(
    screen: pg.Surface, gs: GameState, sq_selected: tuple[int, int] | None, board_flipped: bool
) -> None:
    """Tint the selected square when it holds a piece of the side to move."""
    if sq_selected is None:
        return
    row, col = sq_selected
    piece = gs.board[row][col]
    if piece != EMPTY and (piece < BP) == gs.white_to_move:
        screen.blit(_square_overlay(config.SELECTED_TINT, config.SQ_SIZE),
                    board_to_screen(row, col, board_flipped))


def draw_move_hints(
    screen: pg.Surface, gs: GameState, valid_moves: list[Move],
    sq_selected: tuple[int, int] | None, board_flipped: bool
) -> None:
    """Mark the selected piece's legal targets: a dot, or a ring around a capture."""
    if sq_selected is None:
        return
    dot, ring = _hint_overlays(config.SQ_SIZE)
    for move in valid_moves:
        if (move.start_row, move.start_col) == sq_selected:
            capture = gs.board[move.end_row][move.end_col] != EMPTY or move.is_enpassant_move
            screen.blit(ring if capture else dot,
                        board_to_screen(move.end_row, move.end_col, board_flipped))


def highlight_check(screen: pg.Surface, gs: GameState, board_flipped: bool) -> None:
    """Glow under the king of the side to move when it is in check."""
    if gs.in_check:
        row, col = gs.white_king_location if gs.white_to_move else gs.black_king_location
        screen.blit(_check_glow(config.SQ_SIZE), board_to_screen(row, col, board_flipped))


def highlight_last_move(screen: pg.Surface, gs: GameState, board_flipped: bool) -> None:
    """Tint the start and end squares of the last move played."""
    if gs.move_log:
        last = gs.move_log[-1]
        tint = _square_overlay(config.LAST_MOVE_TINT, config.SQ_SIZE)
        screen.blit(tint, board_to_screen(last.start_row, last.start_col, board_flipped))
        screen.blit(tint, board_to_screen(last.end_row, last.end_col, board_flipped))
