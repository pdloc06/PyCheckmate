"""
The Texel tuner's EPD loader.

The fit is checked by its own held-out error, but the loader can be silently
wrong: a misparsed label flips a position's ground truth, and a sampling bug
that reads a prefix instead of a spread goes unnoticed because the fit still
runs and still prints numbers.
"""
from engine.tools.tune import EPD_BLOCK_SIZE, load_epd

# One real line from quiet-labeled.epd, and the pieces it should decode to.
SAMPLE = ('rn2kb1r/ppp1pp1p/2q3p1/3nN3/3P4/2N1P3/PPb2PPP/R1B1KB1R b KQkq -'
          ' c9 "0-1";')


def _write_epd(tmp_path, lines):
    """Write an EPD file of `lines` into `tmp_path` and return its path."""
    path = tmp_path / 'positions.epd'
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return str(path)


def test_load_epd_reads_the_position_and_its_label(tmp_path):
    """
    One line produces one position with the right result.

    The FEN has only four fields, as these files do, and the parser has to
    accept that rather than demand the clock fields.
    """
    groups = load_epd(_write_epd(tmp_path, [SAMPLE]), limit=None)
    positions, results = groups[0]
    assert len(positions) == len(results) == 1
    assert results[0] == 0.0                      # "0-1" is a Black win
    assert positions[0].white_to_move is False
    assert len(positions[0].white_pieces) == 14
    assert len(positions[0].black_pieces) == 15


def test_load_epd_maps_every_result_token(tmp_path):
    """
    All three labels decode, and a malformed line is skipped rather than
    fatal — one bad line in 725,000 must not cost the fit.
    """
    lines = [SAMPLE.replace('"0-1"', f'"{token}"')
             for token in ('1-0', '0-1', '1/2-1/2')]
    lines.append('not a fen at all c9 "1-0";')
    lines.append(SAMPLE.replace('"0-1"', '"*"'))     # unfinished game
    groups = load_epd(_write_epd(tmp_path, lines), limit=None)
    assert [r for _, results in groups for r in results] == [1.0, 0.0, 0.5]


def test_load_epd_groups_by_block_so_a_game_is_not_split(tmp_path):
    """
    Positions arrive in contiguous blocks, because the split works on whole
    groups — splitting positions would leak a game's answer across the cut.
    """
    groups = load_epd(_write_epd(tmp_path, [SAMPLE] * (EPD_BLOCK_SIZE * 2 + 5)),
                      limit=None)
    assert [len(positions) for positions, _ in groups] == [
        EPD_BLOCK_SIZE, EPD_BLOCK_SIZE, 5]


def test_load_epd_samples_across_the_whole_file(tmp_path):
    """
    A limit thins the file out rather than truncating it.

    The file may be ordered by source, so the first N lines would fit one
    corner of it. Marking each block by its result makes the spread visible.
    """
    tokens = ['1-0', '0-1', '1/2-1/2', '1-0', '0-1', '1/2-1/2']
    lines = []
    for token in tokens:
        lines += [SAMPLE.replace('"0-1"', f'"{token}"')] * EPD_BLOCK_SIZE
    groups = load_epd(_write_epd(tmp_path, lines), limit=EPD_BLOCK_SIZE * 2)

    assert len(groups) == 2
    assert sum(len(positions) for positions, _ in groups) == EPD_BLOCK_SIZE * 2
    # Blocks 0 and 3 of 6, so the second sample comes from the file's back half.
    assert [results[0] for _, results in groups] == [1.0, 1.0]

    # Asking for more than half the blocks is where truncation hides: a
    # stride-then-truncate sampler collapses to `lines[:limit]` here, leaving
    # the tail unreachable no matter which seed runs. Blocks 0, 1, 3, 4.
    groups = load_epd(_write_epd(tmp_path, lines), limit=EPD_BLOCK_SIZE * 4)
    assert [results[0] for _, results in groups] == [1.0, 0.0, 1.0, 0.0]
