"""Offline copy of one local bank workspace. No overwrite or migration."""

import argparse
import json
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from hashlib import file_digest, sha256
from pathlib import Path

DB = "bank-imports.sqlite"
FILES = (
    DB,
    "fund-map.json",
    "import-profile.json",
    "bank-policy.json",
    "valuation-calendar.json",
    "terminal-reference.json",
    "market-snapshot.json",
)
ROOT = Path(__file__).resolve().parent


def production():
    return os.getenv("DESK_ENV", "").strip().upper() == "PROD"


def guard_uat(folder):
    p = Path(folder).resolve()
    if production() or any((base / ".desk-prod").exists() for base in (p, *p.parents)):
        raise ValueError("PROD")
    if any((p / name).resolve().parent != p for name in FILES):
        raise ValueError("PROD linked file")


def prod_home(path):
    p = Path(path)
    if (
        not p.is_absolute()
        or p.resolve().is_relative_to(ROOT)
        or (p / ".desk-prod").is_symlink()
        or not (p / ".desk-prod").is_file()
    ):
        raise ValueError("external PROD folder required")
    if any(
        (p / k).exists()
        for k in (
            "development",
            "imports.sqlite",
            "morning.sqlite",
            "dev-bank-imports.sqlite",
        )
    ):
        raise ValueError("mixed workspace")
    if any((p / k).resolve().parent != p.resolve() for k in FILES):
        raise ValueError("linked files")
    return p.resolve()


def signature(folder):
    result = {}
    for name in FILES:
        item = folder / name
        if item.is_symlink():
            raise ValueError("link")
        if item.is_file():
            with item.open("rb") as stream:
                result[name] = file_digest(stream, sha256).hexdigest()
    if DB not in result:
        raise ValueError("missing database")
    return result


def inventory(path):
    import imports

    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        reports = db.execute(
            "SELECT id,day,stamp,hash FROM reports ORDER BY id"
        ).fetchall()
        sources = db.execute(
            "SELECT kind,point,version,hash FROM sources ORDER BY kind,point,version"
        ).fetchall()
        known = set(sources)
        for i, _, _, _ in reports:
            manifest = imports.manifest(db, i)
            if any((kind, *ref) not in known for kind, ref in manifest["refs"].items()):
                raise ValueError("inventory reference")
        for kind, point, version, h in sources:
            imports.load(db, kind, (point, version, h))
        return {"reports": reports, "sources": sources}


def copy_workspace(src, dst):
    if dst.exists():
        raise FileExistsError(dst)
    before = signature(src)
    expected = inventory(src / DB)
    dst.mkdir()
    with (
        closing(
            sqlite3.connect((src / DB).resolve().as_uri() + "?mode=ro", uri=True)
        ) as db,
        closing(sqlite3.connect(dst / DB)) as target,
    ):
        db.backup(target)
        if target.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("integrity")
        target.execute("SELECT id FROM reports LIMIT 1")
    for name in before.keys() - {DB}:
        shutil.copyfile(src / name, dst / name)
    if signature(src) != before:
        raise ValueError("source changed")
    if inventory(dst / DB) != expected:
        raise ValueError("inventory mismatch")
    result = signature(dst)
    if any(before[k] != result[k] for k in before.keys() - {DB}):
        raise ValueError("mapping changed")
    return result


def checked(src, dst):
    """Both must be safe local folders. A source may not be its own destination or inside it."""
    import uat_paths

    src, dst = uat_paths.location(src), uat_paths.location(dst)
    if dst == src or src.is_relative_to(dst):
        raise ValueError("nested")
    return src, dst


def backup(src, dst):
    src, dst = checked(src, dst)
    hashes = copy_workspace(src, dst)
    (dst / "backup.json").write_text(json.dumps(hashes), encoding="utf8")


def restore(src, dst):
    src, dst = checked(src, dst)
    if json.loads((src / "backup.json").read_text(encoding="utf8")) != signature(src):
        raise ValueError("changed")
    if dst.exists() or dst.is_symlink():
        raise FileExistsError(dst)
    with tempfile.TemporaryDirectory(
        dir=dst.parent, prefix=".desk-restore-"
    ) as scratch:
        staged = Path(scratch) / "verified"
        copy_workspace(src, staged)
        if dst.exists() or dst.is_symlink():
            raise FileExistsError(dst)
        staged.rename(dst)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["backup", "restore"])
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    if args.destination.resolve().is_relative_to(
        ROOT
    ) or args.source.resolve().is_relative_to(ROOT):
        parser.error("external directories required")
    try:
        (backup if args.action == "backup" else restore)(args.source, args.destination)
    except ValueError as exc:
        parser.error(f"folder rejected · {exc}")
    print("PASS")
