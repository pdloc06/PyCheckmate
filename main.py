"""
Main driver: the event loops that drive every screen.

Handles input and rendering for the menus, the game itself, and the review —
turn order, the chess clocks, animation, board flipping, and promotion.

Turn ownership: Player 1 always plays the colour at the bottom of the board,
so flipping the board also switches which colour Player 1 (and, against the
AI, the computer) controls.
"""
import threading

import pygame as pg
import config
from engine import analysis, board, pgn, uci_client
from gui import graphics, ui, animation, review
from engine.movegen import generate_legal
from engine.search import find_best_move
from engine.tt import TTable

# Matches movegen's lightweight move format
MoveTuple = tuple[int, int, int, int, int]

# Shared UCI subprocess, PyPy-hosted when available. Spawned on the first AI
# turn and kept for the session so the JIT stays warm. The failure latch stops
# a broken setup being retried on every turn.
_engine_client: uci_client.UciEngineClient | None = None
_engine_client_failed = False


def _get_engine_client() -> uci_client.UciEngineClient | None:
    """
    The shared engine subprocess, spawned on first use.

    Returns
    -------
    uci_client.UciEngineClient | None
        None when disabled by config, when no PyPy exists, or after a failed
        attempt. The in-process search is the fallback in every case.
    """
    global _engine_client, _engine_client_failed
    if not config.AI_USE_UCI_ENGINE or _engine_client_failed:
        return None
    if _engine_client is None:
        command = uci_client.resolve_engine_command()
        if command is None:
            _engine_client_failed = True
            return None
        try:
            _engine_client = uci_client.UciEngineClient(command)
        except uci_client.EngineClientError:
            _engine_client_failed = True
            return None
    return _engine_client


def _drop_engine_client() -> None:
    """Shut down a misbehaving subprocess and stop using it."""
    global _engine_client, _engine_client_failed
    if _engine_client is not None:
        _engine_client.close()
        _engine_client = None
    _engine_client_failed = True


def run_main_menu(
    screen: pg.Surface,
    clock: pg.time.Clock,
    title_font: pg.font.Font,
    button_font: pg.font.Font
) -> str | None:
    """
    Run the start menu until the player picks a mode.

    Also hosts the piece-set selector, which cycles the sets under pieces/ and
    reloads the graphics in place.

    Returns
    -------
    str or None
        'ai', 'human', 'analysis', or None when the window was closed.
    """
    piece_sets = graphics.list_piece_sets()
    while True:
        for e in pg.event.get():
            if e.type == pg.QUIT:
                return None
            if e.type == pg.MOUSEBUTTONDOWN:
                vs_ai_btn, two_players_btn, analysis_btn = ui.get_menu_button_rects()
                if vs_ai_btn.collidepoint(e.pos):
                    return 'ai'
                if two_players_btn.collidepoint(e.pos):
                    return 'human'
                if analysis_btn.collidepoint(e.pos):
                    return 'analysis'
                if len(piece_sets) > 1 and ui.get_piece_set_button_rect().collidepoint(e.pos):
                    # Next set, reloaded so the preview and the next game
                    # both pick it up
                    current = piece_sets.index(config.PIECE_SET) if config.PIECE_SET in piece_sets else 0
                    next_set = piece_sets[(current + 1) % len(piece_sets)]
                    graphics.load_pieces_images(next_set)

        ui.draw_main_menu(screen, title_font, button_font, pg.mouse.get_pos(),
                          show_piece_sets=len(piece_sets) > 1)
        pg.display.flip()
        clock.tick(config.MAX_FPS)


def run_time_control_menu(
    screen: pg.Surface,
    clock: pg.time.Clock,
    title_font: pg.font.Font,
    button_font: pg.font.Font
) -> str | None:
    """
    Run the time-control menu until the player picks one.

    Returns
    -------
    str or None
        A key into `config.GAME_MODES`, `ui.BACK_SENTINEL` to go back, or
        None when the window was closed.
    """
    while True:
        for e in pg.event.get():
            if e.type == pg.QUIT:
                return None
            if e.type == pg.MOUSEBUTTONDOWN:
                if ui.get_back_button_rect().collidepoint(e.pos):
                    return ui.BACK_SENTINEL
                for rect, mode in ui.get_time_control_button_rects():
                    if rect.collidepoint(e.pos):
                        return mode
            elif e.type == pg.KEYDOWN and e.key == pg.K_ESCAPE:
                return ui.BACK_SENTINEL

        ui.draw_time_control_menu(screen, title_font, button_font, pg.mouse.get_pos())
        pg.display.flip()
        clock.tick(config.MAX_FPS)


