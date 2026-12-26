"""Where Numba stores compiled code, and when that code is thrown away."""
import hashlib
import shutil
from pathlib import Path
from typing import Any, cast

import numba

PACKAGE_DIR = Path(__file__).resolve().parent
CACHE_ROOT = PACKAGE_DIR.parent / '.numba_cache'
FOLDERS_TO_KEEP = 3


# Numba creates its settings at import time, where mypy cannot see them
numba_config = cast(Any, numba.config)


def cache_fingerprint() -> str:
    """
    Hash the source of every module, and whether bounds checks are on.

    Numba's cache ignores that setting, so in a shared folder a checked run
    would reuse unchecked code.
    """
    digest = hashlib.sha256(b'checked' if numba_config.BOUNDSCHECK else b'')
    for path in sorted(PACKAGE_DIR.glob('*.py')):
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:16]


def use_package_cache() -> None:
    """
    Point Numba at a cache folder that belongs to the current source.

    Any edit to the package selects a new, empty folder, so stale machine code
    can never run. Only the most recent folders are kept.
    """
    folder = CACHE_ROOT / cache_fingerprint()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        folder.touch()
        by_age = sorted(CACHE_ROOT.iterdir(), key=lambda path: path.stat().st_mtime, reverse=True)
    except OSError:
        # Read-only checkout or a concurrent cleanup: Numba picks its own place
        return
    numba_config.CACHE_DIR = str(folder)
    for old_folder in by_age[FOLDERS_TO_KEEP:]:
        shutil.rmtree(old_folder, ignore_errors=True)
