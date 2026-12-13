"""
Everything drawn that is not the board itself: the menus, the player bars,
the move log, the control buttons, the promotion menu, and endgame badges.
"""
import functools

import pygame as pg
import config
from engine.board import BP, EMPTY, GameState, INT_TO_CODE, Move
from gui import graphics

# Shared by draw_move_log and get_move_log_click_index, so rendering and click
# hit-testing cannot drift apart
LOG_TOP_PADDING = 12
LOG_LINE_SPACING = 10
PANEL_PAD = 12
BUTTON_HEIGHT = 38
BUTTON_GAP = 8
RESULT_CARD_HEIGHT = 56
# Space reserved for the control buttons. Once the game ends, "Review Game"
# and the result card join them.
LOG_RESERVED_BOTTOM = 3 * (BUTTON_HEIGHT + BUTTON_GAP) + PANEL_PAD + 24
LOG_RESERVED_BOTTOM_REVIEW = (LOG_RESERVED_BOTTOM + BUTTON_HEIGHT + BUTTON_GAP
                              + RESULT_CARD_HEIGHT + BUTTON_GAP)


def _log_reserved_bottom(show_review: bool) -> int:
    """Pick the button-area height for the current game phase."""
    return LOG_RESERVED_BOTTOM_REVIEW if show_review else LOG_RESERVED_BOTTOM


def log_columns(panel_left: int) -> tuple[int, int, int]:
    """X of the move-number, White and Black columns in a move-log panel."""
    white_x = panel_left + 56
    return panel_left + PANEL_PAD + 4, white_x, white_x + (panel_left + config.MOVE_LOG_PANEL_WIDTH - white_x) // 2

# Standard point values, not the engine's centipawns: only for the "+N" badge
POINT_VALUES: dict[str, int] = {'Q': 9, 'R': 5, 'B': 3, 'N': 3, 'P': 1}
STARTING_PIECE_COUNTS: dict[str, int] = {'P': 8, 'N': 2, 'B': 2, 'R': 2, 'Q': 1}

CLOCK_LOW_SECONDS = 20  # below this the ticking clock turns red

# Returned instead of a mode name when the player clicks Back, so the caller
# can tell "previous menu" from "quit" (None)
BACK_SENTINEL = '__back__'


