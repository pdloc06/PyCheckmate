"""
Move generation: turning a position into the moves that are legal in it.

Two phases:

1. Generate pseudo-legal moves for each piece.
2. Filter them through pin and check logic so only legal moves survive.

These are free functions taking a `GameState`, not methods on it — that is what
keeps `engine.board` free of any import of this module. Attack detection stayed
in `board`, because pins and checks are properties of a position.

The caller picks the output shape with `for_ai`:

- `for_ai=False` returns `Move` objects, for the UI, SAN and the move log.
- `for_ai=True` returns 5-tuples `(start_row, start_col, end_row, end_col,
  move_type)` for the search, and skips threefold hashing — the search tracks
  repetition itself via Zobrist keys.
"""
from engine.board import (
    ALL_DIRECTIONS, BISHOP, BK, BP, BR,
    DIAGONAL_DIRECTIONS, EMPTY, GameState, KING, KNIGHT, Move,
    ORTHOGONAL_DIRECTIONS, PAWN, PIECE_TYPE, QUEEN, ROOK,
    WK, WP, WR, _KNIGHT_ATTACKS, _SLIDE_RAYS,
)

# The lightweight move format the search expands
MoveTuple = tuple[int, int, int, int, int]


def generate_legal(gs: GameState, for_ai: bool = False, captures_only: bool = False) -> list:
    """
    All legal moves in the current position.

    Parameters
    ----------
    for_ai : bool, optional
        False returns `Move` objects with notation and draw-rule enforcement;
        True returns 5-tuples and skips draw-rule hashing.
    captures_only : bool, optional
        Generate only noisy moves — captures, en passant, promotions — and
        never materialize quiet ones. The quiescence fast path. Ignored while
        in check, so an empty result still reliably means checkmate.

    Returns
    -------
    list of Move or list of tuple of int
    """
    moves = []
    gs.in_check, gs.pins, gs.checks = gs.check_pins_checks()
    king_row, king_col = (
        gs.white_king_location if gs.white_to_move else gs.black_king_location
    )

    if gs.in_check:
        captures_only = False  # in check the caller needs every evasion (see docstring)
        if len(gs.checks) == 1:  # Single check -> Block, capture, or evade
            moves = _all_pseudo_legal_moves(gs, for_ai=for_ai)
            check = gs.checks[0]
            check_row, check_col = check[0], check[1]
            piece_checking = gs.board[check_row][check_col]
            valid_squares = set()

            # A knight check cannot be blocked: capture it or move the king
            if PIECE_TYPE[piece_checking] == KNIGHT:
                valid_squares = {(check_row, check_col)}
            else:
                for i in range(1, 8):
                    valid_square = (king_row + check[2] * i, king_col + check[3] * i)
                    valid_squares.add(valid_square)
                    if valid_square == (check_row, check_col):
                        break

            # Drop moves that neither block, capture the checker, nor move the
            # king. En passant is the exception: the captured pawn sits beside
            # the landing square, so a capture of a just-pushed checking pawn
            # lands outside `valid_squares` yet still resolves the check.
            for i in range(len(moves) - 1, -1, -1):
                if for_ai:
                    start_row, start_col, end_row, end_col, move_type = moves[i]
                    if PIECE_TYPE[gs.board[start_row][start_col]] == KING:
                        continue
                    if move_type == 2 and (start_row, end_col) == (check_row, check_col):
                        continue
                    if (end_row, end_col) not in valid_squares:
                        del moves[i]
                else:
                    move = moves[i]
                    if PIECE_TYPE[move.piece_moved] == KING:
                        continue
                    if move.move_type == Move.EN_PASSANT and (move.start_row, move.end_col) == (check_row, check_col):
                        continue
                    if (move.end_row, move.end_col) not in valid_squares:
                        del moves[i]
        else:  # Double check -> King is strictly forced to move
            _king_moves(gs, king_row, king_col, moves, for_ai=for_ai)
    else:
        moves = _all_pseudo_legal_moves(gs, for_ai=for_ai, captures_only=captures_only)

    # En passant can expose a horizontal pin (two pawns leave the rank at
    # once), which the pin scan cannot see. Test it by playing the move. Runs
    # before the mate/stalemate check so an illegal one cannot pose as the
    # only escape.
    for i in range(len(moves) - 1, -1, -1):
        if for_ai:
            if moves[i][4] == 2:  # En Passant move type index
                undo_package = gs.make_ai_move(moves[i])
                # The move flipped the turn; flip back to scan our own king
                gs.white_to_move = not gs.white_to_move
                in_check, _, _ = gs.check_pins_checks()
                gs.white_to_move = not gs.white_to_move
                gs.unmake_ai_move(moves[i], undo_package)
                if in_check:
                    del moves[i]
        else:
            if moves[i].move_type == Move.EN_PASSANT:
                gs.make_move(moves[i], annotate=False)
                gs.white_to_move = not gs.white_to_move
                in_check, _, _ = gs.check_pins_checks()
                gs.white_to_move = not gs.white_to_move
                gs.unmake_move()
                if in_check:
                    del moves[i]

    # Checkmate stays reliable under captures_only, since being in check
    # generates the full evasion list. Stalemate does not: an empty
    # captures-only list just means no quiet moves were generated.
    if len(moves) == 0:
        if gs.in_check:
            gs.is_checkmate = True
        elif not captures_only:
            gs.is_stalemate = True
    else:
        gs.is_checkmate = False
        gs.is_stalemate = False

        # 50-move and threefold draws. Skipped for the AI: `make_ai_move`
        # keeps no such logs, and hashing the board per node would dominate.
        if not for_ai:
            current_state = gs.get_board_state()
            if gs.halfmove_clock >= 100 or gs.state_counts.get(current_state, 0) >= 3:
                gs.is_stalemate = True
                moves = []

    # SAN disambiguation: when two identical pieces can reach a square, name
    # the file, else the rank, else both
    if not for_ai and len(moves) > 0:
        move_map: dict[tuple, list[Move]] = {}
        for move in moves:
            if PIECE_TYPE[move.piece_moved] != PAWN:
                key = (move.piece_moved, move.end_row, move.end_col)
                if key not in move_map:
                    move_map[key] = []
                move_map[key].append(move)

        for key, matching_moves in move_map.items():
            if len(matching_moves) > 1:
                for move in matching_moves:
                    cols = [m.start_col for m in matching_moves]
                    if cols.count(move.start_col) == 1:
                        move.disambiguation = Move.COLS_TO_FILES[move.start_col]
                    else:
                        rows = [m.start_row for m in matching_moves]
                        if rows.count(move.start_row) == 1:
                            move.disambiguation = Move.ROWS_TO_RANKS[move.start_row]
                        else:
                            move.disambiguation = (
                                Move.COLS_TO_FILES[move.start_col] + Move.ROWS_TO_RANKS[move.start_row]
                            )

    return moves

