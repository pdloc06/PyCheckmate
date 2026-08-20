"""
PGN and SAN import, for the game-review feature.

A PGN file is a header of `[Tag "Value"]` pairs plus movetext: moves in SAN
("Nf3", "exd5"), decorated with move numbers, `{comments}`, `(variations)`,
`$n` glyphs and a result.

This module strips the decoration to mainline SAN tokens and resolves each one
against the engine's own move generator — a SAN string is *matched* against the
`Move` objects `generate_legal()` already produces rather than re-implementing
the rules. Every accepted move is legal by construction, and ambiguity is
detected for free.

Pure stdlib, like the rest of `engine/`.
"""
import re

from engine.board import GameState, INT_TO_CODE, Move
from engine.movegen import generate_legal

# One `[Tag "Value"]` header pair
_TAG_RE = re.compile(r'^\s*\[(\w+)\s+"(.*)"\]\s*$')
# `{...}` comments may span lines, hence DOTALL
_COMMENT_RE = re.compile(r'\{.*?\}', re.DOTALL)
# Numeric Annotation Glyphs like $14
_NAG_RE = re.compile(r'\$\d+')
# Move numbers: "1." for White, "1..." when Black's move follows a comment
_MOVE_NUMBER_RE = re.compile(r'\d+\.(?:\.\.)?')
# Game-result markers that terminate the movetext
_RESULTS = frozenset({'1-0', '0-1', '1/2-1/2', '*'})

# A non-castling SAN token, suffixes already stripped: optional piece letter,
# optional file/rank disambiguation, optional 'x', destination, promotion.
_SAN_RE = re.compile(r'^([KQRBN])?([a-h])?([1-8])?(x)?([a-h][1-8])(?:=?([QRBN]))?$')


class PgnError(ValueError):
    """Raised when a PGN or SAN string cannot be resolved into legal moves."""


def looks_like_fen(text: str) -> bool:
    """
    Is this imported string a FEN rather than a PGN?

    A FEN is one line whose first field packs eight ranks separated by seven
    '/' characters. Nothing in movetext looks like that, so it is a reliable
    discriminator for the import screen.
    """
    stripped = text.strip()
    if '\n' in stripped:
        return False
    fields = stripped.split()
    return len(fields) >= 4 and fields[0].count('/') == 7


def parse_pgn(text: str) -> tuple[str | None, list[str]]:
    """
    Split a PGN into its optional FEN header and mainline SAN tokens.

    Parameters
    ----------
    text : str
        Full PGN; headers are optional and bare movetext is accepted.

    Returns
    -------
    tuple of (str or None, list of str)
        The `[FEN "..."]` start position (None means the standard one) and the
        mainline SAN tokens in order.
    """
    headers: dict[str, str] = {}
    movetext_lines: list[str] = []
    for line in text.splitlines():
        tag = _TAG_RE.match(line)
        if tag:
            headers[tag.group(1)] = tag.group(2)
        elif not line.lstrip().startswith('%'):  # PGN escape lines
            movetext_lines.append(line)

    movetext = ' '.join(movetext_lines)
    movetext = _COMMENT_RE.sub(' ', movetext)
    movetext = _strip_variations(movetext)
    movetext = _NAG_RE.sub(' ', movetext)
    movetext = _MOVE_NUMBER_RE.sub(' ', movetext)

    tokens = [
        token for token in movetext.split()
        if token not in _RESULTS and token.strip('.')  # drop stray ellipses
    ]
    return headers.get('FEN'), tokens


def _strip_variations(text: str) -> str:
    """Strip `(...)` variation blocks, which may nest."""
    kept: list[str] = []
    depth = 0
    for char in text:
        if char == '(':
            depth += 1
        elif char == ')':
            depth = max(0, depth - 1)
        elif depth == 0:
            kept.append(char)
    return ''.join(kept)


def san_to_move(gs: GameState, san: str, valid_moves: list[Move] | None = None) -> Move:
    """
    Resolve one SAN token against the position's legal moves.

    Parameters
    ----------
    gs : GameState
        The position the move is played in.
    san : str
        A token like 'Nf3', 'exd5', 'O-O', 'e8=Q+', 'Rad1'.
    valid_moves : list of Move, optional
        Pre-generated legal moves, when the caller already has them.

    Raises
    ------
    PgnError
        Unreadable, illegal, or ambiguous token.
    """
    if valid_moves is None:
        valid_moves = generate_legal(gs)

    # Check, mate and annotation marks carry no move identity
    token = san.strip()
    while token and token[-1] in '+#!?':
        token = token[:-1]

    if token in ('O-O', '0-0'):
        matches = [m for m in valid_moves if m.is_castle_move and m.end_col > m.start_col]
    elif token in ('O-O-O', '0-0-0'):
        matches = [m for m in valid_moves if m.is_castle_move and m.end_col < m.start_col]
    else:
        parsed = _SAN_RE.match(token)
        if parsed is None:
            raise PgnError(f'Unreadable move: {san!r}')
        piece, file_hint, rank_hint, _, dest, promo = parsed.groups()
        piece = piece or 'P'
        end_row = Move.RANKS_TO_ROWS[dest[1]]
        end_col = Move.FILES_TO_COLS[dest[0]]

        matches = []
        for move in valid_moves:
            if move.is_castle_move or INT_TO_CODE[move.piece_moved][1] != piece:
                continue
            if (move.end_row, move.end_col) != (end_row, end_col):
                continue
            if file_hint and Move.COLS_TO_FILES[move.start_col] != file_hint:
                continue
            if rank_hint and Move.ROWS_TO_RANKS[move.start_row] != rank_hint:
                continue
            # One Move per promotion choice, so the letter is part of the
            # move's identity
            if move.is_pawn_promotion != bool(promo):
                continue
            if promo and move.promotion_piece != promo:
                continue
            matches.append(move)

    if not matches:
        raise PgnError(f'Illegal move in this position: {san!r}')
    if len(matches) > 1:
        raise PgnError(f'Ambiguous move: {san!r}')
    return matches[0]


def game_from_pgn(text: str) -> GameState:
    """
    Replay a PGN's mainline into a fresh GameState.

    Every move goes through `make_move()`, so the `move_log` carries full
    notation metadata — disambiguation, check marks — exactly as if the game
    had been played in the UI.

    Raises
    ------
    PgnError
        A token that resolves to no legal move.
    ValueError
        An invalid `[FEN "..."]` header.
    """
    start_fen, tokens = parse_pgn(text)
    gs = GameState.from_fen(start_fen) if start_fen else GameState()
    if not tokens and start_fen is None:
        raise PgnError('No moves found in PGN')

    for token in tokens:
        move = san_to_move(gs, token, generate_legal(gs))
        gs.make_move(move)

    # Refresh the terminal flags and stamp '#' on a mating final move, as the
    # game loop does after each move
    generate_legal(gs)
    if gs.is_checkmate and gs.move_log:
        gs.move_log[-1].is_checkmate = True
        gs.move_log[-1].is_check = False
    return gs
