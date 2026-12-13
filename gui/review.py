"""
Rendering for the game review.

Everything the review screen adds on top of the normal board: the eval bar in
the left gutter, the tagged move list, the quality badge on the moved piece,
the best-move arrow, and the FEN/PGN import screen. Drawing and hit-testing
only — the event loops that drive the review live in main.py.
"""
import subprocess
import sys

import pygame as pg
import config
from engine import analysis, board
from gui import graphics, ui

# Move-list layout: like ui.draw_move_log, plus an icon column before each
# move's text
REVIEW_LOG_TOP = 72               # below the panel header
REVIEW_LOG_LINE_SPACING = 10
REVIEW_LOG_RESERVED_BOTTOM = 3 * (ui.BUTTON_HEIGHT + ui.BUTTON_GAP) + ui.PANEL_PAD + 8
VARIATION_BAR_HEIGHT = 44         # the "Back to game" strip

# A variation being explored: (base, moves, worker, cursor) — the mainline
# index it branched from, its moves, its own analyser, and how many of those
# moves are currently on the board.
Variation = tuple[int, list[board.Move], analysis.GameAnalysis, int]

_ICON_TEXT_GAP = 6

# Near-white and near-black, so the bar reads as "how much of the game belongs
# to each side"
_BAR_WHITE = pg.Color('#f0f0f0')
_BAR_BLACK = pg.Color('#454341')


def panel_x() -> int:
    """Left edge of the review panel, past the board and the eval bar."""
    return config.BOARD_LEFT + config.BOARD_WIDTH


def get_review_button_rects() -> tuple[pg.Rect, pg.Rect, pg.Rect, pg.Rect]:
    """Rects for the review buttons: (exit, prev, next, flip)."""
    left = panel_x() + ui.PANEL_PAD
    width = config.MOVE_LOG_PANEL_WIDTH - 2 * ui.PANEL_PAD
    half = (width - ui.BUTTON_GAP) // 2
    step = ui.BUTTON_HEIGHT + ui.BUTTON_GAP
    bottom = config.HEIGHT - ui.PANEL_PAD - ui.BUTTON_HEIGHT
    exit_btn = pg.Rect(left, bottom - 2 * step, width, ui.BUTTON_HEIGHT)
    prev_btn = pg.Rect(left, bottom - step, half, ui.BUTTON_HEIGHT)
    next_btn = pg.Rect(left + half + ui.BUTTON_GAP, bottom - step, half, ui.BUTTON_HEIGHT)
    flip_btn = pg.Rect(left, bottom, width, ui.BUTTON_HEIGHT)
    return exit_btn, prev_btn, next_btn, flip_btn


