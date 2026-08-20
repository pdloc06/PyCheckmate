"""
Static evaluation: scoring a position without searching it.

`evaluate()` answers "how good is this position for White, right now". The
sign is always from White's perspective; the search flips it for Black. It is
material plus piece-square tables, plus mobility, pawn structure, rook
activity, bishop and knight quality, king shelter, king-attacker pressure, and
a mop-up term for converting won pawnless endgames.

`evaluate()` must stay a pure function of the position, because `_EVAL_CACHE`
is keyed on the Zobrist key alone. Anything that varies independently of the
pieces belongs in the search — the 50-move clock is the live example, faded
toward a draw by `search._fade_toward_draw`.

Imports from `engine.board` and nothing else in the engine.
"""
from engine.board import (
    ALL_DIRECTIONS, BISHOP, BP, DIAGONAL_DIRECTIONS, EMPTY,
    GameState, KING, KNIGHT, KNIGHT_DELTAS, ORTHOGONAL_DIRECTIONS,
    PAWN, PIECE_TYPE, QUEEN, ROOK, WP,
)

# zobrist_key -> static score. The search revisits positions constantly
# (transpositions, re-searches, stand-pats) and the score never changes, so
# each position pays for the 64-square scan once. Nothing to invalidate:
# the cache outlives a search and is simply cleared when it grows too big.
_EVAL_CACHE: dict[int, int] = {}
_EVAL_CACHE_MAX = 1_000_000

# --- Evaluation constants ---
# Indexed by piece code (1-12); colours share a value. Empty and the kings are
# 0 so material scans can add unconditionally.
PIECE_VALUES: tuple[int, ...] = (
    0, 100, 320, 330, 500, 900, 0,   # empty, wP wN wB wR wQ wK
       100, 320, 330, 500, 900, 0,   # bP bN bB bR bQ bK
)

CHECKMATE_SCORE = 100_000
MATE_THRESHOLD = 90_000  # Scores beyond this are "mate in N" scores
DRAW_SCORE = 0

# --- Positional evaluation terms ---
# Two bishops cover both square colours, which is worth more than the sum.
BISHOP_PAIR_BONUS = 46

# --- Piece quality -----------------------------------------------------
# Without these, the evaluation knows nothing about minor pieces beyond
# mobility and the pair bonus.
#
# A bishop is "bad" in proportion to how many of its own pawns sit on its
# square colour: they block its diagonals and it can never defend them.
# Charged per pawn, so a bishop behind a fixed chain is heavily discounted.
BAD_BISHOP_PENALTY = 6

# An outpost is a square that is advanced, defended by a friendly pawn, and
# unreachable by any enemy pawn. The bonus is smaller than the term's
# reputation because it stacks with the PST, which already likes advanced
# central knights.
KNIGHT_OUTPOST_BONUS = 26
# Rows worth scoring (White's view, row 0 = rank 8): ranks 4-6. Further back
# is not an outpost; rank 7+ is usually a tactical accident.
OUTPOST_ROWS_WHITE = (2, 3, 4)
OUTPOST_ROWS_BLACK = (3, 4, 5)

# Rook activity. Semi-open file (own pawns gone) gives targets, open file
# gives the whole board, the 7th rank hits the pawn line and boxes the king.
# Without these the engine shuffles rooks on the back rank while it is
# squeezed.
ROOK_SEMI_OPEN_FILE_BONUS = 18
ROOK_OPEN_FILE_BONUS = 16
ROOK_ON_SEVENTH_BONUS = 8

# Mobility: a small bonus per square a piece can move to or capture on. The
# cure for losing by grind — cramped positions score worse, so the search
# prefers moves that give its own pieces room and deny the opponent's.
# Knights gain most per square (eight is their whole world); pawns and kings
# score nothing, since neither kind of freedom is an asset here.
MOBILITY_BONUS = (0, 0, 1, 4, 4, 4, 0)
MOBILITY_DIRECTIONS: dict[int, tuple[tuple[int, int], ...]] = {
    BISHOP: DIAGONAL_DIRECTIONS,
    ROOK: ORTHOGONAL_DIRECTIONS,
    QUEEN: ALL_DIRECTIONS,
}


def _rays_from(row: int, col: int, directions: tuple[tuple[int, int], ...]
               ) -> tuple[tuple[tuple[int, int], ...], ...]:
    """
    The on-board squares along each ray leaving (row, col), outward. Rays
    that leave the board immediately are dropped, so callers never see an
    empty ray.
    """
    rays = []
    for dr, dc in directions:
        ray = []
        r, c = row + dr, col + dc
        while 0 <= r < 8 and 0 <= c < 8:
            ray.append((r, c))
            r += dr
            c += dc
        if ray:
            rays.append(tuple(ray))
    return tuple(rays)


