"""Load the daily holdings files from one local folder, by the date inside each file.

The folder is chosen once and kept beside the database. A file already loaded is
recognised by its content, so the folder can keep every day. Imports go through the
normal preview and commit; the button replaces the approval screen, with the market
observation time recorded as unknown.
"""

from hashlib import sha256
from pathlib import Path

import imports
import rights
import uat_paths

ROOT = Path(__file__).resolve().parent
SETTING = "import-folder.txt"
DEMO_MARKER = "fruit-demo"  # written only by tools/fruit_demo/start.py
LIMIT = 2 * 1024 * 1024  # the same limit as a manual upload


def safe(folder):
    """A local folder that passes the data-location check. Raises ValueError(code)."""
    real = uat_paths.location(folder)
    if not real.is_dir():
        raise ValueError("missing")
    return real


# Invented funds and numbers, built by tools/fruit_demo/build.py --showcase.
DEMO_FOLDER = ROOT / "demo" / "showcase"


def chosen(path):
    """The saved folder, the invented files in a demo home, or None."""
    home = Path(path).parent
    if (home / DEMO_MARKER).is_file():
        return DEMO_FOLDER
    setting = home / SETTING
    if not setting.is_file():
        return None
    try:
        return safe(setting.read_text(encoding="utf8").strip())
    except (ValueError, OSError):
        return None


def choose(path, folder):
    real = safe(folder.strip().strip('"'))
    (Path(path).parent / SETTING).write_text(str(real), encoding="utf8")
    return real


def new_files(path, folder):
    """Workbooks of the folder whose content was never loaded."""
    seen = {r[2] for r in imports.catalog(path)}
    out = []
    for file in sorted(folder.glob("*.xlsx")):
        if file.name.startswith("~$") or not file.is_file():
            continue
        if file.stat().st_size > LIMIT:
            out.append(file)  # reported as not loaded, never skipped silently
        elif "unknown-" + sha256(file.read_bytes()).hexdigest() not in seen:
            out.append(file)
    return out


def _preview(path, raw):
    first = imports.preview(path, raw, None, bank_format=True, require_approved=True)
    if not any(c.get("pending") for c in first["snapshot"]["reconciliation"].values()):
        return first
    profile = imports.decode_profile(imports.profile_bytes(path, True))
    profile["_saved_types"] = imports.saved_types(path)
    review = rights.review(imports.parse(raw, profile, bank_format=True)[0])
    if not review:
        return first
    return imports.preview(
        path, raw, None, bank_format=True, require_approved=True, review=review
    )


def load(path, files, *, first_only=False):
    """Import oldest date first. Returns (report id of the newest, failures).

    Failures are (file name, code); one bad file never stops the others.
    """
    dated, failed = [], []
    for file in files:
        try:
            if file.stat().st_size > LIMIT:
                raise ValueError("too_large")
            day = _preview(path, file.read_bytes())["snapshot"]["day"]
            dated.append((day, file.stat().st_mtime, file.name, file))
        except (ValueError, KeyError, TypeError, OSError) as exc:
            failed.append((file.name, code(exc)))
    last = None
    for *_, file in sorted(dated, key=lambda x: x[:3]):
        try:
            last = imports.commit(path, _preview(path, file.read_bytes()), approve=True)
        except (ValueError, KeyError, TypeError, OSError) as exc:
            failed.append((file.name, code(exc)))
            continue
        if first_only:
            break
    return last, failed


def code(exc):
    """The first word of the error: a fixed code, never file content."""
    words = str(exc).split()
    return words[0] if isinstance(exc, ValueError) and words else type(exc).__name__