# Game-long table for the in-process fallback search, so each move starts warm
# — the same reuse the subprocess gets on its own side. Cleared on
# undo/flip/restart, and unused when the subprocess handles the search.
_ai_transposition_table: TTable = {}


def start_ai_search(gs: board.GameState, generation: int, holder: dict) -> None:
    """
    Start the AI search on a background daemon thread.

    Searches an isolated copy of the state, rebuilt from FEN plus the Zobrist
    history, so the UI thread keeps rendering the real board meanwhile.

    Parameters
    ----------
    gs : board.GameState
        The live game; not mutated.
    generation : int
        Tags this search. An undo, flip or restart bumps the counter, so a
        mismatched tag identifies a stale result.
    holder : dict
        Shared result slot. The worker writes 'move' before 'generation', so a
        matching generation guarantees the move is there.
    """
    search_gs = board.GameState.from_fen(gs.to_fen())
    # Carry the position history over, so repetitions are visible
    search_gs.zobrist_history = list(gs.zobrist_history)

    # Snapshot the move list on the UI thread. The subprocess replays it from
    # the start, which sets up the position and its repetition history at once.
    uci_moves = [move.get_uci_notation() for move in gs.move_log]

    def _worker() -> None:
        best: MoveTuple | None = None

        # Preferred path: the persistent subprocess. Any protocol failure
        # drops through to the fallback.
        client = _get_engine_client()
        if client is not None:
            try:
                best_uci = client.search_from_moves(
                    uci_moves, config.AI_MAX_DEPTH, config.AI_TIME_LIMIT
                )
                best = next(
                    (
                        move for move in generate_legal(search_gs, for_ai=True)
                        if board.Move.from_ai_tuple(move, search_gs.board)
                        .get_uci_notation() == best_uci
                    ),
                    None,
                )
            except uci_client.EngineClientError:
                _drop_engine_client()

        # Fallback, and the normal path without PyPy
        if best is None:
            best = find_best_move(
                search_gs,
                max_depth=config.AI_MAX_DEPTH,
                time_limit=config.AI_TIME_LIMIT,
                tt=_ai_transposition_table,
            )
        holder['move'] = best
        holder['generation'] = generation

    threading.Thread(target=_worker, daemon=True).start()


def _parse_imported_game(text: str) -> board.GameState:
    """
    Turn the import screen's text into a replayed GameState.

    A FEN loads as a bare position; anything else is parsed as PGN movetext.

    Raises
    ------
    ValueError
        With a message meant for the user.
    """
    stripped = text.strip()
    if not stripped:
        raise ValueError('Paste a FEN or a PGN first')

    if pgn.looks_like_fen(stripped):
        placement = stripped.split()[0]
        if placement.count('K') != 1 or placement.count('k') != 1:
            raise ValueError('A FEN needs exactly one king per side')
        gs = board.GameState.from_fen(stripped)
        # The side that just moved cannot still be in check: the engine
        # would answer by capturing the king
        gs.white_to_move = not gs.white_to_move
        if gs.check_pins_checks()[0]:
            raise ValueError('The side not to move is in check')
        gs.white_to_move = not gs.white_to_move
        generate_legal(gs)  # prime the check and terminal flags
        return gs

    return pgn.game_from_pgn(stripped)


def _clone_game_for_review(gs: board.GameState) -> board.GameState:
    """
    Rebuild the current game on a fresh GameState, for reviewing.

    The review navigates and even extends its state freely, so it must never
    share one with the live game. Replaying through the move generator keeps
    the notation metadata intact.
    """
    clone = board.GameState()
    for played in gs.move_log:
        target = played.to_ai_tuple()
        matched = next(
            move for move in generate_legal(clone)
            if move.to_ai_tuple() == target
        )
        clone.make_move(matched)

    generate_legal(clone)  # refresh the terminal flags
    if clone.is_checkmate and clone.move_log:
        clone.move_log[-1].is_checkmate = True
        clone.move_log[-1].is_check = False
    return clone