# Precomputed rays and knight hops for the mobility scan, which is the most
# expensive term here (~14% of search time). Almost all of that was the bounds
# test at every ray step, so the squares are enumerated once at import.
# Purely an optimization — identical squares, identical scores.
_MOBILITY_RAYS: dict[int, tuple[tuple[tuple[tuple[tuple[int, int], ...], ...], ...], ...]] = {
    piece_type: tuple(
        tuple(_rays_from(row, col, directions) for col in range(8))
        for row in range(8)
    )
    for piece_type, directions in MOBILITY_DIRECTIONS.items()
}
_KNIGHT_TARGETS: tuple[tuple[tuple[tuple[int, int], ...], ...], ...] = tuple(
    tuple(
        tuple((row + dr, col + dc) for dr, dc in KNIGHT_DELTAS
              if 0 <= row + dr < 8 and 0 <= col + dc < 8)
        for col in range(8)
    )
    for row in range(8)
)

# Doubled pawns blockade each other and cannot make passers; isolated pawns
# can never be defended by a pawn, so they tie a piece down.
DOUBLED_PAWN_PENALTY = 11
ISOLATED_PAWN_PENALTY = 12
# Indexed by row from White's view (row 1 = one step from promotion). Black
# indexes with the mirrored row, matching the PST convention.
PASSED_PAWN_BONUS = (0, 56, 16, -14, -18, -12, -6, 0)
# Per-pawn bonus for pawns sheltering the king (middlegame only)
KING_SHIELD_BONUS = 20
# King-attacker pressure (middlegame only). Count the ring squares around a
# king that the enemy attacks; the penalty is that count *squared* times this
# weight, so attackers massing hurt far more than the same attackers
# scattered. Squared because a mating attack is a threshold, not a sum of
# independent threats. Texel-fitted from a hand-set 3.
#
# Not cheap: `_king_zone_attack_count` is ~17% of NPS with queens on, halved
# from the naive "ask each ring square if it is attacked" form. Most of what
# remains is the list-of-lists board; bitboards would make it nearly free.
KING_ATTACKER_WEIGHT = 7

# --- Mop-up: converting a won pawnless endgame ---------------------------
# Material plus PST is *flat* in K+Q vs K — every safe queen move scores the
# same — so the search has no reason to shrink the enemy king's box, shuffles
# among equal moves, and drifts into the 50-move rule.
#
# The classical cure is two terms that make *progress* measurable rather than
# the position good: drive the losing king to the edge (it is mated at the
# rim) and walk the winning king toward it (basic mates need the king).
#
# Weights are in tenths, and were measured rather than taken from the
# textbook. The classic 4.7/1.6 is too quiet next to this evaluation's other
# endgame terms and leaves K+R vs K unconverted about 1 run in 12; 12.0/3.0
# converts 20/20 in both K+Q and K+R and, more importantly, halves the *worst*
# case. Its ceiling is ~111cp, well under the 400cp gate below, so it can
# never argue with material.
MOPUP_CORNER_WEIGHT = 120         # per unit of the losing king's center distance
MOPUP_KING_PROXIMITY_WEIGHT = 30  # per unit the kings are closer than 14 apart

# Only chase when the advantage is mateable: a lone minor cannot mate, and
# chasing there burns the 50-move clock on a drawn position. A rook's worth is
# the natural floor — it admits K+R, K+Q and K+B+N and excludes the rest.
MOPUP_MIN_ADVANTAGE = 400

# Center-manhattan distance: 0 on the middle four squares, 6 in the corners —
# exactly the gradient the flat evaluation is missing.
_CENTER_MANHATTAN: tuple[tuple[int, ...], ...] = tuple(
    tuple(max(3 - row, row - 4) + max(3 - col, col - 4) for col in range(8))
    for row in range(8)
)

