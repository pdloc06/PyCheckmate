"""The move-log panel: hit-testing matches `draw_move_log`, and the result text."""
import pygame as pg

import config
from engine import pgn
from engine.movegen import generate_legal
from gui import ui


def _setup() -> tuple[pg.font.Font, int, int, int, int]:
    pg.font.init()
    font = config.font(16)
    item_height = font.get_height() + ui.LOG_LINE_SPACING
    max_lines = (config.MOVE_LOG_PANEL_HEIGHT - ui._log_reserved_bottom(False)) // item_height
    _, white_x, black_x = ui.log_columns(config.BOARD_WIDTH)
    return font, item_height, max_lines, white_x, black_x


def test_click_on_a_drawn_move_selects_it():
    font, item_height, _, white_x, black_x = _setup()
    y = ui.LOG_TOP_PADDING + item_height // 2
    assert ui.get_move_log_click_index((white_x, y), 4, font) == 0
    assert ui.get_move_log_click_index((black_x, y), 4, font) == 1


def test_click_below_the_visible_lines_selects_nothing():
    """The result line sits below the last visible move line."""
    font, item_height, max_lines, white_x, _ = _setup()
    y = ui.LOG_TOP_PADDING + max_lines * item_height + 5
    assert ui.get_move_log_click_index((white_x, y), 2 * max_lines + 10, font) is None


def test_click_on_an_empty_black_cell_selects_nothing():
    font, item_height, _, _, black_x = _setup()
    y = ui.LOG_TOP_PADDING + item_height // 2
    assert ui.get_move_log_click_index((black_x, y), 1, font) is None


def test_game_result_names_the_reason():
    """The result card's text, for each way a game ends."""
    mate = pgn.game_from_pgn('1. f3 e5 2. g4 Qh4#')
    generate_legal(mate)
    assert ui.game_result(mate) == ('0-1', 'Black wins by checkmate')
    assert ui.game_result(mate, '1-0') == ('1-0', 'White wins on time')

    repeated = pgn.game_from_pgn('1. Nf3 Nf6 2. Ng1 Ng8 3. Nf3 Nf6 4. Ng1 Ng8')
    generate_legal(repeated)
    assert ui.game_result(repeated) == ('½-½', 'Draw by threefold repetition')

    ongoing = pgn.game_from_pgn('1. e4')
    generate_legal(ongoing)
    assert ui.game_result(ongoing) is None