def _all_pseudo_legal_moves(gs: GameState, for_ai: bool = False, captures_only: bool = False) -> list:
    """Pseudo-legal moves for every piece of the side to move."""
    possible_moves: list = []
    active_pieces: set[tuple[int, int]] = gs.white_pieces if gs.white_to_move else gs.black_pieces
    board = gs.board

    for row, col in active_pieces:
        piece_type = PIECE_TYPE[board[row][col]]
        _MOVE_FUNCTIONS[piece_type](gs, row, col, possible_moves, for_ai, captures_only)
        if piece_type == KING and not captures_only:  # castling is never a capture
            _castle_moves(gs, row, col, possible_moves, for_ai)
    return possible_moves


def _pawn_moves(
        gs: GameState, row: int, col: int, possible_moves: list,
        for_ai: bool = False, captures_only: bool = False
) -> None:
    """Pseudo-legal pawn moves: pushes, captures, en passant, promotions."""
    move_amount = -1 if gs.white_to_move else 1
    start_row = 6 if gs.white_to_move else 1
    back_row = 0 if gs.white_to_move else 7
    _is_back_row = row + move_amount == back_row

    piece_pinned = False
    pin_direction: tuple[int, int] | tuple[()] = ()
    if (row, col) in gs.pins:
        piece_pinned = True
        pin_direction = gs.pins[(row, col)]

    def _add_move(end_row: int, end_col: int) -> None:
        if _is_back_row:
            if for_ai:
                # One move per promotion piece: 3=Q, 4=R, 5=B, 6=N
                for m_type in (3, 4, 5, 6):
                    possible_moves.append((row, col, end_row, end_col, m_type))
            else:
                for piece in ['Q', 'R', 'B', 'N']:
                    possible_moves.append(
                        Move.promotion(
                            (row, col), (end_row, end_col),
                            gs.board, promotion_piece=piece
                        )
                    )
        else:
            if for_ai:
                possible_moves.append((row, col, end_row, end_col, 0))
            else:
                possible_moves.append(
                    Move.normal((row, col), (end_row, end_col), gs.board)
                )

    # Pushes are quiet, except a push to the back row: that is a promotion,
    # so it is noisy enough for a captures-only caller
    if gs.board[row + move_amount][col] == EMPTY and (not captures_only or _is_back_row):
        if not piece_pinned or pin_direction == (-1, 0) or pin_direction == (1, 0):
            _add_move(row + move_amount, col)
            if row == start_row and gs.board[row + 2 * move_amount][col] == EMPTY:
                if for_ai:
                    possible_moves.append((row, col, row + 2 * move_amount, col, 0))
                else:
                    possible_moves.append(
                        Move.normal((row, col), (row + 2 * move_amount, col), gs.board)
                    )

    for col_offset in (-1, 1):
        new_col = col + col_offset
        if 0 <= new_col < 8:
            if not piece_pinned or pin_direction == (move_amount, col_offset):
                end_piece = gs.board[row + move_amount][new_col]
                enemy_lo, enemy_hi = (BP, BK) if gs.white_to_move else (WP, WK)
                if enemy_lo <= end_piece <= enemy_hi:
                    _add_move(row + move_amount, new_col)

                if (row + move_amount, new_col) == gs.enpassant_possible:
                    if for_ai:
                        possible_moves.append((row, col, row + move_amount, new_col, 2))
                    else:
                        possible_moves.append(
                            Move.en_passant((row, col), (row + move_amount, new_col), gs.board)
                        )