# --- K+B+N vs K, the one mate that needs its own map ---------------------
# Every other basic mate works against any corner, so the symmetric table
# above suffices. Not this one: the bishop controls one square colour, so the
# mate exists only in the two corners of that colour. The wrong corner is not
# a slower win but no win at all — the king walks out.
#
# The gradient is Stockfish's `PushToCorners`, copied rather than invented. A
# plain corner-distance formula fails, because the gradient must also pull
# along the a1-h8 diagonal the bishop travels — which is why d4 and e5 score
# above e4 and d5.
#
# Indexed a1 = 0 through h8 = 63, peaking at a1 and h8 (both dark). A
# light-squared bishop mirrors the file, moving the peaks to h1 and a8.
_PUSH_TO_CORNERS: tuple[int, ...] = (
    6400, 6080, 5760, 5440, 5120, 4800, 4480, 4160,
    6080, 5760, 5440, 5120, 4800, 4480, 4160, 4480,
    5760, 5440, 4960, 4480, 4160, 3840, 4480, 4800,
    5440, 5120, 4480, 3840, 3520, 4160, 4800, 5120,
    5120, 4800, 4160, 3520, 3840, 4480, 5120, 5440,
    4800, 4480, 3840, 4160, 4480, 4960, 5440, 5760,
    4480, 4160, 4480, 4800, 5120, 5440, 5760, 6080,
    4160, 4480, 4800, 5120, 5440, 5760, 6080, 6400,
)
_PUSH_MIN, _PUSH_RANGE = 3520, 6400 - 3520

# Weight in tenths. Far louder than the mop-up terms above, deliberately: in
# K+B+N vs K nothing else competes with it, and the mate needs ~33 accurate
# moves against a 50-move budget, so a timid pull runs out the clock.
#
# Known limitation, measured: this fixes the *direction* but still does not
# convert reliably. Depths 4 and 6 never mate; depth 8 manages 4 of 6 seeds;
# depth 10 gets close but one seed still hit the 50-move rule. Finishing it
# needs the W-maneuver, which is a special-case driver rather than an
# evaluation term — a gradient cannot express "triangulate here". Left undone:
# lichess-bot answers such endings from the online tablebase anyway.
KBNK_CORNER_WEIGHT = 3000

# Identifies K+B+N exactly: with no pawns, 650 can only be bishop + knight
# (two bishops make 660, two knights 640, a rook 500).
KBNK_MATERIAL = 650


def _build_kbnk_pull(weight: int) -> tuple[tuple[tuple[int, ...], ...], ...]:
    """
    Precompute the corner pull for both bishop colours, in tenths of a pawn,
    so the hot path is a lookup. A function only so tuning can rebuild it.

    Parameters
    ----------
    weight : int
        Tenths of a centipawn to award at the best corner.

    Returns
    -------
    tuple
        Indexed `[bishop_square_colour][row][col]`, colour being
        `(row + col) & 1` — 1 is the dark colour the raw table peaks on.
    """
    return tuple(
        tuple(
            tuple(
                (_PUSH_TO_CORNERS[(7 - row) * 8 + (col if color else 7 - col)]
                 - _PUSH_MIN) * weight // _PUSH_RANGE
                for col in range(8)
            )
            for row in range(8)
        )
        for color in (0, 1)
    )


_KBNK_PULL = _build_kbnk_pull(KBNK_CORNER_WEIGHT)

# Piece-square tables, White's perspective, row 0 = rank 8. Values from
# Michniewski's "Simplified Evaluation Function". Black mirrors (row -> 7-row).
PST: dict[int, tuple[tuple[int, ...], ...]] = {
    PAWN: (
        (0, 0, 0, 0, 0, 0, 0, 0),
        (50, 50, 50, 50, 50, 50, 50, 50),
        (10, 10, 20, 30, 30, 20, 10, 10),
        (5, 5, 10, 25, 25, 10, 5, 5),
        (0, 0, 0, 20, 20, 0, 0, 0),
        (5, -5, -10, 0, 0, -10, -5, 5),
        (5, 10, 10, -20, -20, 10, 10, 5),
        (0, 0, 0, 0, 0, 0, 0, 0),
    ),
    KNIGHT: (
        (-50, -40, -30, -30, -30, -30, -40, -50),
        (-40, -20, 0, 0, 0, 0, -20, -40),
        (-30, 0, 10, 15, 15, 10, 0, -30),
        (-30, 5, 15, 20, 20, 15, 5, -30),
        (-30, 0, 15, 20, 20, 15, 0, -30),
        (-30, 5, 10, 15, 15, 10, 5, -30),
        (-40, -20, 0, 5, 5, 0, -20, -40),
        (-50, -40, -30, -30, -30, -30, -40, -50),
    ),
    BISHOP: (
        (-20, -10, -10, -10, -10, -10, -10, -20),
        (-10, 0, 0, 0, 0, 0, 0, -10),
        (-10, 0, 5, 10, 10, 5, 0, -10),
        (-10, 5, 5, 10, 10, 5, 5, -10),
        (-10, 0, 10, 10, 10, 10, 0, -10),
        (-10, 10, 10, 10, 10, 10, 10, -10),
        (-10, 5, 0, 0, 0, 0, 5, -10),
        (-20, -10, -10, -10, -10, -10, -10, -20),
    ),
    ROOK: (
        (0, 0, 0, 0, 0, 0, 0, 0),
        (5, 10, 10, 10, 10, 10, 10, 5),
        (-5, 0, 0, 0, 0, 0, 0, -5),
        (-5, 0, 0, 0, 0, 0, 0, -5),
        (-5, 0, 0, 0, 0, 0, 0, -5),
        (-5, 0, 0, 0, 0, 0, 0, -5),
        (-5, 0, 0, 0, 0, 0, 0, -5),
        (0, 0, 0, 5, 5, 0, 0, 0),
    ),
    QUEEN: (
        (-20, -10, -10, -5, -5, -10, -10, -20),
        (-10, 0, 0, 0, 0, 0, 0, -10),
        (-10, 0, 5, 5, 5, 5, 0, -10),
        (-5, 0, 5, 5, 5, 5, 0, -5),
        (0, 0, 5, 5, 5, 5, 0, -5),
        (-10, 5, 5, 5, 5, 5, 0, -10),
        (-10, 0, 5, 0, 0, 0, 0, -10),
        (-20, -10, -10, -5, -5, -10, -10, -20),
    ),
}