def run_import_menu(
    screen: pg.Surface,
    clock: pg.time.Clock,
    title_font: pg.font.Font,
    font: pg.font.Font,
) -> board.GameState | str:
    """
    Run the Game Analysis import screen until a FEN or PGN is accepted.

    Returns
    -------
    board.GameState or str
        The imported game, or 'back' / 'quit'.
    """
    text = ''
    error: str | None = None
    # Held keys repeat while typing only; elsewhere a held arrow would queue
    # steps behind each animation
    pg.key.set_repeat(400, 35)
    try:
        while True:
            for e in pg.event.get():
                if e.type == pg.QUIT:
                    return 'quit'

                if e.type == pg.MOUSEBUTTONDOWN:
                    back_btn, paste_btn, clear_btn, analyze_btn = review.get_import_button_rects()
                    if back_btn.collidepoint(e.pos):
                        return 'back'
                    if paste_btn.collidepoint(e.pos):
                        text += review.get_clipboard_text()
                        error = None
                    elif clear_btn.collidepoint(e.pos):
                        text, error = '', None
                    elif analyze_btn.collidepoint(e.pos):
                        try:
                            return _parse_imported_game(text)
                        except ValueError as exc:
                            error = str(exc)
                        except Exception:
                            error = 'Could not read that as a FEN or PGN'

                elif e.type == pg.KEYDOWN:
                    if e.key == pg.K_ESCAPE:
                        return 'back'
                    if e.key == pg.K_v and (e.mod & (pg.KMOD_META | pg.KMOD_CTRL)):
                        text += review.get_clipboard_text()
                        error = None
                    elif e.key == pg.K_BACKSPACE:
                        text = text[:-1]
                    elif e.key == pg.K_RETURN:
                        text += '\n'
                    elif e.unicode and e.unicode.isprintable():
                        text += e.unicode

            review.draw_import_menu(screen, title_font, font, text, error, pg.mouse.get_pos())
            pg.display.flip()
            clock.tick(config.MAX_FPS)
    finally:
        pg.key.set_repeat()