def _rook_moves(
        gs: GameState, row: int, col: int, possible_moves: list,
        for_ai: bool = False, captures_only: bool = False
) -> None:
    """Pseudo-legal rook moves."""
    _sliding_moves(gs, row, col, possible_moves, ORTHOGONAL_DIRECTIONS, for_ai, captures_only)

def _bishop_moves(
        gs: GameState, row: int, col: int, possible_moves: list,
        for_ai: bool = False, captures_only: bool = False
) -> None:
    """Pseudo-legal bishop moves."""
    _sliding_moves(gs, row, col, possible_moves, DIAGONAL_DIRECTIONS, for_ai, captures_only)

def _queen_moves(
        gs: GameState, row: int, col: int, possible_moves: list,
        for_ai: bool = False, captures_only: bool = False
) -> None:
    """Pseudo-legal queen moves: rook plus bishop."""
    _rook_moves(gs, row, col, possible_moves, for_ai, captures_only)
    _bishop_moves(gs, row, col, possible_moves, for_ai, captures_only)

def _sliding_moves(
        gs: GameState,
        row: int,
        col: int,
        possible_moves: list,
        directions: tuple[tuple[int, int], ...],
        for_ai: bool = False,
        captures_only: bool = False
) -> None:
    """Walk each ray outward until it hits a piece or the edge."""
    piece_pinned = False
    pin_direction: tuple[int, int] | tuple[()] = ()
    if (row, col) in gs.pins:
        piece_pinned = True
        pin_direction = gs.pins[(row, col)]

    board = gs.board
    enemy_lo, enemy_hi = (BP, BK) if gs.white_to_move else (WP, WK)
    rays = _SLIDE_RAYS[row][col]

    for d in directions:
        # A pinned piece may only move along the pin ray
        if piece_pinned and pin_direction != (d[0], d[1]) and pin_direction != (-d[0], -d[1]):
            continue

        # Precomputed ray (board._SLIDE_RAYS): same squares, same order
        for end_row, end_col in rays[d]:
            end_piece = board[end_row][end_col]
            if end_piece == EMPTY:
                # Quiet slide: captures-only callers skip the append but
                # keep walking, since a capture may lie further along
                if not captures_only:
                    if for_ai:
                        possible_moves.append((row, col, end_row, end_col, 0))
                    else:
                        possible_moves.append(Move.normal((row, col), (end_row, end_col), board))
            elif enemy_lo <= end_piece <= enemy_hi:
                if for_ai:
                    possible_moves.append((row, col, end_row, end_col, 0))
                else:
                    possible_moves.append(Move.normal((row, col), (end_row, end_col), board))
                break
            else:
                break