KING_MID_PST: tuple[tuple[int, ...], ...] = (
    (-30, -40, -40, -50, -50, -40, -40, -30),
    (-30, -40, -40, -50, -50, -40, -40, -30),
    (-30, -40, -40, -50, -50, -40, -40, -30),
    (-30, -40, -40, -50, -50, -40, -40, -30),
    (-20, -30, -30, -40, -40, -30, -30, -20),
    (-10, -20, -20, -20, -20, -20, -20, -10),
    (20, 20, 0, 0, 0, 0, 20, 20),
    (20, 30, 10, 0, 0, 10, 30, 20),
)

KING_END_PST: tuple[tuple[int, ...], ...] = (
    (-50, -40, -30, -20, -20, -30, -40, -50),
    (-30, -20, -10, 0, 0, -10, -20, -30),
    (-30, -10, 20, 30, 30, 20, -10, -30),
    (-30, -10, 30, 40, 40, 30, -10, -30),
    (-30, -10, 30, 40, 40, 30, -10, -30),
    (-30, -10, 20, 30, 30, 20, -10, -30),
    (-30, -30, 0, 0, 0, 0, -30, -30),
    (-50, -30, -30, -30, -30, -30, -30, -50),
)

# Tapered evaluation: phase-dependent terms blend between middlegame and
# endgame values as pieces come off, instead of flipping at a threshold.
# Phase is the fraction of non-pawn material left, scaled to 0-256 (integers,
# so the hot loop never touches floats). A hard threshold would make the score
# jump when one exchange crosses it, showing the search phantom swings for
# trades that change nothing.
PHASE_MAX = 256
# Both sides' full non-pawn complement.
PHASE_MATERIAL_MAX = 2 * (2 * 320 + 2 * 330 + 2 * 500 + 900)

# A passer promotes in an endgame but is often just a target with heavy
# pieces on. PASSED_PAWN_BONUS is the middlegame column; this is the endgame
# one.
PASSED_PAWN_BONUS_END = (0, 172, 128, 59, 29, 6, -1, 0)


def _has_major_material(gs: GameState) -> bool:
    """
    Does the side to move still own a piece that is not a pawn or the king?

    Null-move pruning is unsound in pawn-only endings (zugzwang), so the
    search disables it when this is False.
    """
    board = gs.board
    pieces = gs.white_pieces if gs.white_to_move else gs.black_pieces
    for row, col in pieces:
        if PIECE_TYPE[board[row][col]] not in (PAWN, KING):
            return True
    return False


