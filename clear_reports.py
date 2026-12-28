"""Start over with no files, keeping the fund limits.

Nothing is lost: the whole database is first copied into `cleared/` inside the same
data folder, which `uat_paths.location` approved. Only then are the other tables
emptied, so a failed copy clears nothing.
"""

import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

import uat_paths

KEPT = "fund_limits"
FOLDER = "cleared"


def clear(path, now=None):
    """Empty every table but the limits. Returns the copy that was made."""
    path = Path(path)
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S-%f")
    folder = uat_paths.location(path.resolve().parent / FOLDER)
    folder.mkdir(exist_ok=True)
    copy = folder / f"{path.stem}-{stamp}{path.suffix}"
    if copy.exists():
        raise FileExistsError(copy.name)
    with closing(sqlite3.connect(path)) as db:
        with closing(sqlite3.connect(copy)) as target:
            db.backup(target)
        tables = [
            name
            for (name,) in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
            if name != KEPT and not name.startswith("sqlite_")
        ]
        with db:
            for name in tables:
                db.execute(f'DELETE FROM "{name}"')
    return copy