def run_review(
    screen: pg.Surface,
    clock: pg.time.Clock,
    move_log_font: pg.font.Font,
    coord_font: pg.font.Font,
    bar_font: pg.font.Font,
    gs: board.GameState,
) -> str | None:
    """
    Run the review screen for an imported or just-played game.

    The board gains an eval-bar gutter on the left, the window widening to
    fit it, and each move gets a quality tag as the analysis progresses.
    Moves can be played on the board from any position: at the game's end
    they extend it, anywhere else they open a variation with its own
    analysis, left again via the "Back to game" strip or by rewinding past
    its start.

    Parameters
    ----------
    screen : pygame.Surface
        Recreated wider while reviewing.
    clock : pygame.time.Clock
    move_log_font, coord_font, bar_font : pygame.font.Font
    gs : board.GameState
        The game to review. Must be a dedicated copy — this rewinds, replays
        and appends to it.

    Returns
    -------
    str or None
        'exit' on a normal exit, None when the window was closed.
    """
    # Widen the window and shift the board right for the eval-bar gutter;
    # board_to_screen handles the rest
    config.BOARD_LEFT = config.EVAL_BAR_WIDTH
    screen = pg.display.set_mode((config.EVAL_BAR_WIDTH + config.WIDTH, config.HEIGHT))
    eval_font = config.font(11, bold=True)

    # Rewind to the start; that FEN seeds the analyser
    all_moves: list[board.Move] = list(gs.move_log)
    for _ in range(len(all_moves)):
        gs.unmake_move()
    start_fen = gs.to_fen()
    cursor = 0

    worker = analysis.GameAnalysis(
        start_fen,
        [move.to_ai_tuple() for move in all_moves],
        config.REVIEW_MAX_DEPTH,
        config.REVIEW_TIME_LIMIT,
    )

    board_flipped = False
    valid_moves = generate_legal(gs)
    sq_selected: tuple[int, int] | None = None
    player_clicks: list[tuple[int, int]] = []
    displayed_share = 0.5  # smoothed eval-bar position
    result: str | None = None

    # Variation state. A move that departs from the game branches into a side
    # line with its own analyser; rewinding past its first move, or the Back
    # strip, returns to the mainline, whose analysis never stopped.
    var_fen = ''
    var_base = 0
    var_moves: list[board.Move] = []
    var_worker: analysis.GameAnalysis | None = None
    var_cursor = 0

    def current_variation() -> review.Variation | None:
        """Package the variation state for the drawing helpers."""
        if var_worker is None:
            return None
        return var_base, var_moves, var_worker, var_cursor

    def refresh_position() -> None:
        """Regenerate legal moves and clear the selection, after navigating."""
        nonlocal valid_moves, sq_selected, player_clicks
        valid_moves = generate_legal(gs)
        sq_selected = None
        player_clicks = []

    def mark_terminal(move: board.Move) -> None:
        """Stamp '#' on a mating move; the flags are already fresh."""
        if gs.is_checkmate:
            move.is_checkmate = True
            move.is_check = False

    def leave_variation(unwind: bool) -> None:
        """
        Drop the variation and return to the mainline.

        `unwind` also takes its moves back off the board; without it the
        caller has already navigated to the branch point.
        """
        nonlocal var_worker, var_moves, var_cursor
        if var_worker is None:
            return
        if unwind:
            for _ in range(var_cursor):
                gs.unmake_move()
        var_worker.stop()
        var_worker = None
        var_moves = []
        var_cursor = 0
        refresh_position()

    def go_to(target: int, animate: bool = False) -> None:
        """Jump to `target` mainline moves played, exiting any variation."""
        nonlocal cursor
        leave_variation(unwind=True)
        target = max(0, min(target, len(all_moves)))
        if target == cursor:
            return
        step_move = None
        unmaking = target < cursor
        while cursor < target:
            gs.make_move(all_moves[cursor])
            cursor += 1
            step_move = gs.move_log[-1]
        while cursor > target:
            step_move = gs.move_log[-1]
            gs.unmake_move()
            cursor -= 1
        if animate and step_move is not None:
            animation.animate_move(
                step_move, screen, gs.board, clock, board_flipped, coord_font,
                move_unmake=unmaking
            )
        refresh_position()

    def go_to_in_variation(target: int) -> None:
        """Jump to `target` variation moves played; 0 exits the variation."""
        nonlocal var_cursor
        target = max(0, min(target, len(var_moves)))
        while var_cursor > target:
            gs.unmake_move()
            var_cursor -= 1
        while var_cursor < target:
            gs.make_move(var_moves[var_cursor])
            var_cursor += 1
        if var_cursor == 0:
            leave_variation(unwind=False)
        else:
            refresh_position()

    def step_forward() -> None:
        """Advance one move along the active line."""
        nonlocal var_cursor
        if var_worker is not None:
            if var_cursor < len(var_moves):
                move = var_moves[var_cursor]
                gs.make_move(move)
                var_cursor += 1
                animation.animate_move(move, screen, gs.board, clock, board_flipped, coord_font)
                refresh_position()
        else:
            go_to(cursor + 1, animate=True)

    def step_back() -> None:
        """Step back one move; stepping off a variation's first move exits it."""
        nonlocal var_cursor
        if var_worker is not None:
            move = gs.move_log[-1]
            gs.unmake_move()
            var_cursor -= 1
            animation.animate_move(
                move, screen, gs.board, clock, board_flipped, coord_font, move_unmake=True
            )
            if var_cursor == 0:
                leave_variation(unwind=False)
            else:
                refresh_position()
        else:
            go_to(cursor - 1, animate=True)

    def play_board_move(matched: board.Move) -> None:
        """
        Handle a move played on the board, branching if it departs.

        Following the current line just steps forward. A new move at the
        game's end extends the mainline; anywhere else it opens, extends or
        rewrites a variation.
        """
        nonlocal cursor, var_fen, var_base, var_moves, var_worker, var_cursor

        if var_worker is None:
            if cursor < len(all_moves) and matched == all_moves[cursor]:
                go_to(cursor + 1, animate=True)  # following the game
                return
            if cursor == len(all_moves):
                # Past the final position: the game grows
                gs.make_move(matched)
                all_moves.append(matched)
                worker.append_move(matched.to_ai_tuple())
                cursor += 1
                animation.animate_move(matched, screen, gs.board, clock, board_flipped, coord_font)
                refresh_position()
                mark_terminal(matched)
                return
            # Mid-history departure: open a variation
            var_fen = gs.to_fen()
            var_base = cursor
            gs.make_move(matched)
            var_moves = [matched]
            var_worker = analysis.GameAnalysis(
                var_fen, [matched.to_ai_tuple()],
                config.REVIEW_MAX_DEPTH, config.REVIEW_TIME_LIMIT,
            )
            var_cursor = 1
            animation.animate_move(matched, screen, gs.board, clock, board_flipped, coord_font)
            refresh_position()
            mark_terminal(matched)
            return

        if var_cursor < len(var_moves) and matched == var_moves[var_cursor]:
            step_forward()  # following the variation
            return

        gs.make_move(matched)
        if var_cursor == len(var_moves):
            # At the tip: extend it
            var_moves.append(matched)
            var_worker.append_move(matched.to_ai_tuple())
        else:
            # Mid-variation: keep the prefix, replace the tail. The analyser
            # cannot truncate, so the shorter line gets a fresh one.
            var_worker.stop()
            var_moves = [*var_moves[:var_cursor], matched]
            var_worker = analysis.GameAnalysis(
                var_fen, [move.to_ai_tuple() for move in var_moves],
                config.REVIEW_MAX_DEPTH, config.REVIEW_TIME_LIMIT,
            )
        var_cursor += 1
        animation.animate_move(matched, screen, gs.board, clock, board_flipped, coord_font)
        refresh_position()
        mark_terminal(matched)

    running = True
    while running:
        dt_ms = clock.tick(config.MAX_FPS)

        for e in pg.event.get():
            if e.type == pg.QUIT:
                running = False
                result = None

            elif e.type == pg.MOUSEBUTTONDOWN:
                location = e.pos
                exit_btn, prev_btn, next_btn, flip_btn = review.get_review_button_rects()

                if exit_btn.collidepoint(location):
                    running = False
                    result = 'exit'
                elif prev_btn.collidepoint(location):
                    step_back()
                elif next_btn.collidepoint(location):
                    step_forward()
                elif flip_btn.collidepoint(location):
                    board_flipped = not board_flipped
                    sq_selected = None
                    player_clicks = []

                elif location[0] >= review.panel_x():
                    if var_worker is not None and review.get_variation_back_rect().collidepoint(location):
                        leave_variation(unwind=True)
                    else:
                        # The list shows whichever line is active, so the
                        # index belongs to that one
                        target_index = review.get_review_log_click_index(
                            location, len(all_moves), cursor, move_log_font,
                            current_variation()
                        )
                        if target_index is not None:
                            if var_worker is not None:
                                go_to_in_variation(target_index + 1)
                            else:
                                go_to(target_index + 1)

                else:
                    clicked_square = graphics.screen_to_board(location[0], location[1], board_flipped)
                    if clicked_square is None:
                        continue
                    # The same two-click entry as the game, auto-queening.
                    # Any legal move works from any position.
                    sq_selected, player_clicks = graphics.apply_square_click(
                        sq_selected, player_clicks, clicked_square
                    )
                    if len(player_clicks) == 2:
                        matched = graphics.match_click_move(valid_moves, player_clicks)
                        if matched is not None:
                            play_board_move(matched)
                        else:
                            player_clicks = player_clicks[1:]

            elif e.type == pg.KEYDOWN:
                if e.key == pg.K_LEFT:
                    step_back()
                elif e.key == pg.K_RIGHT:
                    step_forward()
                elif e.key == pg.K_UP:
                    go_to(0)
                elif e.key == pg.K_DOWN:
                    go_to(len(all_moves))

        # Glide the eval bar toward the current win percentage as it becomes
        # available. The active line supplies the evaluation and the tags.
        if var_worker is not None:
            current_eval = var_worker.evals[var_cursor]
            shown_move = var_moves[var_cursor - 1] if var_cursor > 0 else None
            shown_tag = var_worker.tags[var_cursor - 1] if var_cursor > 0 else None
        else:
            current_eval = worker.evals[cursor]
            shown_move = all_moves[cursor - 1] if cursor > 0 else None
            shown_tag = worker.tags[cursor - 1] if cursor > 0 else None
        if current_eval is not None:
            target_share = analysis.win_percent(current_eval.score_white) / 100.0
            eval_text = analysis.format_eval(current_eval.score_white)
        else:
            target_share = displayed_share
            eval_text = '...'
        displayed_share += (target_share - displayed_share) * min(1.0, dt_ms * 0.01)

        graphics.draw_game_state(screen, gs, valid_moves, sq_selected, board_flipped, coord_font)
        review.draw_review_bars(screen, gs, bar_font, board_flipped)
        review.draw_eval_bar(screen, displayed_share, eval_text, board_flipped, eval_font)
        review.draw_review_panel(
            screen, all_moves, worker, cursor, move_log_font, current_variation()
        )

        if shown_move is not None and shown_tag is not None:
            review.draw_move_badge(screen, shown_move, shown_tag, board_flipped)
        if current_eval is not None and current_eval.best_move is not None:
            review.draw_best_move_arrow(screen, current_eval.best_move, board_flipped)
        # Badges only at the end of the active line: an imported game can pass
        # through an unclaimed threefold and play on
        at_line_end = (var_cursor == len(var_moves) if var_worker is not None
                       else cursor == len(all_moves))
        if at_line_end and (gs.is_checkmate or gs.is_stalemate):
            ui.draw_end_badges(screen, gs, board_flipped)

        pg.display.flip()

    # Stop the analysers and restore the window
    worker.stop()
    if var_worker is not None:
        var_worker.stop()
    config.BOARD_LEFT = 0
    pg.display.set_mode((config.WIDTH, config.HEIGHT))
    return result