def evaluate(gs: GameState) -> int:
    """
    Static evaluation of the position, from White's perspective.

    Material and piece-square tables, plus the positional terms: bishop pair,
    bad bishops, knight outposts, mobility, doubled/isolated pawns, passed
    pawns, rook files and the 7th rank, king shelter, king-attacker pressure,
    mop-up, and a hard zero on insufficient material. Phase-sensitive terms
    are tapered between middlegame and endgame values, so no single exchange
    steps the score.

    Memoized in `_EVAL_CACHE` by Zobrist key, so each position pays for the
    scan once.

    Parameters
    ----------
    gs : GameState
        The position. Checkmate and stalemate are the search's business — it
        sees the empty move list — not this function's.

    Returns
    -------
    int
        Centipawns; positive favors White.
    """
    # The score never changes, so a cache hit answers forever
    key = gs.zobrist_key
    cached = _EVAL_CACHE.get(key)
    if cached is not None:
        return cached

    # Dead-drawn material is exactly zero. The piece-count guard keeps this
    # free in normal positions.
    if len(gs.white_pieces) + len(gs.black_pieces) <= 4 and _insufficient_material(gs):
        if len(_EVAL_CACHE) >= _EVAL_CACHE_MAX:
            _EVAL_CACHE.clear()
        _EVAL_CACHE[key] = DRAW_SCORE
        return DRAW_SCORE

    board = gs.board
    score = 0
    non_pawn_material = 0
    white_bishops = 0
    black_bishops = 0
    # The king-attacker term below only fires against a side whose enemy has a
    # queen: a mating attack without one is rare and the ring scan is not free.
    white_queen = False
    black_queen = False
    white_pawns: list[tuple[int, int]] = []
    black_pawns: list[tuple[int, int]] = []
    # Per-file pawn extremes, for the passed-pawn test. Indexed col + 1 with
    # sentinel edge columns, so neighbour-file lookups need no bounds checks.
    # A white pawn is passed when no black pawn sits ahead of it (lower row)
    # on its own or an adjacent file.
    white_max_row = [-1] * 10
    black_min_row = [8] * 10
    # Pawns per file (same sentinel indexing): doubled/isolated and rook files
    white_file_pawns = [0] * 10
    black_file_pawns = [0] * 10
    white_rooks: list[tuple[int, int]] = []
    black_rooks: list[tuple[int, int]] = []
    # Knight and bishop squares. Both terms need the finished pawn picture,
    # so they are scored after these loops rather than inside them.
    white_knights: list[tuple[int, int]] = []
    black_knights: list[tuple[int, int]] = []
    white_bishop_squares: list[int] = []   # square colour, (row + col) & 1
    black_bishop_squares: list[int] = []
    # Own pawns per square colour, indexed by (row + col) & 1
    white_pawns_on: list[int] = [0, 0]
    black_pawns_on: list[int] = [0, 0]

    for row, col in gs.white_pieces:
        piece = board[row][col]
        piece_type = PIECE_TYPE[piece]
        if piece_type == KING:
            continue
        score += PIECE_VALUES[piece] + PST[piece_type][row][col]
        if piece_type == PAWN:
            white_pawns.append((row, col))
            white_file_pawns[col + 1] += 1
            white_pawns_on[(row + col) & 1] += 1
            if row > white_max_row[col + 1]:
                white_max_row[col + 1] = row
        else:
            non_pawn_material += PIECE_VALUES[piece]
            score += MOBILITY_BONUS[piece_type] * _mobility(board, row, col, piece_type, True)
            if piece_type == BISHOP:
                white_bishops += 1
                white_bishop_squares.append((row + col) & 1)
            elif piece_type == ROOK:
                white_rooks.append((row, col))
            elif piece_type == KNIGHT:
                white_knights.append((row, col))
            elif piece_type == QUEEN:
                white_queen = True

    for row, col in gs.black_pieces:
        piece = board[row][col]
        piece_type = PIECE_TYPE[piece]
        if piece_type == KING:
            continue
        # Mirror the table for Black
        score -= PIECE_VALUES[piece] + PST[piece_type][7 - row][col]
        if piece_type == PAWN:
            black_pawns.append((row, col))
            black_file_pawns[col + 1] += 1
            black_pawns_on[(row + col) & 1] += 1
            if row < black_min_row[col + 1]:
                black_min_row[col + 1] = row
        else:
            non_pawn_material += PIECE_VALUES[piece]
            score -= MOBILITY_BONUS[piece_type] * _mobility(board, row, col, piece_type, False)
            if piece_type == BISHOP:
                black_bishops += 1
                black_bishop_squares.append((row + col) & 1)
            elif piece_type == ROOK:
                black_rooks.append((row, col))
            elif piece_type == KNIGHT:
                black_knights.append((row, col))
            elif piece_type == QUEEN:
                black_queen = True

    if white_bishops >= 2:
        score += BISHOP_PAIR_BONUS
    if black_bishops >= 2:
        score -= BISHOP_PAIR_BONUS

    # Bad bishop: own pawns on its square colour are pawns it cannot defend
    # and diagonals it cannot use
    for square_colour in white_bishop_squares:
        score -= BAD_BISHOP_PENALTY * white_pawns_on[square_colour]
    for square_colour in black_bishop_squares:
        score += BAD_BISHOP_PENALTY * black_pawns_on[square_colour]

    # Knight outposts: advanced, pawn-defended, and unreachable by enemy pawns.
    #
    # A white knight is challenged by a black pawn arriving at (row-1, col+-1).
    # Black pawns only move to higher rows, so such a pawn must already sit at
    # or above that square — which `black_min_row` records per file. Mirrored
    # for Black.
    for row, col in white_knights:
        if row not in OUTPOST_ROWS_WHITE:
            continue
        defended = ((row + 1 < 8 and col > 0 and board[row + 1][col - 1] == WP)
                    or (row + 1 < 8 and col < 7 and board[row + 1][col + 1] == WP))
        if not defended:
            continue
        # Sentinel-padded, so col-1 and col+1 need no bounds checks
        if black_min_row[col] > row - 1 and black_min_row[col + 2] > row - 1:
            score += KNIGHT_OUTPOST_BONUS

    for row, col in black_knights:
        if row not in OUTPOST_ROWS_BLACK:
            continue
        defended = ((row - 1 >= 0 and col > 0 and board[row - 1][col - 1] == BP)
                    or (row - 1 >= 0 and col < 7 and board[row - 1][col + 1] == BP))
        if not defended:
            continue
        if white_max_row[col] < row + 1 and white_max_row[col + 2] < row + 1:
            score -= KNIGHT_OUTPOST_BONUS

    # Doubled and isolated pawns, judged per file
    for file_index in range(1, 9):
        count = white_file_pawns[file_index]
        if count:
            if count > 1:
                score -= DOUBLED_PAWN_PENALTY * (count - 1)
            if not white_file_pawns[file_index - 1] and not white_file_pawns[file_index + 1]:
                score -= ISOLATED_PAWN_PENALTY * count
        count = black_file_pawns[file_index]
        if count:
            if count > 1:
                score += DOUBLED_PAWN_PENALTY * (count - 1)
            if not black_file_pawns[file_index - 1] and not black_file_pawns[file_index + 1]:
                score += ISOLATED_PAWN_PENALTY * count

    # Rook activity: open/semi-open files and the 7th rank.
    for row, col in white_rooks:
        if not white_file_pawns[col + 1]:
            score += (ROOK_SEMI_OPEN_FILE_BONUS if black_file_pawns[col + 1]
                      else ROOK_OPEN_FILE_BONUS)
        if row == 1:
            score += ROOK_ON_SEVENTH_BONUS
    for row, col in black_rooks:
        if not black_file_pawns[col + 1]:
            score -= (ROOK_SEMI_OPEN_FILE_BONUS if white_file_pawns[col + 1]
                      else ROOK_OPEN_FILE_BONUS)
        if row == 6:
            score -= ROOK_ON_SEVENTH_BONUS

    # Phase: 256 with all non-pawn material on, 0 at kings and pawns only
    phase = min(PHASE_MAX, non_pawn_material * PHASE_MAX // PHASE_MATERIAL_MAX)
    end_phase = PHASE_MAX - phase

    for row, col in white_pawns:
        if (black_min_row[col] >= row
                and black_min_row[col + 1] >= row
                and black_min_row[col + 2] >= row):
            score += (PASSED_PAWN_BONUS[row] * phase
                      + PASSED_PAWN_BONUS_END[row] * end_phase) // PHASE_MAX

    for row, col in black_pawns:
        if (white_max_row[col] <= row
                and white_max_row[col + 1] <= row
                and white_max_row[col + 2] <= row):
            score -= (PASSED_PAWN_BONUS[7 - row] * phase
                      + PASSED_PAWN_BONUS_END[7 - row] * end_phase) // PHASE_MAX

    # King tables blend too: safety while attackers remain, centralization
    # once they are gone
    wk_row, wk_col = gs.white_king_location
    bk_row, bk_col = gs.black_king_location
    score += (KING_MID_PST[wk_row][wk_col] * phase
              + KING_END_PST[wk_row][wk_col] * end_phase) // PHASE_MAX
    score -= (KING_MID_PST[7 - bk_row][bk_col] * phase
              + KING_END_PST[7 - bk_row][bk_col] * end_phase) // PHASE_MAX

    # Pawn shield, scaled by phase: shelter matters as much as there are
    # attackers left to fear
    if phase:
        shield = (KING_SHIELD_BONUS * _pawn_shield(board, wk_row, wk_col, WP, -1)
                  - KING_SHIELD_BONUS * _pawn_shield(board, bk_row, bk_col, BP, 1))
        score += shield * phase // PHASE_MAX

        # King-attacker pressure: ring squares the enemy controls, squared.
        # A surrounded black king scores positive, a white one negative.
        if black_queen:
            w_danger = _king_zone_attack_count(
                board, wk_row, wk_col, gs.black_pieces, False)
        else:
            w_danger = 0
        if white_queen:
            b_danger = _king_zone_attack_count(
                board, bk_row, bk_col, gs.white_pieces, True)
        else:
            b_danger = 0
        danger = b_danger * b_danger - w_danger * w_danger
        score += danger * KING_ATTACKER_WEIGHT * phase // PHASE_MAX

    # Mop-up, gated on there being no pawns at all — the case where the
    # evaluation goes flat, and one already in hand from the loops above, so
    # the common case pays a single `if`.
    if not white_pawns and not black_pawns:
        white_material = sum(PIECE_VALUES[board[r][c]] for r, c in gs.white_pieces)
        black_material = sum(PIECE_VALUES[board[r][c]] for r, c in gs.black_pieces)
        advantage = white_material - black_material
        if advantage >= MOPUP_MIN_ADVANTAGE:
            loser_row, loser_col = bk_row, bk_col
            winner_material, loser_material = white_material, black_material
            winner_bishops = white_bishop_squares
            sign = 1
        elif -advantage >= MOPUP_MIN_ADVANTAGE:
            loser_row, loser_col = wk_row, wk_col
            winner_material, loser_material = black_material, white_material
            winner_bishops = black_bishop_squares
            sign = -1
        else:
            sign = 0
        if sign:
            proximity = 14 - (abs(wk_row - bk_row) + abs(wk_col - bk_col))
            if (loser_material == 0 and winner_material == KBNK_MATERIAL
                    and winner_bishops):
                # Aim at a corner this bishop covers, not the nearest one
                pull = _KBNK_PULL[winner_bishops[0]][loser_row][loser_col]
            else:
                pull = MOPUP_CORNER_WEIGHT * _CENTER_MANHATTAN[loser_row][loser_col]
            score += sign * (
                pull + MOPUP_KING_PROXIMITY_WEIGHT * proximity
            ) // 10

    if len(_EVAL_CACHE) >= _EVAL_CACHE_MAX:
        _EVAL_CACHE.clear()
    _EVAL_CACHE[key] = score
    return score


def _mobility(
    board: list[list[int]], row: int, col: int, piece_type: int, white: bool
) -> int:
    """
    Count the squares a knight or slider can move to or capture on.

    Pseudo-legal and cheap: pins and checks are the search's problem. A square
    counts if it is empty or holds an enemy; sliders stop at the first blocker
    and count it when capturable.

    Parameters
    ----------
    board : list of list of int
    row, col : int
        The piece's square.
    piece_type : int
        KNIGHT, BISHOP, ROOK or QUEEN — pawns and kings score no mobility.
    white : bool
        The piece's colour, which decides what counts as capturable.
    """
    count = 0
    if piece_type == KNIGHT:
        for r, c in _KNIGHT_TARGETS[row][col]:
            piece = board[r][c]
            # `0 < piece < 7` is the "is white" test
            if piece == EMPTY or (0 < piece < 7) != white:
                count += 1
    else:
        # Rays are precomputed and on-board: no bounds test needed
        for ray in _MOBILITY_RAYS[piece_type][row][col]:
            for r, c in ray:
                piece = board[r][c]
                if piece == EMPTY:
                    count += 1
                    continue
                if (0 < piece < 7) != white:
                    count += 1  # the blocker is capturable
                break
    return count


def _pawn_shield(
    board: list[list[int]], king_row: int, king_col: int, pawn: int, forward: int
) -> int:
    """
    Count friendly pawns sheltering a castled or home-rank king.

    The three files around the king, two ranks deep, at most one pawn per
    file — one step and two steps ahead shelter equally, but a doubled pawn
    must not count twice.

    Parameters
    ----------
    board : list of list of int
    king_row, king_col : int
        The king's square.
    pawn : int
        The friendly pawn code, WP or BP.
    forward : int
        Direction the shield extends: -1 White, +1 Black.

    Returns
    -------
    int
        0-3. Always 0 once the king has left its back two ranks: no shelter
        left to score.
    """
    if forward == -1 and king_row < 6:
        return 0
    if forward == 1 and king_row > 1:
        return 0

    count = 0
    for col in (king_col - 1, king_col, king_col + 1):
        if 0 <= col < 8:
            for step in (1, 2):
                row = king_row + forward * step
                if 0 <= row < 8 and board[row][col] == pawn:
                    count += 1
                    break  # one per file
    return count


def _king_zone_attack_count(
    board: list[list[int]], king_row: int, king_col: int,
    enemy_pieces: set[tuple[int, int]], enemy_is_white: bool
) -> int:
    """
    Count the ring squares around a king that an enemy piece attacks.

    Walks outward from the *attackers*, one pass over the enemy piece list,
    rather than asking each ring square whether it is attacked — the latter
    re-walks eight ray directions eight times and profiled at a quarter of the
    whole search. Same answer: a ring square counts once however many pieces
    bear on it, hence the set.

    Parameters
    ----------
    board : list of list of int
    king_row, king_col : int
        The king under scrutiny.
    enemy_pieces : set of (int, int)
        Squares of the side attacking this king.
    enemy_is_white : bool
        Whether that side is White; only the pawn capture direction cares.

    Returns
    -------
    int
        Distinct attacked ring squares, 0-8.
    """
    ring_set = _KING_RING_SET[king_row][king_col]
    attacked: set[tuple[int, int]] = set()
    pawn_forward = -1 if enemy_is_white else 1
    for pr, pc in enemy_pieces:
        dr_k = pr - king_row
        dc_k = pc - king_col
        ptype = PIECE_TYPE[board[pr][pc]]
        if ptype == ROOK or ptype == BISHOP or ptype == QUEEN:
            # A slider can only reach the 3x3 box if aligned with it: a rook
            # shares a rank or file, a bishop a diagonal. Most enemy pieces
            # bow out here, before a single ray is walked.
            orth = abs(dr_k) <= 1 or abs(dc_k) <= 1
            diag = abs(dr_k - dc_k) <= 2 or abs(dr_k + dc_k) <= 2
            if ptype == ROOK:
                if not orth:
                    continue
                dirs = ORTHOGONAL_DIRECTIONS
            elif ptype == BISHOP:
                if not diag:
                    continue
                dirs = DIAGONAL_DIRECTIONS
            else:
                if not (orth or diag):
                    continue
                dirs = ALL_DIRECTIONS
            for dr, dc in dirs:
                r, c = pr + dr, pc + dc
                while 0 <= r < 8 and 0 <= c < 8:
                    if (r, c) in ring_set:
                        attacked.add((r, c))
                    if board[r][c]:      # any piece blocks sight
                        break
                    r += dr
                    c += dc
        elif ptype == KNIGHT:
            for dr, dc in KNIGHT_DELTAS:
                sq = (pr + dr, pc + dc)
                if sq in ring_set:
                    attacked.add(sq)
        elif ptype == PAWN:
            for dc in (-1, 1):
                sq = (pr + pawn_forward, pc + dc)
                if sq in ring_set:
                    attacked.add(sq)
        else:  # enemy king
            for dr in (-1, 0, 1):
                for dc in (-1, 0, 1):
                    sq = (pr + dr, pc + dc)
                    if sq in ring_set:
                        attacked.add(sq)
    return len(attacked)


def _king_ring(row: int, col: int) -> list[tuple[int, int]]:
    """
    The 3, 5 or 8 squares surrounding a king, clipped to the board.

    The king's own square is excluded: an attack there is check, which the
    search handles. This term is about the enemy owning the shelter and
    escape squares.
    """
    return [(row + dr, col + dc)
            for dr in (-1, 0, 1) for dc in (-1, 0, 1)
            if (dr or dc) and 0 <= row + dr < 8 and 0 <= col + dc < 8]


# Every king square's ring, prebuilt as a frozenset: the attacker scan runs on
# most middlegame evals and would otherwise rebuild and rehash it every call.
_KING_RING_SET: tuple[tuple[frozenset[tuple[int, int]], ...], ...] = tuple(
    tuple(frozenset(_king_ring(r, c)) for c in range(8)) for r in range(8)
)


def _insufficient_material(gs: GameState) -> bool:
    """
    True when neither side can possibly deliver mate.

    The classic dead draws: K vs K, king and one minor against king (or king
    and one minor), and KNN vs K. A pawn, rook or queen keeps mate possible,
    as do a bishop pair and bishop + knight.

    Callers should pre-filter on piece count — above four this is never true.
    """
    board = gs.board
    white_minors: list[int] = []
    black_minors: list[int] = []

    for pieces, minors in ((gs.white_pieces, white_minors), (gs.black_pieces, black_minors)):
        for row, col in pieces:
            piece_type = PIECE_TYPE[board[row][col]]
            if piece_type == KING:
                continue
            if piece_type in (BISHOP, KNIGHT):
                minors.append(piece_type)
            else:
                return False  # a pawn, rook or queen can still mate

    if len(white_minors) <= 1 and len(black_minors) <= 1:
        return True
    # Two knights alone cannot force mate
    return ((white_minors == [KNIGHT, KNIGHT] and not black_minors)
            or (black_minors == [KNIGHT, KNIGHT] and not white_minors))
