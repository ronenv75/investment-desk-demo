import hashlib
import json
import sqlite3
import zlib
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from .reader import read
from .validation import issue, validate


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def diff(old, new):
    result = []
    for table in ("holdings", "bank", "market"):
        a, b = old[table], new[table]
        for key in sorted(a.keys() | b.keys()):
            if key not in a or key not in b:
                result.append([table, key, "added" if key in b else "removed"])
            else:
                for field in sorted(a[key].keys() | b[key].keys()):
                    x, y = a[key].get(field), b[key].get(field)
                    if x != y:
                        result.append([table, key, field, x, y])
    if old["schema"] != new["schema"]:
        result.append(["schema", "changed"])
    return result


def save(con, r, snapshot, approve):
    day = r["day"]
    body = json.dumps(snapshot, sort_keys=True, ensure_ascii=False)
    fingerprint = digest(body)
    previous = con.execute(
        "SELECT version,hash,body FROM snapshots WHERE day=? ORDER BY version DESC LIMIT 1",
        (day,),
    ).fetchone()
    version = 1
    if previous:
        r["version"] = previous[0]
        if con.execute(
            "SELECT 1 FROM snapshots WHERE day=? AND hash=?", (day, fingerprint)
        ).fetchone():
            return "duplicate"
        version = previous[0] + 1
        token = digest(previous[1] + fingerprint)
        if token != approve:
            r.update(token=token, changes=diff(json.loads(previous[2]), snapshot))
            return "pending"
    con.execute(
        "INSERT INTO snapshots VALUES(?,?,?,?,?)",
        (day, version, fingerprint, body, r["time"]),
    )
    r["version"] = version
    return "partial" if r["issues"] else "saved"


def audit(con, r):
    con.execute(
        "INSERT INTO attempts VALUES(?,?,?,?,?,?)",
        (
            r["time"],
            r.get("day"),
            r.get("version"),
            r["status"],
            int(r["status"] in ("partial", "saved") and r["version"] > 1),
            json.dumps([i["code"] for i in r["issues"]]),
        ),
    )


def ingest(path, db, approve=None):
    path, db = Path(path), Path(db)
    r = {
        "status": "failed",
        "active": None,
        "issues": [],
        "counts": {},
        "time": datetime.now(UTC).isoformat(),
    }
    try:
        if db.suffix.lower() not in {".db", ".sqlite", ".sqlite3"} or (
            db.exists() and path.exists() and db.samefile(path)
        ):
            raise sqlite3.OperationalError()
        with closing(sqlite3.connect(db)) as con:
            con.executescript("""
            CREATE TABLE IF NOT EXISTS snapshots(
                day TEXT, version INTEGER, hash TEXT, body TEXT NOT NULL, created TEXT,
                PRIMARY KEY(day,version), UNIQUE(day,hash));
            CREATE TABLE IF NOT EXISTS attempts(
                time TEXT,day TEXT,version INTEGER,status TEXT,approved INTEGER,codes TEXT);
            """)
            try:
                snapshot = validate(read(path), r)
            except (
                OSError,
                BadZipFile,
                ParseError,
                KeyError,
                ValueError,
                RuntimeError,
                EOFError,
                zlib.error,
                LookupError,
            ) as exc:
                reason = (
                    str(exc)
                    if type(exc) is ValueError and str(exc).isidentifier()
                    else "unreadable"
                )
                issue(r, reason, "workbook", error=True)
            try:
                with con:
                    con.execute("BEGIN IMMEDIATE")
                    if not any(i["severity"] == "error" for i in r["issues"]):
                        r["status"] = save(con, r, snapshot, approve)
                    audit(con, r)
            except sqlite3.Error:
                r["status"] = "failed"
                r.pop("version", None)
                issue(r, "write_failed", "SQLite", error=True)
                with con:
                    audit(con, r)
            current = con.execute(
                "SELECT day,version FROM snapshots ORDER BY day DESC,version DESC LIMIT 1"
            ).fetchone()
            r["active"] = list(current) if current else None
    except sqlite3.Error:
        r["status"] = "failed"
        issue(r, "storage_unavailable", "SQLite", error=True)
    if r["status"] == "failed":
        r["warning"] = (
            "previous_snapshot_retained" if r["active"] else "no_verified_snapshot"
        )
    return r