def run_game(
    screen: pg.Surface,
    clock: pg.time.Clock,
    move_log_font: pg.font.Font,
    coord_font: pg.font.Font,
    bar_font: pg.font.Font,
    vs_ai: bool,
    mode_key: str
) -> bool:
    """
    Run the game loop: input, turn management, clocks, rendering.

    Parameters
    ----------
    screen : pygame.Surface
    clock : pygame.time.Clock
    move_log_font, coord_font, bar_font : pygame.font.Font
    vs_ai : bool
        Player 2 is the engine.
    mode_key : str
        Key into `config.GAME_MODES`, or "No Clock" to play untimed.

    Returns
    -------
    bool
        True when the player left via "Main Menu", so the caller should show
        the opponent menu again; False when the window was closed.
    """
    gs = board.GameState()
    valid_moves = generate_legal(gs)

    # Move execution and animation flags
    move_made = False
    move_unmake = False
    move_to_unmake = None  # the move to animate backwards

    undone_moves: list[board.Move] = []  # redo stack
    board_flipped = False
    promoting_move: board.Move | None = None  # held while the picker is up
    return_to_menu = False

    running = True
    sq_selected: tuple[int, int] | None = None
    player_clicks: list[tuple[int, int]] = []

    # None means untimed. The increment is credited to the mover right after
    # their move.
    initial_time, increment = config.GAME_MODES[mode_key]
    clocks: dict[str, float] | None = (
        {'w': float(initial_time), 'b': float(initial_time)} if initial_time is not None else None
    )
    flag_fallen: str | None = None  # colour whose clock reached zero

    # AI results arrive tagged with a generation counter, so anything started
    # before an undo, flip or restart is discarded
    ai_thinking = False
    search_generation = 0
    ai_result: dict = {}

    def invalidate_ai_search() -> None:
        """Discard any in-flight AI result, after an undo, flip or restart."""
        nonlocal ai_thinking, search_generation
        search_generation += 1
        ai_thinking = False
        # The fallback table has no size cap; this is what bounds it
        _ai_transposition_table.clear()

    def is_human_turn() -> bool:
        """Is the side to move controlled by a human?"""
        player_one_color = 'b' if board_flipped else 'w'
        return (not vs_ai) or gs.friendly_color == player_one_color

    def is_game_over() -> bool:
        """
        Has the game ended, by any of its three routes?

        Derived rather than stored, deliberately. A stored flag has to be
        cleared by the move handler and set again while rendering, which works
        for checkmate and stalemate but has nowhere natural to restore a
        fallen flag: undoing a move after losing on time then clears it for
        good, and the clock ticks again under a banner announcing the forfeit.
        """
        return gs.is_checkmate or gs.is_stalemate or flag_fallen is not None

    def apply_increment(mover_color: str) -> None:
        """Credit the increment to whoever just moved."""
        if clocks is not None:
            clocks[mover_color] += increment

    def commit_move(move: board.Move) -> None:
        """Play a live move: apply it, credit the increment, drop the redo stack."""
        nonlocal move_made
        mover_color = gs.friendly_color
        gs.make_move(move)
        apply_increment(mover_color)
        move_made = True
        undone_moves.clear()

    def undo_half_moves(count: int) -> int:
        """Undo up to `count` half-moves onto the redo stack."""
        undone = 0
        for _ in range(count):
            if not gs.move_log:
                break
            undone_moves.append(gs.move_log[-1])
            gs.unmake_move()
            undone += 1
        return undone

    def undo_for_player() -> None:
        """
        Undo one half-move, plus one more against the AI if that is what it
        takes to reach the human's turn — otherwise the AI just replays.
        """
        nonlocal move_made, move_unmake, move_to_unmake
        invalidate_ai_search()
        if undo_half_moves(1):
            if vs_ai and gs.move_log and not is_human_turn():
                undo_half_moves(1)
            move_made = True
            move_unmake = True
            move_to_unmake = undone_moves[-1]

    def reset_game() -> None:
        """Start over: a fresh GameState and every flag cleared."""
        nonlocal gs, valid_moves, sq_selected, player_clicks
        nonlocal move_made, move_unmake, move_to_unmake, promoting_move
        nonlocal clocks, flag_fallen
        invalidate_ai_search()
        gs = board.GameState()
        valid_moves = generate_legal(gs)
        sq_selected = None
        player_clicks = []
        move_made = False
        move_unmake = False
        move_to_unmake = None
        promoting_move = None
        undone_moves.clear()
        clocks = {'w': float(initial_time), 'b': float(initial_time)} if initial_time is not None else None
        flag_fallen = None

    while running:
        # Ticked at the top of the frame, so the elapsed time is known before
        # anything else reads the clocks
        dt_ms = clock.tick(config.MAX_FPS)
        human_turn = is_human_turn()

        # Only the side to move loses time, and only while the game is
        # actually in progress. Time inside animate_move is not charged here:
        # it ticks the same pygame Clock itself.
        if clocks is not None and not is_game_over() and promoting_move is None:
            ticking_color = gs.friendly_color
            clocks[ticking_color] = max(0.0, clocks[ticking_color] - dt_ms / 1000)
            if clocks[ticking_color] <= 0.0 and flag_fallen is None:
                flag_fallen = ticking_color

        for e in pg.event.get():
            if e.type == pg.QUIT:
                running = False

            # The panel buttons stay live after the game ends, so the player
            # can restart or step back through the history
            elif e.type == pg.MOUSEBUTTONDOWN:
                location = pg.mouse.get_pos()

                # The promotion picker swallows clicks while it is up
                if promoting_move is not None:
                    _bg, _shadow, menu_rects = ui.get_promotion_menu_rects(
                        promoting_move, board_flipped)
                    clicked_option = None
                    for rect, option in menu_rects:
                        if rect.collidepoint(location):
                            clicked_option = option
                            break

                    # A piece was chosen
                    if clicked_option in ['Q', 'N', 'R', 'B']:
                        promoting_move.promotion_piece = clicked_option
                        commit_move(promoting_move)

                    # 'x' or a click outside cancels the move
                    sq_selected = None
                    player_clicks = []
                    promoting_move = None
                    continue  # avoid a phantom click on the board below

                # A click on the board
                elif location[0] < config.BOARD_WIDTH:
                    clicked_square = graphics.screen_to_board(location[0], location[1], board_flipped)

                    # Ignore clicks on the bars, after the game ends, or
                    # while the AI is thinking
                    if clicked_square is None or is_game_over() or not human_turn or ai_thinking:
                        continue

                    sq_selected, player_clicks = graphics.apply_square_click(
                        sq_selected, player_clicks, clicked_square
                    )

                    if len(player_clicks) == 2:
                        matched = graphics.match_click_move(valid_moves, player_clicks)
                        if matched is None:
                            # Not a legal pair: the second click starts a
                            # fresh selection rather than clearing it
                            player_clicks = player_clicks[1:]
                        elif matched.is_pawn_promotion:
                            promoting_move = matched  # wait for the picker
                        else:
                            commit_move(matched)
                            sq_selected = None
                            player_clicks = []

                # A click in the move-log panel
                else:
                    menu_btn, review_btn, prev_btn, next_btn, restart_btn, flip_btn = \
                        ui.get_control_button_rects(show_review=is_game_over())

                    if menu_btn.collidepoint(location):
                        return_to_menu = True
                        running = False

                    elif is_game_over() and review_btn.collidepoint(location):
                        # Review the finished game on an isolated copy, so the
                        # live position comes back untouched
                        promoting_move = None
                        outcome = run_review(
                            screen, clock, move_log_font, coord_font, bar_font,
                            _clone_game_for_review(gs)
                        )
                        screen = pg.display.get_surface() or screen
                        if outcome is None:
                            running = False

                    elif restart_btn.collidepoint(location):
                        reset_game()

                    elif flip_btn.collidepoint(location):
                        # Flipping swaps which colour Player 1 controls, so
                        # any in-flight search is now wrong
                        board_flipped = not board_flipped
                        invalidate_ai_search()
                        sq_selected = None
                        player_clicks = []

                    elif prev_btn.collidepoint(location):
                        promoting_move = None
                        undo_for_player()

                    elif next_btn.collidepoint(location):
                        promoting_move = None
                        invalidate_ai_search()
                        if len(undone_moves) > 0:
                            gs.make_move(undone_moves.pop())
                            move_made = True

                    else:
                        # A click on a notation line: jump there
                        promoting_move = None
                        target_index = ui.get_move_log_click_index(
                            location, len(gs.move_log), move_log_font,
                            show_review=is_game_over()
                        )

                        if target_index is not None and target_index < len(gs.move_log) + len(undone_moves):
                            target_len = target_index + 1
                            current_len = len(gs.move_log)

                            # Rewind to the target
                            if target_len < current_len:
                                invalidate_ai_search()
                                undo_half_moves(current_len - target_len)
                                move_made = True
                                move_unmake = True
                                move_to_unmake = undone_moves[-1]

                            # Replay forward to the target
                            elif target_len > current_len:
                                invalidate_ai_search()
                                for _ in range(target_len - current_len):
                                    gs.make_move(undone_moves.pop())
                                move_made = True

            elif e.type == pg.KEYDOWN:
                if e.key == pg.K_ESCAPE and promoting_move is not None:
                    promoting_move = None
                    sq_selected = None
                    player_clicks = []

                if e.key == pg.K_z and (e.mod & (pg.KMOD_META | pg.KMOD_CTRL)):  # undo
                    promoting_move = None
                    if len(gs.move_log) != 0:
                        undo_for_player()

                if e.key == pg.K_r and (e.mod & (pg.KMOD_META | pg.KMOD_CTRL)):  # restart
                    reset_game()

        # The AI's turn: start a search, then collect its result
        if (not is_game_over() and not move_made and not is_human_turn()
                and promoting_move is None):
            if not ai_thinking:
                ai_thinking = True
                start_ai_search(gs, search_generation, ai_result)
            elif ai_result.get('generation') == search_generation:
                ai_move_tuple: MoveTuple | None = ai_result.get('move')
                ai_result.clear()
                ai_thinking = False

                if ai_move_tuple is not None:
                    ai_move = board.Move.from_ai_tuple(ai_move_tuple, gs.board)
                    # Reuse the generated Move, so its notation metadata
                    # survives into the move log
                    matched = next((m for m in valid_moves if m == ai_move), ai_move)
                    commit_move(matched)

        if move_made:
            if move_unmake and move_to_unmake is not None:
                animation.animate_move(
                    move_to_unmake, screen, gs.board, clock, board_flipped, coord_font, move_unmake=True
                )
            elif len(gs.move_log) > 0:
                animation.animate_move(gs.move_log[-1], screen, gs.board, clock, board_flipped, coord_font)

            valid_moves = generate_legal(gs)

            # Stamp '#' on a mating move
            if gs.is_checkmate and len(gs.move_log) > 0:
                gs.move_log[-1].is_checkmate = True
                gs.move_log[-1].is_check = False

            move_made = False
            move_unmake = False
            move_to_unmake = None

        forced_result = ('0-1' if flag_fallen == 'w' else '1-0') if flag_fallen is not None else None

        graphics.draw_game_state(screen, gs, valid_moves, sq_selected, board_flipped, coord_font)
        ui.draw_player_bars(screen, gs, bar_font, board_flipped, vs_ai, ai_thinking, clocks)
        ui.draw_move_log(screen, gs, move_log_font, forced_result,
                         show_review=is_game_over(), can_redo=bool(undone_moves))

        # The promotion picker sits over the board
        if promoting_move is not None:
            ui.draw_promotion_menu(screen, promoting_move, board_flipped)

        # End-of-game overlays. These only draw — the end state itself is
        # `is_game_over()`, so no branch here can forget to record it.
        if gs.is_checkmate:
            ui.winning_animation(screen, gs, not gs.white_to_move, board_flipped)
        elif gs.is_stalemate:
            ui.stalemate_animation(screen, gs, board_flipped)

        pg.display.flip()

    return return_to_menu


