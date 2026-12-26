"""The transposition table."""
import numpy as np
import pytest

from core.table import (
    EXACT,
    LOWER_BOUND,
    MATE,
    NO_ENTRY,
    UPPER_BOUND,
    Entry,
    create_table,
    find_entry,
    store_entry,
)

KEY = np.uint64(0xFEDCBA9876543210)


@pytest.mark.parametrize('entry', [
    Entry(move=1804, score=35, depth=7, bound=EXACT),
    Entry(move=0, score=-1250, depth=0, bound=UPPER_BOUND),
    Entry(move=0x6FFF, score=MATE - 3, depth=100, bound=LOWER_BOUND),
    Entry(move=1, score=-MATE + 4, depth=1, bound=EXACT),
])
def test_entry_comes_back(entry):
    table = create_table(1)
    store_entry(table, KEY, 0, 63, entry)
    assert find_entry(table, KEY, 0) == entry


def test_missing_key():
    table = create_table(1)
    assert find_entry(table, KEY, 0).bound == NO_ENTRY
    assert find_entry(table, np.uint64(0), 0).bound == NO_ENTRY
    store_entry(table, KEY, 0, 0, Entry(1, 2, 3, EXACT))
    same_slot = KEY ^ np.uint64(1 << 63)
    assert find_entry(table, same_slot, 0).bound == NO_ENTRY


def test_mate_distance_is_measured_from_the_reader():
    """Mate 2 plies after a position is mate in 5 seen at ply 3 and in 9 at ply 7."""
    table = create_table(1)
    store_entry(table, KEY, 3, 0, Entry(1, MATE - 5, 4, EXACT))
    assert find_entry(table, KEY, 7).score == MATE - 9
    store_entry(table, KEY, 3, 0, Entry(1, -MATE + 5, 4, EXACT))
    assert find_entry(table, KEY, 7).score == -MATE + 9


def test_deeper_entry_survives_only_its_own_search():
    table = create_table(1)
    store_entry(table, KEY, 0, 1, Entry(1, 10, 8, EXACT))
    store_entry(table, KEY, 0, 1, Entry(2, 20, 3, EXACT))
    assert find_entry(table, KEY, 0).depth == 8
    store_entry(table, KEY, 0, 2, Entry(2, 20, 3, EXACT))
    assert find_entry(table, KEY, 0).depth == 3


@pytest.mark.parametrize('megabytes', [1, 3, 64])
def test_size_is_a_power_of_two_within_the_limit(megabytes):
    table = create_table(megabytes)
    assert table.nbytes <= megabytes * 1024 * 1024 < table.nbytes * 2
    assert (len(table) & (len(table) - 1)) == 0