def _log_window(
    total_lines: int,
    current_line: int,
    item_height: int,
    top_y: int,
) -> tuple[int, int]:
    """
    Which slice of move-list lines is visible.

    Keeps the current move's line in the window, with one line of context
    below it, so navigation never scrolls out of view.

    Parameters
    ----------
    total_lines : int
        Full-move lines in the log.
    current_line : int
        The line holding the displayed half-move.
    item_height : int
        Pixel height of one line.
    top_y : int
        Where the list starts; lower when the variation strip is shown.

    Returns
    -------
    tuple of int
        `(start_line, max_lines)`.
    """
    view_height = config.MOVE_LOG_PANEL_HEIGHT - top_y - REVIEW_LOG_RESERVED_BOTTOM
    max_lines = max(1, view_height // item_height)
    if total_lines <= max_lines:
        return 0, max_lines
    start = min(max(0, current_line - max_lines + 2), total_lines - max_lines)
    return start, max_lines


def get_variation_back_rect() -> pg.Rect:
    """
    Rect of the "Back to game" strip, shown above the move list while a
    variation is open. Clicking it abandons the variation.
    """
    return pg.Rect(
        panel_x() + ui.PANEL_PAD, REVIEW_LOG_TOP,
        config.MOVE_LOG_PANEL_WIDTH - 2 * ui.PANEL_PAD, VARIATION_BAR_HEIGHT - 8
    )


def _rows_geometry(
    moves_count: int,
    first_global: int,
    selected: int,
    item_height: int,
    top_y: int,
) -> tuple[int, int, int, int]:
    """
    Scroll math shared by the row drawing and the click hit-testing.

    Rows group into full-move lines by *global* half-move index, so a
    variation starting on Black's move still lines up under its move number
    with the White cell blank.

    Parameters
    ----------
    moves_count : int
        Half-moves in the displayed list.
    first_global : int
        Global index of the list's first move: 0 for the mainline, the branch
        point for a variation.
    selected : int
        List-local index of the highlighted move, or -1.
    item_height : int
        Pixel height of one line.
    top_y : int
        Where the list starts on screen.

    Returns
    -------
    tuple of int
        `(first_line, total_lines, start_offset, max_lines)`.
    """
    first_line = first_global // 2
    last_global = first_global + max(moves_count, 1) - 1
    total_lines = last_global // 2 - first_line + 1 if moves_count else 0
    selected_line = (first_global + max(selected, 0)) // 2 - first_line
    start_offset, max_lines = _log_window(total_lines, selected_line, item_height, top_y)
    return first_line, total_lines, start_offset, max_lines


def _draw_move_rows(
    screen: pg.Surface,
    moves: list[board.Move],
    tags: list[str | None],
    selected: int,
    font: pg.font.Font,
    top_y: int,
    first_global: int,
    hovered: int | None = None,
) -> None:
    """
    Draw tagged moves as numbered full-move rows.

    Serves the mainline and a variation alike; they differ only in the global
    half-move index the list starts at.

    Parameters
    ----------
    screen : pygame.Surface
    moves : list of board.Move
        The half-moves, in order.
    tags : list of str or None
        Quality tag per move; None while its analysis is pending.
    selected : int
        List-local index to highlight, or -1.
    font : pygame.font.Font
    top_y : int
        Where the list starts on screen.
    first_global : int
        Global index of `moves[0]`; 0 for the mainline.
    hovered : int, optional
        List-local index under the mouse, shaded as clickable.
    """
    x = panel_x()
    num_x, white_x, black_x = ui.log_columns(x)
    cell_width = black_x - white_x - 6
    item_height = font.get_height() + REVIEW_LOG_LINE_SPACING
    first_line, total_lines, start_offset, max_lines = _rows_geometry(
        len(moves), first_global, selected, item_height, top_y
    )

    text_y = top_y
    for line_offset in range(start_offset, min(start_offset + max_lines, total_lines)):
        line = first_line + line_offset
        row_color = config.THEME['panel_row'] if line % 2 == 0 else config.THEME['panel_bg']
        pg.draw.rect(
            screen, row_color,
            pg.Rect(x, text_y, config.MOVE_LOG_PANEL_WIDTH, item_height)
        )
        text_offset_y = text_y + REVIEW_LOG_LINE_SPACING // 2

        num_surf = font.render(f'{line + 1}.', True, config.THEME['text_muted'])
        screen.blit(num_surf, (num_x, text_offset_y))

        for half, cell_x in ((0, white_x), (1, black_x)):
            index = line * 2 + half - first_global
            if not 0 <= index < len(moves):
                continue  # e.g. a variation starting on Black's move

            is_selected = index == selected
            if is_selected or index == hovered:
                select_rect = pg.Rect(cell_x - 8, text_y + 2, cell_width, item_height - 4)
                cell_color = config.THEME['panel_select' if is_selected else 'button']
                pg.draw.rect(screen, cell_color, select_rect, border_radius=5)

            text_x = cell_x
            tag = tags[index] if index < len(tags) else None
            if tag is not None and tag in config.EVAL_ICONS_LOG:
                icon = config.EVAL_ICONS_LOG[tag]
                icon_y = text_y + (item_height - icon.get_height()) // 2
                screen.blit(icon, (text_x, icon_y))
                text_x += config.EVAL_ICON_LOG_SIZE + _ICON_TEXT_GAP

            color = config.THEME['text'] if is_selected else config.THEME['text_dim']
            move_surf = font.render(moves[index].get_chess_notation(), True, color)
            screen.blit(move_surf, (text_x, text_offset_y))

        text_y += item_height


def draw_review_panel(
    screen: pg.Surface,
    moves: list[board.Move],
    game_analysis: analysis.GameAnalysis,
    cursor: int,
    font: pg.font.Font,
    variation: Variation | None = None,
) -> None:
    """
    Draw the review panel: header, tagged move list, nav buttons.

    While a variation is open the panel shows its moves and its own analysis
    below a "Back to game" strip, in place of the mainline list.

    Parameters
    ----------
    screen : pygame.Surface
    moves : list of board.Move
        Every move of the reviewed game.
    game_analysis : analysis.GameAnalysis
        Supplies tags, progress and accuracy.
    cursor : int
        Mainline moves currently on the board; half-move `cursor - 1` is
        highlighted.
    font : pygame.font.Font
    variation : Variation, optional
        The variation being explored, if any.
    """
    x = panel_x()
    panel_rect = pg.Rect(x, 0, config.MOVE_LOG_PANEL_WIDTH, config.MOVE_LOG_PANEL_HEIGHT)
    pg.draw.rect(screen, config.THEME['panel_bg'], panel_rect)

    # Header: analysis progress, or the final accuracies. A variation
    # reports its own analyser.
    title_surf = config.font(20, bold=True).render('Game Review', True, config.THEME['text'])
    screen.blit(title_surf, (x + ui.PANEL_PAD, 12))
    active_analysis = variation[2] if variation is not None else game_analysis
    if not active_analysis.done:
        status = (
            f'Analyzing... {active_analysis.analysed_positions}'
            f'/{active_analysis.total_positions}'
        )
    elif variation is None:
        white_acc = game_analysis.accuracy(white=True)
        black_acc = game_analysis.accuracy(white=False)
        status = (
            f'Accuracy  W {white_acc:.1f}  ·  B {black_acc:.1f}'
            if white_acc is not None and black_acc is not None else ''
        )
    else:
        status = 'Exploring a variation'
    if status:
        status_surf = font.render(status, True, config.THEME['text_muted'])
        screen.blit(status_surf, (x + ui.PANEL_PAD, 42))

    mouse_pos = pg.mouse.get_pos()
    hovered = (
        get_review_log_click_index(mouse_pos, len(moves), cursor, font, variation)
        if mouse_pos[0] >= x else None
    )
    if variation is None:
        _draw_move_rows(
            screen, moves, game_analysis.tags, cursor - 1, font, REVIEW_LOG_TOP, 0, hovered
        )
        can_step_back, can_step_forward = cursor > 0, cursor < len(moves)
    else:
        base, var_moves, var_worker, var_cursor = variation
        ui.draw_button(screen, get_variation_back_rect(), 'Back to game', font,
                       mouse_pos, radius=6, icon='back')
        _draw_move_rows(
            screen, var_moves, var_worker.tags, var_cursor - 1, font,
            REVIEW_LOG_TOP + VARIATION_BAR_HEIGHT, base, hovered
        )
        # Stepping back off a variation's first move returns to the game
        can_step_back, can_step_forward = True, var_cursor < len(var_moves)

    # Nav buttons
    exit_btn, prev_btn, next_btn, flip_btn = get_review_button_rects()
    for btn, label, icon, enabled in (
        (exit_btn, 'Exit Review', 'back', True),
        (prev_btn, None, 'prev', can_step_back),
        (next_btn, None, 'next', can_step_forward),
        (flip_btn, 'Flip Board', 'flip', True),
    ):
        ui.draw_button(screen, btn, label, font, mouse_pos, radius=6, icon=icon,
                       enabled=enabled)


def get_review_log_click_index(
    location: tuple[int, int],
    total_moves: int,
    cursor: int,
    font: pg.font.Font,
    variation: Variation | None = None,
) -> int | None:
    """
    Map a click in the review move list to a half-move index.

    Shares `draw_review_panel`'s layout math, so a click on a rendered move
    always resolves to that move. With a variation open the index is
    variation-local.

    Parameters
    ----------
    location : tuple of int
        Click position in pixels.
    total_moves : int
        Half-moves in the mainline.
    cursor : int
        Mainline moves applied; drives the scroll.
    font : pygame.font.Font
        Determines the line height.
    variation : Variation, optional
        Must match the drawing call.

    Returns
    -------
    int or None
        Index in the *displayed* list, or None for a click outside it.
    """
    if variation is None:
        top_y, first_global, count, selected = REVIEW_LOG_TOP, 0, total_moves, cursor - 1
    else:
        base, var_moves, _, var_cursor = variation
        top_y = REVIEW_LOG_TOP + VARIATION_BAR_HEIGHT
        first_global, count, selected = base, len(var_moves), var_cursor - 1

    y_offset = location[1] - top_y
    if y_offset < 0 or count == 0:
        return None

    item_height = font.get_height() + REVIEW_LOG_LINE_SPACING
    first_line, total_lines, start_offset, max_lines = _rows_geometry(
        count, first_global, selected, item_height, top_y
    )

    line_offset = start_offset + y_offset // item_height
    if line_offset >= min(start_offset + max_lines, total_lines):
        return None

    half = 0 if location[0] < ui.log_columns(panel_x())[2] - 8 else 1
    index = (first_line + line_offset) * 2 + half - first_global
    return index if 0 <= index < count else None


def draw_eval_bar(
    screen: pg.Surface,
    white_share: float,
    eval_text: str,
    board_flipped: bool,
    font: pg.font.Font,
) -> None:
    """
    Draw the evaluation bar in the gutter left of the board.

    White's and Black's sections are sized by the win percentage, with
    White's always on the side of the board White sits on, so flipping the
    board flips the bar.

    Parameters
    ----------
    screen : pygame.Surface
    white_share : float
        White's expected-points share, 0.0-1.0. Callers may smooth this
        between frames for a glide.
    eval_text : str
        The label, e.g. '+1.3' or 'M5'.
    board_flipped : bool
    font : pygame.font.Font
    """
    # Gutter, then the bar inside it
    gutter = pg.Rect(0, 0, config.BOARD_LEFT, config.HEIGHT)
    pg.draw.rect(screen, config.THEME['panel_bg'], gutter)

    margin = 6
    bar = pg.Rect(margin, config.BOARD_TOP, config.BOARD_LEFT - 2 * margin, config.BOARD_HEIGHT)
    share = min(1.0, max(0.0, white_share))
    white_height = round(bar.height * share)

    pg.draw.rect(screen, _BAR_BLACK, bar)
    white_at_bottom = not board_flipped
    if white_at_bottom:
        white_rect = pg.Rect(bar.x, bar.bottom - white_height, bar.width, white_height)
    else:
        white_rect = pg.Rect(bar.x, bar.y, bar.width, white_height)
    pg.draw.rect(screen, _BAR_WHITE, white_rect)
    pg.draw.rect(screen, config.THEME['border'], bar, 1)

    # The label sits at the leader's end, coloured to contrast with it
    white_leads = share >= 0.5
    text_color = _BAR_BLACK if white_leads else _BAR_WHITE
    label = font.render(eval_text, True, text_color)
    at_bottom = white_leads == white_at_bottom
    label_y = bar.bottom - label.get_height() - 3 if at_bottom else bar.y + 3
    screen.blit(label, label.get_rect(centerx=bar.centerx, y=label_y))


def draw_move_badge(
    screen: pg.Surface,
    move: board.Move,
    tag: str,
    board_flipped: bool,
) -> None:
    """
    Badge the destination square of the displayed move, top-right corner.

    Parameters
    ----------
    screen : pygame.Surface
    move : board.Move
        The move on display.
    tag : str
        An `engine.analysis` tag constant.
    board_flipped : bool
    """
    icon = config.EVAL_ICONS_BOARD.get(tag)
    if icon is None:
        return
    x, y = graphics.board_to_screen(move.end_row, move.end_col, board_flipped)
    size = config.EVAL_ICON_BOARD_SIZE
    screen.blit(icon, (x + config.SQ_SIZE - size - 1, y + 1))


def draw_best_move_arrow(
    screen: pg.Surface,
    move_tuple: tuple[int, int, int, int, int],
    board_flipped: bool,
) -> None:
    """Draw a translucent arrow along the engine's preferred move."""
    start_row, start_col, end_row, end_col, _ = move_tuple
    half = config.SQ_SIZE // 2
    sx, sy = graphics.board_to_screen(start_row, start_col, board_flipped)
    ex, ey = graphics.board_to_screen(end_row, end_col, board_flipped)
    start = pg.math.Vector2(sx + half, sy + half)
    end = pg.math.Vector2(ex + half, ey + half)
    direction = end - start
    if direction.length() == 0:
        return
    direction = direction.normalize()

    # A transparent overlay, so the arrow blends over the pieces
    overlay = pg.Surface(screen.get_size(), pg.SRCALPHA)
    arrow_color = (110, 175, 90, 160)

    head_length = config.SQ_SIZE * 0.45
    head_width = config.SQ_SIZE * 0.42
    shaft_width = config.SQ_SIZE // 6
    base = end - direction * head_length  # where the shaft meets the head

    normal = pg.math.Vector2(-direction.y, direction.x)
    shaft = [
        start + normal * (shaft_width / 2),
        base + normal * (shaft_width / 2),
        base - normal * (shaft_width / 2),
        start - normal * (shaft_width / 2),
    ]
    head = [end, base + normal * (head_width / 2), base - normal * (head_width / 2)]
    pg.draw.polygon(overlay, arrow_color, [(p.x, p.y) for p in shaft])
    pg.draw.polygon(overlay, arrow_color, [(p.x, p.y) for p in head])
    screen.blit(overlay, (0, 0))


def draw_review_bars(screen: pg.Surface, gs: board.GameState, font: pg.font.Font,
                     board_flipped: bool) -> None:
    """
    Draw the review's player bars.

    There are no players or clocks here, so the bars only label the colours
    and mark whose turn the displayed position is.
    """
    bottom_color = 'b' if board_flipped else 'w'
    top_color = 'w' if board_flipped else 'b'
    top_rect = pg.Rect(config.BOARD_LEFT, 0, config.BOARD_WIDTH, config.PLAYER_BAR_HEIGHT)
    bottom_rect = pg.Rect(
        config.BOARD_LEFT, config.BOARD_TOP + config.BOARD_HEIGHT,
        config.BOARD_WIDTH, config.PLAYER_BAR_HEIGHT
    )

    finished = gs.is_checkmate or gs.is_stalemate
    for rect, color in ((top_rect, top_color), (bottom_rect, bottom_color)):
        is_active = gs.friendly_color == color and not finished
        bar_color = config.THEME['bar_active'] if is_active else config.THEME['bar_bg']
        pg.draw.rect(screen, bar_color, rect)

        swatch = ui.draw_color_swatch(screen, rect, color)

        name = 'White' if color == 'w' else 'Black'
        name_surf = font.render(name, True, config.THEME['text'] if is_active else config.THEME['text_dim'])
        screen.blit(name_surf, (swatch.right + 10, rect.centery - name_surf.get_height() // 2))

        if is_active:
            status_surf = font.render('to move', True, config.THEME['accent'])
            screen.blit(status_surf, (rect.right - status_surf.get_width() - 12,
                                      rect.centery - status_surf.get_height() // 2))


# ----------------------------------------------------------------------
# FEN / PGN import screen
# ----------------------------------------------------------------------
def get_import_button_rects() -> tuple[pg.Rect, pg.Rect, pg.Rect, pg.Rect]:
    """Rects for the import buttons: (back, paste, clear, analyze)."""
    back_btn = ui.get_back_button_rect()
    box = get_import_text_box()
    # One row under the box: the edit actions left, the primary action right
    top, height = box.bottom + 14, 44
    paste_btn = pg.Rect(box.x, top, 120, height)
    clear_btn = pg.Rect(box.x + 132, top, 120, height)
    analyze_btn = pg.Rect(box.right - 200, top, 200, height)
    return back_btn, paste_btn, clear_btn, analyze_btn


def get_import_text_box() -> pg.Rect:
    """Rect of the FEN/PGN text area."""
    return pg.Rect(60, 200, config.WIDTH - 120, 290)


def draw_import_menu(
    screen: pg.Surface,
    title_font: pg.font.Font,
    font: pg.font.Font,
    text: str,
    error: str | None,
    mouse_pos: tuple[int, int],
) -> None:
    """
    Draw the Game Analysis import screen, where a FEN or PGN is pasted.

    Parameters
    ----------
    screen : pygame.Surface
    title_font, font : pygame.font.Font
    text : str
        The input buffer.
    error : str or None
        A parse failure to show under the box.
    mouse_pos : tuple of int
        For hover feedback.
    """
    screen.fill(config.THEME['panel_bg'])

    # Title and subtitle sit where the time-control menu puts its own
    title_surf = title_font.render('Game Analysis', True, config.THEME['text'])
    screen.blit(title_surf, title_surf.get_rect(center=(config.WIDTH // 2, 110)))
    subtitle = font.render(
        'Paste a FEN or a PGN, then hit Analyze', True, config.THEME['text_muted']
    )
    screen.blit(subtitle, subtitle.get_rect(center=(config.WIDTH // 2, 165)))

    # Shows the tail of the buffer; a long PGN will not fit whole
    box = get_import_text_box()
    pg.draw.rect(screen, config.THEME['bar_bg'], box, border_radius=6)
    pg.draw.rect(screen, config.THEME['border'], box, 1, border_radius=6)

    lines = _wrap_text(text, font, box.width - 20)
    line_height = font.get_height() + 2
    max_lines = (box.height - 16) // line_height
    visible = lines[-max_lines:] if len(lines) > max_lines else lines
    for i, line in enumerate(visible):
        line_surf = font.render(line, True, config.THEME['text'])
        screen.blit(line_surf, (box.x + 10, box.y + 8 + i * line_height))
    if not text:
        hint = font.render(
            'Type here, or use Paste (Cmd/Ctrl+V works too)', True, config.THEME['text_muted']
        )
        screen.blit(hint, (box.x + 10, box.y + 8))

    # Blinking caret after the last character. _wrap_text drops trailing
    # spaces, so they are measured back in.
    if pg.time.get_ticks() // 530 % 2 == 0:
        last = visible[-1]
        trailing = len(text) - len(text.rstrip(' ')) if not text.endswith('\n') else 0
        caret_x = box.x + 10 + font.size(last)[0] + font.size(' ' * trailing)[0]
        caret_y = box.y + 8 + (len(visible) - 1) * line_height
        pg.draw.line(screen, config.THEME['text'], (caret_x, caret_y),
                     (caret_x, caret_y + font.get_height() - 1), 2)

    back_btn, paste_btn, clear_btn, analyze_btn = get_import_button_rects()
    for btn, label, accent, icon in (
        (back_btn, 'Back', False, 'back'),
        (paste_btn, 'Paste', False, None),
        (clear_btn, 'Clear', False, None),
        (analyze_btn, 'Analyze', True, 'review'),
    ):
        ui.draw_button(screen, btn, label, font, mouse_pos, accent=accent, border=True, icon=icon)

    if error:
        error_surf = font.render(error, True, config.THEME['danger'])
        screen.blit(error_surf, error_surf.get_rect(
            centerx=config.WIDTH // 2, top=analyze_btn.bottom + 16
        ))


def _wrap_text(text: str, font: pg.font.Font, max_width: int) -> list[str]:
    """
    Wrap text to `max_width` pixels in `font`, honouring existing newlines.
    """
    lines: list[str] = []
    for raw_line in text.split('\n'):
        current = ''
        for word in raw_line.split(' '):
            candidate = f'{current} {word}'.strip()
            if current and font.size(candidate)[0] > max_width:
                lines.append(current)
                current = word
            else:
                current = candidate
        lines.append(current)
    return lines


def get_clipboard_text() -> str:
    """
    Clipboard text, or '' when there is none readable.

    Tries pygame-ce's scrap API, then falls back to macOS `pbpaste`, so paste
    works even where SDL's clipboard support is not available.
    """
    try:
        text = pg.scrap.get_text()
        if text:
            return text
    except Exception:  # scrap fails in many backend-specific ways
        pass
    if sys.platform == 'darwin':
        try:
            result = subprocess.run(['pbpaste'], capture_output=True, text=True,
                                    timeout=2, check=False)
            return result.stdout
        except (OSError, subprocess.TimeoutExpired):
            return ''
    return ''