def main() -> None:
    """Initialize pygame, then loop between the menus, the game and reviews."""
    pg.init()
    screen = pg.display.set_mode((config.WIDTH, config.HEIGHT))
    pg.display.set_caption('PyCheckmate')
    clock = pg.time.Clock()
    screen.fill(config.THEME['panel_bg'])

    move_log_font = config.font(16)
    coord_font = config.font(13, bold=True)
    title_font = config.font(52, bold=True)
    bar_font = config.font(17, bold=True)

    # Assets
    graphics.load_pieces_images()
    graphics.load_eval_icons()
    graphics.cache_coordinate_fonts(coord_font)

    # "Back" on the time-control screen and "Main Menu" mid-game both return
    # to the opponent menu rather than quitting
    while True:
        choice = run_main_menu(screen, clock, title_font, move_log_font)
        if choice is None:
            break

        if choice == 'analysis':
            # Import, review, then back to the import screen, so several
            # games can be analysed in a row
            quit_requested = False
            while True:
                imported = run_import_menu(screen, clock, title_font, move_log_font)
                if imported == 'quit':
                    quit_requested = True
                    break
                if imported == 'back':
                    break
                assert isinstance(imported, board.GameState)
                outcome = run_review(screen, clock, move_log_font, coord_font, bar_font, imported)
                screen = pg.display.get_surface() or screen
                if outcome is None:
                    quit_requested = True
                    break
            if quit_requested:
                break
            continue

        mode_key = run_time_control_menu(screen, clock, title_font, move_log_font)
        if mode_key is None:
            break
        if mode_key == ui.BACK_SENTINEL:
            continue

        return_to_menu = run_game(
            screen, clock, move_log_font, coord_font, bar_font, choice == 'ai', mode_key
        )
        screen = pg.display.get_surface() or screen
        if not return_to_menu:
            break

    pg.quit()


if __name__ == '__main__':
    main()
