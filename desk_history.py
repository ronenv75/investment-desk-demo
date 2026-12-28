"""Local synthetic dashboard report archive and correction staging."""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import Workbook

from alerts import evaluate
from financial import issuers
from financial.engine import from_db
from ingestion.store import ingest


def digest(value):
    return sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()
    ).hexdigest()


def rules():
    root = Path(__file__).parent
    return {
        name: sha256((root / name).read_text(encoding="utf-8-sig").encode()).hexdigest()
        for name in (
            "financial/engine.py",
            "financial/analytics.py",
            "financial/metrics.py",
            "alerts/engine.py",
        )
    }


def catalog(db):
    with closing(sqlite3.connect(db)) as con:
        con.execute("""CREATE TABLE IF NOT EXISTS dashboard_reports(
          id INTEGER PRIMARY KEY, created TEXT NOT NULL, fingerprint TEXT UNIQUE NOT NULL, payload TEXT NOT NULL)""")
        items = {}
        for key, created, check, raw in con.execute(
            "SELECT * FROM dashboard_reports ORDER BY id"
        ):
            entry = json.loads(raw)
            if check != digest(entry):
                raise ValueError("archive_integrity")
            items[key] = {**entry, "created": created}
        return items


def issuer_rules():
    return sha256(
        Path(issuers.__file__).read_text(encoding="utf-8-sig").encode()
    ).hexdigest()


def _issuer_source(db, entry):
    with closing(
        sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)
    ) as con:
        row = con.execute(
            "SELECT body FROM snapshots WHERE day=? AND version=?",
            (entry["day"], entry["version"]),
        ).fetchone()
    if not row or sha256(row[0].encode()).hexdigest() != entry["hashes"][entry["day"]]:
        raise ValueError("issuer_source")
    return json.loads(row[0])


def issuer_view(snapshot, entry):
    # Absence of the entire extension denotes a pre-006 report.
    if "issuer" not in entry:
        return None
    if entry["issuer"]["rules"] != issuer_rules():
        raise ValueError("issuer_rules")
    groups = issuers.aggregate(snapshot)
    if digest(groups) != entry["issuer"]["result"]:
        raise ValueError("issuer_result")
    return groups


def capture(db, r, a, period, selected, fund):
    entry = {
        k: a[k]
        for k in (
            "day",
            "version",
            "versions",
            "hashes",
            "config",
            "mapping",
            "engine",
            "alerts_engine",
            "rules_version",
            "thresholds",
        )
    }
    entry.update(
        issuer={
            "rules": issuer_rules(),
            "result": digest(issuers.aggregate(_issuer_source(db, entry))),
        },
        period=period,
        selected=selected,
        fund=fund,
        rules=rules(),
        quality=r["quality"],
        warning=r["warning"],
        result=digest([r, a]),
    )
    check = digest(entry)
    with closing(sqlite3.connect(db)) as con, con:
        con.execute(
            """INSERT INTO dashboard_reports(created,fingerprint,payload) VALUES(?,?,?)
            ON CONFLICT(fingerprint) DO NOTHING""",
            (datetime.now(UTC).isoformat(), check, json.dumps(entry, default=str)),
        )
        return con.execute(
            "SELECT id FROM dashboard_reports WHERE fingerprint=?", (check,)
        ).fetchone()[0]


def restore(db, key, fund):
    entry = catalog(db)[key]
    versions = entry["versions"]
    if entry["rules"] != rules() or versions.get(entry["day"]) != entry["version"]:
        raise ValueError("incompatible_rules_or_version")

    def read(scope):
        report = from_db(
            db,
            entry["config"],
            day=entry["day"],
            versions=versions,
            fund=None if scope == "all" else scope,
            selected=entry["selected"],
        )
        if report["versions"] != versions or report["hashes"] != entry["hashes"]:
            raise ValueError("replay_sources")
        # The latest ingestion attempt is live operational state, not a report input.
        report.update(quality=entry["quality"], warning=entry["warning"])
        return report, evaluate(report)

    r, a = read(entry["fund"])
    if digest([r, a]) != entry["result"]:
        raise ValueError("replay_result")
    if "issuer" in entry:
        issuer_view(_issuer_source(db, entry), entry)
    return (r, a) if fund == entry["fund"] else read(fund)


def scratch(db):
    """Business values are staged beside the checked archive, never in %TEMP%."""
    return TemporaryDirectory(dir=Path(db).resolve().parent, prefix=".desk-tmp-")


def submit(db, snapshot, operation, target, values, token=None):
    """Rebuild a separate workbook from the selected immutable snapshot."""
    rows = dict(snapshot["holdings"])
    if operation == "remove":
        del rows[target]
    elif operation == "add":
        k = values["Fund ID"] + "/" + values["Security ID"]
        if k in rows:
            raise ValueError("duplicate_key")
        rows[k] = values
    else:
        rows[target] = {**rows[target], **values}
    book = Workbook()
    book.remove(book.active)
    all_rows = [
        *rows.values(),
        *snapshot["bank"].values(),
        *snapshot["market"].values(),
    ]
    for name, fields in snapshot["schema"]["columns"].items():
        sheet = book.create_sheet(name)
        sheet.append(fields)
        for row in all_rows:
            if row["source"] == name:
                sheet.append([row.get(f) for f in fields])
    with scratch(db) as folder:
        path = Path(folder) / "correction.xlsx"
        book.save(path)
        return ingest(path, db, approve=token)