def _knight_moves(
        gs: GameState, row: int, col: int, possible_moves: list,
        for_ai: bool = False, captures_only: bool = False
) -> None:
    """Pseudo-legal knight moves."""
    # A pinned knight can never move: no knight hop stays on a ray
    if (row, col) in gs.pins:
        return

    board = gs.board
    enemy_lo, enemy_hi = (BP, BK) if gs.white_to_move else (WP, WK)

    for end_row, end_col in _KNIGHT_ATTACKS[row][col]:
        end_piece = board[end_row][end_col]
        if (enemy_lo <= end_piece <= enemy_hi) or (end_piece == EMPTY and not captures_only):
            if for_ai:
                possible_moves.append((row, col, end_row, end_col, 0))
            else:
                possible_moves.append(Move.normal((row, col), (end_row, end_col), board))

def _king_moves(
        gs: GameState, row: int, col: int, possible_moves: list,
        for_ai: bool = False, captures_only: bool = False
) -> None:
    """King steps to adjacent squares that are not attacked."""
    board = gs.board
    enemy_lo, enemy_hi = (BP, BK) if gs.white_to_move else (WP, WK)

    for d in ALL_DIRECTIONS:
        end_row = row + d[0]
        end_col = col + d[1]
        if 0 <= end_row < 8 and 0 <= end_col < 8:
            end_piece = board[end_row][end_col]
            # Test captures-only first, so quiet squares skip the attack scan
            if (enemy_lo <= end_piece <= enemy_hi) or (end_piece == EMPTY and not captures_only):
                if not gs.is_square_attacked(end_row, end_col):
                    if for_ai:
                        possible_moves.append((row, col, end_row, end_col, 0))
                    else:
                        possible_moves.append(Move.normal((row, col), (end_row, end_col), board))

def _castle_moves(gs: GameState, row: int, col: int, possible_moves: list, for_ai: bool = False) -> None:
    """
    Castling moves, if legal.

    Both colours share one implementation — they differ only by home rank.
    A wing needs its right intact, empty squares between king and rook, the
    rook still home, and the king's path (its square plus the two it crosses)
    unattacked.
    """
    if gs.white_to_move:
        home, rook = 7, WR
        home_square = gs.WHITE_KING_HOME_SQUARE
        king_side, queen_side = gs.white_castle_king_side, gs.white_castle_queen_side
    else:
        home, rook = 0, BR
        home_square = gs.BLACK_KING_HOME_SQUARE
        king_side, queen_side = gs.black_castle_king_side, gs.black_castle_queen_side

    if (row, col) != home_square:
        return
    board = gs.board

    if (
        king_side
        and board[home][5] == EMPTY and board[home][6] == EMPTY
        and board[home][7] == rook
        and gs.squares_safe_for_castle([(home, 4), (home, 5), (home, 6)])
    ):
        if for_ai:
            possible_moves.append((home, 4, home, 6, 1))
        else:
            possible_moves.append(Move.castle((home, 4), (home, 6), board))

    if (
        queen_side
        and board[home][1] == EMPTY and board[home][2] == EMPTY and board[home][3] == EMPTY
        and board[home][0] == rook
        and gs.squares_safe_for_castle([(home, 4), (home, 3), (home, 2)])
    ):
        if for_ai:
            possible_moves.append((home, 4, home, 2, 1))
        else:
            possible_moves.append(Move.castle((home, 4), (home, 2), board))


# Dispatch keyed by the 1-6 piece-type index. A module constant, not a dict of
# bound methods rebuilt per `GameState`.
_MOVE_FUNCTIONS = {
    PAWN: _pawn_moves,
    ROOK: _rook_moves,
    BISHOP: _bishop_moves,
    KNIGHT: _knight_moves,
    QUEEN: _queen_moves,
    KING: _king_moves,
}
