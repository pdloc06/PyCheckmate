"""Where Numba stores compiled code, and when that code is thrown away."""
import hashlib
import shutil
from pathlib import Path

import numba

PACKAGE_DIR = Path(__file__).resolve().parent
CACHE_ROOT = PACKAGE_DIR.parent / '.numba_cache'
FOLDERS_TO_KEEP = 3


def source_fingerprint() -> str:
    """Hash the source of every module in the package."""
    digest = hashlib.sha256()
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
    folder = CACHE_ROOT / source_fingerprint()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        folder.touch()
        by_age = sorted(CACHE_ROOT.iterdir(), key=lambda path: path.stat().st_mtime, reverse=True)
    except OSError:
        # Read-only checkout or a concurrent cleanup: Numba picks its own place
        return
    numba.config.CACHE_DIR = str(folder)
    for old_folder in by_age[FOLDERS_TO_KEEP:]:
        shutil.rmtree(old_folder, ignore_errors=True)
