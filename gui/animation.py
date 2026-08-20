"""Sliding piece animations: a piece glides from its start square to its end."""
import pygame as pg
import config
from engine.board import EMPTY, INT_TO_CODE, Move
from gui import graphics


def animate_move(
    move: Move,
    screen: pg.Surface,
    board: list[list[int]],
    clock: pg.time.Clock,
    board_flipped: bool,
    coord_font: pg.font.Font,
    move_unmake: bool = False
) -> None:
    """
    Slide a move across the board.

    Parameters
    ----------
    move : Move
        The move to animate.
    screen : pygame.Surface
    board : list of list of int
        The board to redraw under the sliding piece.
    clock : pygame.time.Clock
        Regulates the framerate.
    board_flipped : bool
    coord_font : pygame.font.Font
    move_unmake : bool, optional
        Run the animation backwards, for an undo.
    """
    # An undo runs the same slide backwards
    if move_unmake:
        anim_start_row, anim_start_col = move.end_row, move.end_col
        anim_end_row, anim_end_col = move.start_row, move.start_col
        erase_row, erase_col = move.start_row, move.start_col
    else:
        anim_start_row, anim_start_col = move.start_row, move.start_col
        anim_end_row, anim_end_col = move.end_row, move.end_col
        erase_row, erase_col = move.end_row, move.end_col

    # Pixel positions, flip and bar offset included
    start_x, start_y = graphics.board_to_screen(anim_start_row, anim_start_col, board_flipped)
    end_x, end_y = graphics.board_to_screen(anim_end_row, anim_end_col, board_flipped)

    row_distance = abs(anim_end_row - anim_start_row)
    col_distance = abs(anim_end_col - anim_start_col)

    frames_per_square = 5
    frame_count = (row_distance + col_distance) * frames_per_square

    if frame_count == 0:
        return  # nothing to animate

    # The vacated square never moves, so compute it once
    erase_x, erase_y = graphics.board_to_screen(erase_row, erase_col, board_flipped)
    erase_square = pg.Rect(erase_x, erase_y, config.SQ_SIZE, config.SQ_SIZE)
    erase_color = config.board_colors[(erase_row + erase_col) % 2]

    for frame in range(frame_count + 1):
        x = start_x + (end_x - start_x) * frame / frame_count
        y = start_y + (end_y - start_y) * frame / frame_count

        # Redraw the board beneath
        graphics.draw_board(screen, coord_font, board_flipped)
        graphics.draw_pieces(screen, board, board_flipped)

        # Clear the square being left
        pg.draw.rect(screen, erase_color, erase_square)

        # Keep the captured piece visible until it is overwritten.
        # config.IMAGES is keyed by the two-char code, hence the conversion.
        if not move_unmake and move.piece_captured != EMPTY:
            captured_image = config.IMAGES[INT_TO_CODE[move.piece_captured]]
            if move.is_enpassant_move:
                ep_x, ep_y = graphics.board_to_screen(move.start_row, move.end_col, board_flipped)
                enpassant_square = pg.Rect(ep_x, ep_y, config.SQ_SIZE, config.SQ_SIZE)
                screen.blit(captured_image, enpassant_square)
            else:
                screen.blit(captured_image, erase_square)

        # The moving piece, at its interpolated position
        moved_image = config.IMAGES[INT_TO_CODE[move.piece_moved]]
        screen.blit(moved_image, pg.Rect(x, y, config.SQ_SIZE, config.SQ_SIZE))

        pg.display.flip()
        clock.tick(config.ANIMATION_FPS)