def draw_button(
    screen: pg.Surface,
    rect: pg.Rect,
    label: str | None,
    font: pg.font.Font,
    mouse_pos: tuple[int, int] | None = None,
    accent: bool = False,
    border: bool = False,
    radius: int = 8,
    icon: str | None = None,
    enabled: bool = True,
) -> None:
    """
    Draw one themed rounded button, the shared style of every screen.

    Parameters
    ----------
    screen : pygame.Surface
    rect : pg.Rect
        The button's bounds.
    label : str or None
        Centered text; None draws only the chrome, for callers that render
        their own content.
    font : pygame.font.Font
    mouse_pos : tuple of int, optional
        When given, the button lightens on hover and darkens while pressed.
    accent : bool, optional
        The green call-to-action style.
    border : bool, optional
        Outline the button; the menus do, the in-game panel does not.
    radius : int, optional
        Corner radius: 8 in menus, 5 in the panel.
    icon : str, optional
        A `draw_icon` name, drawn left of the label, or centered without one.
    enabled : bool, optional
        False draws a recessed button with muted text and no hover, for an
        action that would do nothing right now.
    """
    hovered = enabled and mouse_pos is not None and rect.collidepoint(mouse_pos)
    pressed = hovered and pg.mouse.get_pressed()[0]
    if not enabled:
        color = config.THEME['panel_row']
    elif accent:
        color = config.THEME['accent_press' if pressed else 'accent_hover' if hovered else 'accent']
    else:
        color = config.THEME['button_press' if pressed else 'button_hover' if hovered else 'button']
    pg.draw.rect(screen, color, rect, border_radius=radius)
    if border:
        pg.draw.rect(screen, config.THEME['border'], rect, 1, border_radius=radius)
    text_color = config.THEME['text'] if enabled else config.THEME['text_muted']
    label_surf = font.render(label, True, text_color) if label is not None else None
    if icon is None:
        if label_surf is not None:
            screen.blit(label_surf, label_surf.get_rect(center=rect.center))
        return
    size = 18
    if label_surf is None:
        draw_icon(screen, icon, rect.center, size, text_color)
        return
    total = size + 8 + label_surf.get_width()
    left = rect.centerx - total // 2
    draw_icon(screen, icon, (left + size // 2, rect.centery), size, text_color)
    screen.blit(label_surf, label_surf.get_rect(midleft=(left + size + 8, rect.centery)))


# Button icons: white-stroked SVGs, tinted per color at draw time
ICON_NAMES: tuple[str, ...] = ('back', 'prev', 'next', 'flip', 'restart', 'review', 'close')
ICONS_DIR = graphics.PROJECT_ROOT / 'assets' / 'icons'


@functools.cache
def _icon_surface(name: str, size: int, rgba: tuple[int, int, int, int]) -> pg.Surface:
    """`name`'s icon rasterized at `size` px and tinted to `rgba`, built once."""
    surface = pg.image.load_sized_svg(ICONS_DIR / f'{name}.svg', (size, size))
    surface.fill(rgba, special_flags=pg.BLEND_RGBA_MULT)
    return surface


def draw_icon(screen: pg.Surface, name: str, center: tuple[int, int], size: int,
              color: pg.Color) -> None:
    """Draw one of `ICON_NAMES` centered on `center`, `size` px square."""
    icon = _icon_surface(name, size, (color.r, color.g, color.b, color.a))
    screen.blit(icon, icon.get_rect(center=center))


def compute_captured_material(board: list[list[int]]) -> tuple[dict[str, list[str]], int]:
    """
    What each side has captured, and who leads on points.

    A piece is missing from one colour's set exactly when the other captured
    it, so counting the board avoids keeping a capture log. Promotions can
    push a count above its starting value; that is clamped at zero, which
    reads as a harmless approximation rather than a phantom capture.

    Returns
    -------
    tuple
        `(captured, material_diff)`. `captured` maps 'w'/'b' to the opponent
        piece letters that colour took, most valuable first; `material_diff`
        is White's points minus Black's.
    """
    on_board = {'w': dict.fromkeys(STARTING_PIECE_COUNTS, 0), 'b': dict.fromkeys(STARTING_PIECE_COUNTS, 0)}
    for row in board:
        for piece in row:
            if piece == EMPTY:
                continue
            # counts are keyed by the two-char code letters
            code = INT_TO_CODE[piece]
            color, kind = code[0], code[1]
            if kind in on_board[color]:
                on_board[color][kind] += 1

    captured: dict[str, list[str]] = {'w': [], 'b': []}
    for kind, start_count in STARTING_PIECE_COUNTS.items():
        captured['w'].extend([kind] * max(0, start_count - on_board['b'][kind]))
        captured['b'].extend([kind] * max(0, start_count - on_board['w'][kind]))

    for color_captures in captured.values():
        color_captures.sort(key=lambda k: POINT_VALUES[k], reverse=True)

    white_points = sum(POINT_VALUES[k] for k in captured['w'])
    black_points = sum(POINT_VALUES[k] for k in captured['b'])
    return captured, white_points - black_points


def game_result(gs: GameState, forced_result: str | None = None) -> tuple[str, str] | None:
    """
    The score and its reason once the game has ended, else None.

    Parameters
    ----------
    gs : GameState
        Its terminal flags must be current.
    forced_result : str, optional
        '1-0' or '0-1' for a game lost on time.

    Returns
    -------
    tuple of str or None
        `(score, reason)`, e.g. `('0-1', 'Black wins by checkmate')`.
    """
    if forced_result is not None:
        winner = 'White' if forced_result == '1-0' else 'Black'
        return forced_result, f'{winner} wins on time'
    if gs.is_checkmate:
        if gs.white_to_move:
            return '0-1', 'Black wins by checkmate'
        return '1-0', 'White wins by checkmate'
    if gs.is_stalemate:
        # movegen folds the 50-move rule and threefold into is_stalemate
        if gs.halfmove_clock >= 100:
            reason = 'Draw by the 50-move rule'
        elif gs.zobrist_history.count(gs.zobrist_key) >= 3:
            reason = 'Draw by threefold repetition'
        else:
            reason = 'Draw by stalemate'
        return '½-½', reason
    return None


def format_clock(seconds: float) -> str:
    """Seconds -> "M:SS", never negative."""
    total_seconds = max(0, int(seconds))
    minutes, secs = divmod(total_seconds, 60)
    return f"{minutes}:{secs:02d}"


def get_control_button_rects(
    show_review: bool = False,
) -> tuple[pg.Rect, pg.Rect, pg.Rect, pg.Rect, pg.Rect, pg.Rect]:
    """
    Bounding rects for the panel's control buttons.

    Parameters
    ----------
    show_review : bool, optional
        Once the game has ended, "Review Game" appears and the rest shift up.
        While it is running, the review rect sits off-screen so it can never
        be clicked.

    Returns
    -------
    tuple
        (menu, review, prev, next, restart, flip).
    """
    left = config.BOARD_WIDTH + PANEL_PAD
    width = config.MOVE_LOG_PANEL_WIDTH - 2 * PANEL_PAD
    half = (width - BUTTON_GAP) // 2
    step = BUTTON_HEIGHT + BUTTON_GAP

    def row(n: int) -> int:
        """Top of the n-th button row counted up from the bottom (0 = lowest)."""
        return config.HEIGHT - PANEL_PAD - BUTTON_HEIGHT - n * step

    prev_btn = pg.Rect(left, row(1), half, BUTTON_HEIGHT)
    next_btn = pg.Rect(left + half + BUTTON_GAP, row(1), half, BUTTON_HEIGHT)
    restart_btn = pg.Rect(left, row(0), half, BUTTON_HEIGHT)
    flip_btn = pg.Rect(left + half + BUTTON_GAP, row(0), half, BUTTON_HEIGHT)
    if show_review:
        review_btn = pg.Rect(left, row(2), width, BUTTON_HEIGHT)
        menu_btn = pg.Rect(left, row(3), width, BUTTON_HEIGHT)
    else:
        review_btn = pg.Rect(-100, -100, 0, 0)  # hidden: never drawn or hit
        menu_btn = pg.Rect(left, row(2), width, BUTTON_HEIGHT)

    return menu_btn, review_btn, prev_btn, next_btn, restart_btn, flip_btn


# Space between the play buttons and Game Analysis, so the tools read as a
# separate section
MENU_SECTION_GAP = 34


def get_menu_button_rects() -> tuple[pg.Rect, pg.Rect, pg.Rect]:
    """
    Rects for the main menu buttons: (vs_ai, two_players, analysis).

    The two play buttons form one group; Game Analysis sits a section gap
    below them, with a divider between.
    """
    btn_width, btn_height, gap = 320, 56, 16
    center_x = config.WIDTH // 2
    first_y = config.HEIGHT // 2 - btn_height - gap // 2 + 10

    vs_ai_btn = pg.Rect(0, 0, btn_width, btn_height)
    vs_ai_btn.center = (center_x, first_y)

    two_players_btn = pg.Rect(0, 0, btn_width, btn_height)
    two_players_btn.center = (center_x, first_y + btn_height + gap)

    analysis_btn = pg.Rect(0, 0, btn_width, btn_height)
    analysis_btn.center = (center_x, first_y + 2 * (btn_height + gap) + MENU_SECTION_GAP)

    return vs_ai_btn, two_players_btn, analysis_btn


def get_piece_set_button_rect() -> pg.Rect:
    """Rect for the piece-set selector, centered near the menu's bottom."""
    rect = pg.Rect(0, 0, 260, 46)
    rect.centerx = config.WIDTH // 2
    rect.bottom = config.HEIGHT - 24
    return rect


# Fixed rather than vertically centered, so the list always clears the header
TIME_CONTROL_LIST_TOP = 220


def get_time_control_button_rects() -> list[tuple[pg.Rect, str]]:
    """
    Rects for the time-control menu.

    Returns
    -------
    list of tuple
        One `(rect, mode_name)` per entry in `config.GAME_MODES`, in order.
    """
    btn_width, btn_height, gap = 320, 52, 12
    center_x = config.WIDTH // 2
    modes = list(config.GAME_MODES.keys())

    rects = []
    for i, mode in enumerate(modes):
        rect = pg.Rect(0, 0, btn_width, btn_height)
        rect.top = TIME_CONTROL_LIST_TOP + i * (btn_height + gap)
        rect.centerx = center_x
        rects.append((rect, mode))
    return rects


def get_back_button_rect() -> pg.Rect:
    """Rect for the Back button, anchored top-left."""
    return pg.Rect(20, 20, 104, 38)


def draw_time_control_menu(
    screen: pg.Surface,
    title_font: pg.font.Font,
    button_font: pg.font.Font,
    mouse_pos: tuple[int, int]
) -> None:
    """Draw the menu where the player picks a time control, or no clock."""
    screen.fill(config.THEME['panel_bg'])

    draw_button(screen, get_back_button_rect(), 'Back', button_font, mouse_pos, border=True, icon='back')

    title_surf = title_font.render('PyCheckmate', True, config.THEME['text'])
    screen.blit(title_surf, title_surf.get_rect(center=(config.WIDTH // 2, 110)))

    subtitle_surf = button_font.render('Choose a time control', True, config.THEME['text_muted'])
    screen.blit(subtitle_surf, subtitle_surf.get_rect(center=(config.WIDTH // 2, 165)))

    for rect, mode in get_time_control_button_rects():
        initial_seconds, increment = config.GAME_MODES[mode]
        label = mode if initial_seconds is None else f"{mode} ({initial_seconds // 60}+{increment})"
        draw_button(screen, rect, label, button_font, mouse_pos, border=True)


def draw_main_menu(
    screen: pg.Surface,
    title_font: pg.font.Font,
    button_font: pg.font.Font,
    mouse_pos: tuple[int, int],
    show_piece_sets: bool = True,
) -> None:
    """
    Draw the start menu: opponent choice, analysis, and the piece set.

    `show_piece_sets` is False when only one set is installed, since the
    selector would then cycle to the same set.
    """
    screen.fill(config.THEME['panel_bg'])

    # Title and subtitle
    title_surf = title_font.render('PyCheckmate', True, config.THEME['text'])
    screen.blit(title_surf, title_surf.get_rect(center=(config.WIDTH // 2, config.HEIGHT // 3 - 50)))

    subtitle_surf = button_font.render('Choose your opponent', True, config.THEME['text_muted'])
    screen.blit(subtitle_surf, subtitle_surf.get_rect(center=(config.WIDTH // 2, config.HEIGHT // 3 + 6)))

    vs_ai_btn, two_players_btn, analysis_btn = get_menu_button_rects()

    # Divider between the play buttons and the analysis tool
    divider_y = (two_players_btn.bottom + analysis_btn.top) // 2
    pg.draw.line(
        screen, config.THEME['border'],
        (analysis_btn.left, divider_y), (analysis_btn.right, divider_y)
    )

    buttons = (
        (vs_ai_btn, 'Play vs Computer'),
        (two_players_btn, 'Two Players'),
        (analysis_btn, 'Game Analysis'),
    )
    for rect, label in buttons:
        draw_button(screen, rect, label, button_font, mouse_pos, accent=rect is vs_ai_btn, border=True)

    # Piece-set selector: cycles the sets under pieces/, with a knight preview
    if not show_piece_sets:
        return
    piece_btn = get_piece_set_button_rect()
    draw_button(screen, piece_btn, None, button_font, mouse_pos, border=True)

    label_surf = button_font.render(
        f'Pieces: {config.PIECE_SET.capitalize()}', True, config.THEME['text']
    )
    knight = config.IMAGES.get('wN')
    if knight is not None:
        preview = pg.transform.smoothscale(knight, (32, 32))
        total_width = preview.get_width() + 8 + label_surf.get_width()
        preview_x = piece_btn.centerx - total_width // 2
        screen.blit(preview, (preview_x, piece_btn.centery - preview.get_height() // 2))
        screen.blit(label_surf, (preview_x + preview.get_width() + 8,
                                 piece_btn.centery - label_surf.get_height() // 2))
    else:
        screen.blit(label_surf, label_surf.get_rect(center=piece_btn.center))


def draw_player_bars(
    screen: pg.Surface,
    gs: GameState,
    font: pg.font.Font,
    board_flipped: bool,
    vs_ai: bool,
    ai_thinking: bool,
    clocks: dict[str, float] | None = None
) -> None:
    """
    Draw the player bars framing the board.

    Player 1 is always the bottom bar and always plays the colour shown at the
    bottom of the board. Each bar carries that player's captured material, a
    "+N" badge for whoever leads, and either a clock or a "to move" status.

    Parameters
    ----------
    screen : pygame.Surface
    gs : GameState
        For the turn indicator and the material count.
    font : pygame.font.Font
    board_flipped : bool
    vs_ai : bool
        Labels the top bar "Computer".
    ai_thinking : bool
        Shows a "thinking..." status.
    clocks : dict of str to float, optional
        Remaining seconds by 'w'/'b'; None when untimed.
    """
    player_one_color = 'b' if board_flipped else 'w'
    player_two_color = 'w' if board_flipped else 'b'

    top_rect = pg.Rect(0, 0, config.BOARD_WIDTH, config.PLAYER_BAR_HEIGHT)
    bottom_rect = pg.Rect(0, config.BOARD_TOP + config.BOARD_HEIGHT, config.BOARD_WIDTH, config.PLAYER_BAR_HEIGHT)

    bars = (
        (top_rect, 'Computer' if vs_ai else 'Player 2', player_two_color),
        (bottom_rect, 'Player 1', player_one_color),
    )

    captured, material_diff = compute_captured_material(gs.board)
    # After mate or a draw nobody is "to move". A flag still marks the loser,
    # whose clock stays lit at 0:00.
    finished = gs.is_checkmate or gs.is_stalemate

    for rect, name, color in bars:
        is_active = gs.friendly_color == color and not finished
        bar_color = config.THEME['bar_active'] if is_active else config.THEME['bar_bg']
        pg.draw.rect(screen, bar_color, rect)

        # Which colour this player commands
        swatch = draw_color_swatch(screen, rect, color)

        name_surf = font.render(name, True, config.THEME['text'] if is_active else config.THEME['text_dim'])
        screen.blit(name_surf, (swatch.right + 10, rect.centery - name_surf.get_height() // 2))

        # Captured pieces, in the opponent's colour, then the point lead
        opponent_color = 'b' if color == 'w' else 'w'
        icon_x = swatch.right + 10 + name_surf.get_width() + 14
        icon_size = config.CAPTURED_ICON_SIZE
        icon_y = rect.centery - icon_size // 2
        for kind in captured[color]:
            screen.blit(config.SMALL_IMAGES[opponent_color + kind], (icon_x, icon_y))
            icon_x += icon_size + 2

        is_leading = (material_diff > 0 and color == 'w') or (material_diff < 0 and color == 'b')
        if is_leading:
            lead_surf = font.render(f"+{abs(material_diff)}", True, config.THEME['accent'])
            screen.blit(lead_surf, (icon_x + 4, rect.centery - lead_surf.get_height() // 2))

        # Right-aligned: a clock when timed, otherwise the turn status
        if clocks is not None:
            remaining = clocks[color]
            is_low = remaining <= CLOCK_LOW_SECONDS
            clock_box = pg.Rect(0, 0, 84, 34)
            clock_box.midright = (rect.right - 12, rect.centery)

            if is_active and is_low:
                box_color, text_color = config.THEME['clock_low_bg'], pg.Color('white')
            elif is_active:
                box_color, text_color = config.THEME['clock_active_bg'], pg.Color('#1f1d1b')
            else:
                box_color, text_color = config.THEME['clock_bg'], config.THEME['text_dim']

            pg.draw.rect(screen, box_color, clock_box, border_radius=6)
            time_surf = config.font(20, bold=True).render(format_clock(remaining), True, text_color)
            screen.blit(time_surf, time_surf.get_rect(center=clock_box.center))
        elif is_active:
            status = 'thinking...' if (ai_thinking and vs_ai and name == 'Computer') else 'to move'
            status_surf = font.render(status, True, config.THEME['accent'])
            screen.blit(status_surf, (rect.right - status_surf.get_width() - 12,
                                      rect.centery - status_surf.get_height() // 2))


def draw_color_swatch(screen: pg.Surface, bar: pg.Rect, color: str) -> pg.Rect:
    """Draw the round color marker at a player bar's left edge; return its rect."""
    radius = 10
    center = (bar.x + PANEL_PAD + radius, bar.centery)
    pg.draw.circle(screen, pg.Color('#f5f5f5') if color == 'w' else pg.Color('#111111'), center, radius)
    pg.draw.circle(screen, config.THEME['border'], center, radius, 1)
    return pg.Rect(center[0] - radius, center[1] - radius, 2 * radius, 2 * radius)


def draw_move_log(
    screen: pg.Surface,
    gs: GameState,
    font: pg.font.Font,
    forced_result: str | None = None,
    show_review: bool = False,
    can_redo: bool = False,
) -> None:
    """
    Draw the notation history panel and the control buttons.

    Parameters
    ----------
    screen : pygame.Surface
    gs : GameState
        Supplies the move log.
    font : pygame.font.Font
    forced_result : str, optional
        A result string to show instead of reading the game state, for a game
        that ended on the clock rather than by the rules.
    show_review : bool, optional
        True once the game has ended: adds the result card and the "Review
        Game" button. Must match `get_control_button_rects`.
    can_redo : bool, optional
        Undone moves are waiting, so the "next" button is live.
    """
    mouse_pos = pg.mouse.get_pos()
    hovered_index = (
        get_move_log_click_index(mouse_pos, len(gs.move_log), font, show_review)
        if mouse_pos[0] >= config.BOARD_WIDTH else None
    )
    panel_rect = pg.Rect(config.BOARD_WIDTH, 0, config.MOVE_LOG_PANEL_WIDTH, config.MOVE_LOG_PANEL_HEIGHT)
    pg.draw.rect(screen, config.THEME['panel_bg'], panel_rect)

    move_texts = []
    for i in range(0, len(gs.move_log), 2):
        move_string = str(i // 2 + 1) + "."
        white_move = gs.move_log[i].get_chess_notation()
        black_move = gs.move_log[i + 1].get_chess_notation() if (i + 1) < len(gs.move_log) else ""
        move_texts.append((move_string, white_move, black_move))

    text_y = LOG_TOP_PADDING
    item_height = font.get_height() + LOG_LINE_SPACING

    # How many lines fit above the button area
    max_lines = (config.MOVE_LOG_PANEL_HEIGHT - _log_reserved_bottom(show_review)) // item_height
    start_line = max(0, len(move_texts) - max_lines)

    # The active half-move
    current_move_index = len(gs.move_log) - 1

    # Draw only the visible window
    for i in range(start_line, start_line + max_lines):
        if i >= len(move_texts):
            break
        num_str, w_move, b_move = move_texts[i]

        # Zebra striping
        row_color = config.THEME['panel_row'] if i % 2 == 0 else config.THEME['panel_bg']
        row_rect = pg.Rect(config.BOARD_WIDTH, text_y, config.MOVE_LOG_PANEL_WIDTH, item_height)
        pg.draw.rect(screen, row_color, row_rect)

        num_x, w_x, b_x = log_columns(config.BOARD_WIDTH)
        cell_width = b_x - w_x - 6

        # Center the text in the row
        text_offset_y = text_y + (LOG_LINE_SPACING // 2)

        num_surface = font.render(num_str, True, config.THEME['text_muted'])
        screen.blit(num_surface, (num_x, text_offset_y))

        for index, cell_x, move_text in ((i * 2, w_x, w_move), (i * 2 + 1, b_x, b_move)):
            if not move_text:
                continue
            is_selected = index == current_move_index
            if is_selected or index == hovered_index:
                cell_rect = pg.Rect(cell_x - 8, text_y + 2, cell_width, item_height - 4)
                cell_color = config.THEME['panel_select' if is_selected else 'button']
                pg.draw.rect(screen, cell_color, cell_rect, border_radius=5)
            color = config.THEME['text'] if is_selected else config.THEME['text_dim']
            screen.blit(font.render(move_text, True, color), (cell_x, text_offset_y))

        text_y += item_height

    # Control buttons; "Review Game" only exists once the game has ended
    menu_btn, review_btn, prev_btn, next_btn, restart_btn, flip_btn = \
        get_control_button_rects(show_review)

    result = game_result(gs, forced_result)
    if show_review and result is not None:
        card = pg.Rect(menu_btn.x, menu_btn.y - BUTTON_GAP - RESULT_CARD_HEIGHT,
                       menu_btn.width, RESULT_CARD_HEIGHT)
        draw_result_card(screen, card, *result)

    buttons: list[tuple[pg.Rect, str | None, str, bool]] = [
        (menu_btn, 'Main Menu', 'back', True),
        (prev_btn, None, 'prev', bool(gs.move_log)),
        (next_btn, None, 'next', can_redo),
        (restart_btn, 'Restart', 'restart', True),
        (flip_btn, 'Flip', 'flip', True),
    ]
    if show_review:
        buttons.insert(1, (review_btn, 'Review Game', 'review', True))
    for btn, txt, icon, enabled in buttons:
        draw_button(screen, btn, txt, font, mouse_pos, radius=6, icon=icon, enabled=enabled)


def draw_result_card(screen: pg.Surface, rect: pg.Rect, score: str, reason: str) -> None:
    """Draw the finished game's score over its reason, centered in `rect`."""
    pg.draw.rect(screen, config.THEME['bar_bg'], rect, border_radius=6)
    pg.draw.rect(screen, config.THEME['border'], rect, 1, border_radius=6)
    score_surf = config.font(18, bold=True).render(score, True, config.THEME['text'])
    reason_surf = config.font(14).render(reason, True, config.THEME['text_dim'])
    gap = 2
    top = rect.centery - (score_surf.get_height() + gap + reason_surf.get_height()) // 2
    screen.blit(score_surf, score_surf.get_rect(centerx=rect.centerx, top=top))
    screen.blit(reason_surf, reason_surf.get_rect(
        centerx=rect.centerx, top=top + score_surf.get_height() + gap))


def get_move_log_click_index(
    location: tuple[int, int],
    total_moves: int,
    font: pg.font.Font,
    show_review: bool = False,
) -> int | None:
    """
    Map a click in the move-log panel to a half-move index.

    Shares `draw_move_log`'s layout constants, so a click on a rendered line
    always resolves to that line's half-move.

    Parameters
    ----------
    location : tuple of int
        Click position in pixels.
    total_moves : int
        Half-moves currently in the log.
    font : pygame.font.Font
        Determines the line height.
    show_review : bool, optional
        Must match the `draw_move_log` call.

    Returns
    -------
    int or None
        None when the click was outside the notation list.
    """
    y_offset = location[1] - LOG_TOP_PADDING
    item_height = font.get_height() + LOG_LINE_SPACING
    max_lines = (config.MOVE_LOG_PANEL_HEIGHT - _log_reserved_bottom(show_review)) // item_height
    line = y_offset // item_height
    if y_offset < 0 or line >= max_lines:
        return None  # above the list, or on the result line below it

    # Includes the scroll offset; the right column selects Black's half-move
    start_line = max(0, ((total_moves + 1) // 2) - max_lines)
    index = (start_line + line) * 2 + (
        0 if location[0] < log_columns(config.BOARD_WIDTH)[2] - 8 else 1
    )
    return index if index < total_moves else None


def get_promotion_menu_rects(
    move: Move,
    board_flipped: bool
) -> tuple[pg.Rect, pg.Rect, list[tuple[pg.Rect, str]]]:
    """
    Rects for the promotion menu.

    Returns
    -------
    tuple
        `(menu_bg_rect, shadow_rect, rects)`, where `rects` pairs each rect
        with its option: 'Q', 'N', 'R', 'B', or 'x' to cancel.
    """
    # Work in drawn coordinates
    end_draw_row = (7 - move.end_row) if board_flipped else move.end_row
    draw_col = (7 - move.end_col) if board_flipped else move.end_col

    # Open downward from the top of the board, upward from the bottom
    direction = 1 if end_draw_row < 4 else -1
    rects = []

    # The four piece choices
    menu_x = config.BOARD_LEFT + draw_col * config.SQ_SIZE
    for i, p in enumerate(['Q', 'N', 'R', 'B']):
        row = end_draw_row + i * direction
        rect = pg.Rect(
            menu_x,
            config.BOARD_TOP + row * config.SQ_SIZE,
            config.SQ_SIZE, config.SQ_SIZE
        )
        rects.append((rect, p))

    # The half-height cancel button
    x_height = config.SQ_SIZE // 2
    if direction == 1:
        x_y = config.BOARD_TOP + (end_draw_row + 4) * config.SQ_SIZE
        menu_y = config.BOARD_TOP + end_draw_row * config.SQ_SIZE
    else:
        # Opening upward puts 'x' above the top piece
        x_y = config.BOARD_TOP + (end_draw_row - 3) * config.SQ_SIZE - x_height
        menu_y = x_y

    rects.append((pg.Rect(menu_x, x_y, config.SQ_SIZE, x_height), 'x'))

    # Background and drop shadow
    menu_bg_rect = pg.Rect(menu_x, menu_y, config.SQ_SIZE, 4 * config.SQ_SIZE + x_height)

    shadow_offset = 6
    shadow_rect = pg.Rect(
        menu_bg_rect.x + shadow_offset, menu_bg_rect.y + shadow_offset,
        menu_bg_rect.width, menu_bg_rect.height
    )

    return menu_bg_rect, shadow_rect, rects

def draw_promotion_menu(
    screen: pg.Surface,
    move: Move,
    board_flipped: bool,
) -> None:
    """Draw the promotion piece picker over a dimmed board."""
    color = 'w' if move.piece_moved < BP else 'b'
    menu_bg_rect, shadow_rect, menu_rects = get_promotion_menu_rects(move, board_flipped)
    mouse_pos = pg.mouse.get_pos()

    # Dim the board, so the picker reads as modal: any other click cancels
    board_rect = pg.Rect(config.BOARD_LEFT, config.BOARD_TOP, config.BOARD_WIDTH, config.BOARD_HEIGHT)
    dim = pg.Surface(board_rect.size, pg.SRCALPHA)
    dim.fill((0, 0, 0, 110))
    screen.blit(dim, board_rect.topleft)

    # Drop shadow: a semi-transparent black rect, no real blur
    shadow_surface = pg.Surface((shadow_rect.width, shadow_rect.height), pg.SRCALPHA)
    pg.draw.rect(shadow_surface, (0, 0, 0, 80), shadow_surface.get_rect(), border_radius=10)
    screen.blit(shadow_surface, shadow_rect.topleft)

    # Background, matching the move-log panel
    pg.draw.rect(screen, config.THEME['button'], menu_bg_rect, border_radius=10)

    # Thin border
    pg.draw.rect(screen, config.THEME['border'], menu_bg_rect, 1, border_radius=10)

    # Which side the separator line goes on
    direction = 1 if ((7 - move.end_row) if board_flipped else move.end_row) < 4 else -1

    # The pieces and the cancel button
    for rect, option in menu_rects:
        hovered = rect.collidepoint(mouse_pos)
        if hovered and option != 'x':
            pg.draw.rect(screen, config.THEME['button_hover'], rect.inflate(-6, -6), border_radius=8)
        if option == 'x':
            # Separator above or below the cancel button
            line_y = rect.top if direction == 1 else rect.bottom
            pg.draw.line(
                screen, config.THEME['border'],
                (menu_bg_rect.left, line_y),
                (menu_bg_rect.right, line_y),
                2
            )

            close_color = config.THEME['text'] if hovered else config.THEME['text_dim']
            draw_icon(screen, 'close', rect.center, 16, close_color)
        else:
            # The piece itself
            screen.blit(config.IMAGES[color + option], rect)

def winning_animation(
    screen: pg.Surface,
    gs: GameState,
    white_wins: bool,
    board_flipped: bool
) -> None:
    """Tint both kings' squares and badge them, as the review does."""
    win_loc = gs.white_king_location if white_wins else gs.black_king_location
    lose_loc = gs.black_king_location if white_wins else gs.white_king_location

    win_x, win_y = graphics.board_to_screen(win_loc[0], win_loc[1], board_flipped)
    lose_x, lose_y = graphics.board_to_screen(lose_loc[0], lose_loc[1], board_flipped)

    # Tint each king's square
    for pos, rgb in [((lose_x, lose_y), (*config.CHECK_GLOW, 140)), ((win_x, win_y), (98, 153, 36, 140))]:
        surf = pg.Surface((config.SQ_SIZE, config.SQ_SIZE), pg.SRCALPHA)
        surf.fill(rgb)
        screen.blit(surf, pos)

    draw_end_badges(screen, gs, board_flipped)

def stalemate_animation(screen: pg.Surface, gs: GameState, board_flipped: bool) -> None:
    """Grey out both kings' squares and badge them as drawn."""
    gray_surface = pg.Surface((config.SQ_SIZE, config.SQ_SIZE), pg.SRCALPHA)
    gray_surface.fill((150, 150, 150, 150))

    for king_location in [gs.white_king_location, gs.black_king_location]:
        x, y = graphics.board_to_screen(king_location[0], king_location[1], board_flipped)
        screen.blit(gray_surface, (x, y))
    draw_end_badges(screen, gs, board_flipped)


def draw_end_badges(screen: pg.Surface, gs: GameState, board_flipped: bool) -> None:
    """
    Badge the kings at the final position, in the square's top-right corner.

    Checkmate marks the mated king and crowns the winner; a draw badges both.
    `gs`'s terminal flags must be current.
    """
    size = config.EVAL_ICON_BOARD_SIZE

    def blit_on_king(location: tuple[int, int], icon_name: str) -> None:
        icon = config.EVAL_ICONS_BOARD.get(icon_name)
        if icon is not None:
            x, y = graphics.board_to_screen(location[0], location[1], board_flipped)
            screen.blit(icon, (x + config.SQ_SIZE - size - 1, y + 1))

    if gs.is_checkmate:
        mated_is_white = gs.white_to_move
        blit_on_king(
            gs.white_king_location if mated_is_white else gs.black_king_location,
            'checkmate_white' if mated_is_white else 'checkmate_black',
        )
        blit_on_king(
            gs.black_king_location if mated_is_white else gs.white_king_location,
            'winner',
        )
    elif gs.is_stalemate:
        blit_on_king(gs.white_king_location, 'draw_white')
        blit_on_king(gs.black_king_location, 'draw_black')
