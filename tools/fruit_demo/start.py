"""Open the findings page on the nine daily demo files. One command:

    .\\.venv\\Scripts\\python.exe -B tools\\fruit_demo\\start.py

Starts the same secured server as desk_start.py on a new, empty demo folder. The
files are loaded from the page, from demo/showcase with a button. Never opens or
writes a real data folder.
"""

import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
MARKER = "fruit-demo"  # the page offers the demo files only where this file is


def empty(home, *, demo=True):
    """A new, empty synthetic home. Returns the database path."""
    import desk_storage
    import uat_paths

    home = Path(home).resolve()
    if "realuat" in (p.lower() for p in home.parts):
        raise SystemExit("never a real data folder")
    uat_paths.location(home)
    desk_storage.guard_uat(home)
    if home.exists() and any(home.iterdir()):
        raise SystemExit("home must be new or empty")
    home.mkdir(parents=True, exist_ok=True)
    if demo:
        (home / MARKER).write_text("synthetic\n", encoding="utf8")
    return home / "bank-imports.sqlite"


def main(argv=None):
    parser = argparse.ArgumentParser(prog="start.py", allow_abbrev=False)
    parser.add_argument("--port", type=int, default=8612)
    parser.add_argument(
        "--empty", action="store_true", help="no demo files; upload your own test files"
    )
    args = parser.parse_args(argv)
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if not local:
        print("demo rejected · LOCALAPPDATA")
        return 1
    os.environ["DESK_ENV"] = "UAT"
    base = Path(local).resolve() / "InvestmentDeskAI" / "Demo-Fruit"
    # A new folder every start, so the page opens empty. Nothing is deleted.
    home = base / time.strftime("%Y%m%d-%H%M%S") / "Home"
    path = empty(home, demo=not args.empty)
    os.environ["DESK_HOME"] = str(path.parent)
    os.environ["DESK_ENTRY"] = "business"
    import desk_start

    return desk_start.main(["--port", str(args.port)])


if __name__ == "__main__":
    sys.exit(main())
