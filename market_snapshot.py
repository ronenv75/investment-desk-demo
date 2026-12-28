"""One bounded read of an existing Excel instance, then one transaction."""

import json
import os
import re
import subprocess
from contextlib import closing
from contextvars import ContextVar
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from hashlib import sha256
from pathlib import Path, PureWindowsPath

import imports as archive
import market_mapping as mapping
from desk_history import digest
from financial.metrics import context
from ingestion.reader import check
from ingestion.workbook import SOURCE, TEXT, numeric

UNITS = {
    "price": "source",
    "yield": "percentage_points",
    "spread": "percentage_points",
    "duration": "years",
    "turnover": "ILS_for_verified_IL",
    "daily_change": "percentage_points",
}
REQUIRED = {"Equities": "BJ", "Rated": "BIJK", "Unrated": "BIJK", "Government": "BIK"}
PROFILE = "market-snapshot.json"


def validate(p):
    check(isinstance(p, dict) and p.get("units") == UNITS, "units")
    age = p.get("max_age_seconds")
    check(type(age) is int and 0 < age <= 86400, "age")
    sheets = p.get("sheets")
    check(isinstance(sheets, list) and 2 <= len(sheets) <= 32, "sources")
    books = set()
    addresses = set()
    for s in sheets:
        role = s["role"]
        check(
            role in REQUIRED and type(s["header"]) is int and 1 <= s["header"] <= 1000,
            "layout",
        )
        book = PureWindowsPath(s["book"])
        check(
            book.is_absolute()
            and re.fullmatch("[a-zA-Z]:", book.drive)
            and book.suffix.lower() in {".xlsx", ".xlsm", ".xlsb", ".xls"},
            "book",
        )
        check(
            isinstance(s["sheet"], str)
            and 0 < len(s["sheet"]) <= 31
            and s["online"].strip(),
            "sheet",
        )
        key = (book, s["sheet"].casefold())
        check(key not in addresses, "sheet")
        addresses.add(key)
        books.add(book)
        markers = [s[k] for k in ("clock", "status", "count")]
        check(
            len(set(markers)) == 3
            and all(re.fullmatch("[A-Z]{1,3}[1-9][0-9]{0,5}", x) for x in markers),
            "markers",
        )
        headers = s["headers"]
        fields = SOURCE["fields"]["Equities" if role == "Equities" else "bonds"]
        check(
            isinstance(headers, dict)
            and set(REQUIRED[role]) <= headers.keys() <= fields.keys()
            and all(isinstance(x, str) and x.strip() for x in headers.values()),
            "header",
        )
    check(
        len(books) >= 2
        and any(s["role"] == "Equities" for s in sheets)
        and any(s["role"] != "Equities" for s in sheets),
        "sources",
    )


_authorized_profile = ContextVar("authorized_capture", default=None)


def read_excel(p):
    check(_authorized_profile.get() == digest(p), "mapping_required")
    return _transport(p)


def _transport(p):
    # Fixed command, no interpolation of local paths, headers or captured values.
    shell = (
        Path(os.environ["SystemRoot"])
        / "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    command = Path(__file__).with_name("market_excel.ps1").read_text(encoding="utf8")
    result = subprocess.run(
        [
            str(shell),
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-STA",
            "-Command",
            command,
        ],
        input=json.dumps(p).encode("ascii"),
        capture_output=True,
        check=False,
        timeout=30,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if result.returncode:
        code = result.stderr.decode("ascii", errors="ignore")
        raise ValueError(
            code
            if code
            in {
                "busy",
                "closed",
                "offline",
                "count",
                "layout",
                "header",
                "id",
                "units",
                "cell",
                "unstable",
            }
            else "excel"
        )
    return json.loads(result.stdout.decode("utf-8-sig"))


def instant(text):
    check(
        isinstance(text, str)
        and re.fullmatch(
            r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)", text
        ),
        "clock",
    )
    return datetime.fromisoformat(text).astimezone(UTC)


def fresh(stamp, now, limit):
    return 0 <= (now - instant(stamp)).total_seconds() <= limit


def decode(p, reads):
    check(
        isinstance(reads, list) and len(reads) == 2 and reads[0] == reads[1], "unstable"
    )
    check(len(reads[0]) == len(p["sheets"]), "sources")
    market = {}
    stamps = set()
    for s, block in zip(p["sheets"], reads[0], strict=True):
        check(block["status"] == s["online"], "offline")
        stamps.add(instant(block["time"]))
        rows = block["rows"]
        check(
            isinstance(rows, list)
            and 0 < len(rows) <= 5000
            and str(len(rows)) == block["count"],
            "incomplete",
        )
        role = s["role"]
        equity = role == "Equities"
        fields = SOURCE["fields"]["Equities" if equity else "bonds"]
        for n, row in enumerate(rows, s["header"] + 1):
            check(row.keys() == s["headers"].keys(), "incomplete")
            sid = row["B"]
            check(
                isinstance(sid, str)
                and sid
                and sid == sid.strip()
                and sid.isprintable()
                and sid not in market
                and not sid.startswith(("#", "=")),
                "identity",
            )
            entry = {
                "source": role if role in ("Equities", "Government") else "Bonds",
                "classification": SOURCE["sheets"][role],
                "raw": row,
                "errors": {},
                "sheet": role,
                "source_row": n,
            }
            for col, field in fields.items():
                if col == "B":
                    continue
                val = row.get(col)
                if col in row:
                    check(
                        isinstance(val, str)
                        and 0 < len(val) <= 256
                        and val.strip() == val
                        and not val.startswith(("#", "=")),
                        "incomplete",
                    )
                    if field not in TEXT:
                        val = numeric(val)
                    if field in (
                        "Gross Duration",
                        "Daily Monetary Turnover",
                        "Last Price",
                    ):
                        check(Decimal(val) >= 0, "range")
                    if field == "Government Spread":
                        with localcontext(context()):
                            val = format(Decimal(val) * 100, "f")
                entry[field] = val
            market[sid] = entry
    check(len(stamps) == 1, "clock")
    absent = REQUIRED.keys() - {s["role"] for s in p["sheets"]}
    return stamps.pop().isoformat(), {
        "market": market,
        "unidentified": {},
        "issues": ["bank missing_policy"]
        + [SOURCE["sheets"][role] + " missing_sheet" for role in sorted(absent)],
    }


def latest(path):
    with closing(archive.connect(path)) as db:
        for (i,) in db.execute("SELECT id FROM reports ORDER BY id DESC"):
            m = archive.manifest(db, i)
            if "capture" in m:
                return dict(m["capture"], id=i, stamp=m["confirmed"])
    return None


def locked_mapping(db, i):
    """A capture inherits the lock of the report it was captured on."""
    while True:
        m = archive.manifest(db, i)
        lock = mapping.locked(db, i, digest(m))
        if lock or "capture" not in m:
            break
        i = m["capture"]["base"]
    check(lock and lock["profile"].get("verified") is True, "mapping_required")
    return lock


def permitted(lock, stamp, held, market):
    cfg = lock["profile"]
    check(
        cfg.get("from") and cfg.get("until")
        and cfg["from"] <= stamp[:10] <= cfg["until"],
        "reference_window",
    )
    undecided = set(lock.get("review", [])) - set(lock.get("decisions", {}))
    for k in held & market.keys():
        check(
            k not in undecided and lock["ids"].get(k) == market[k]["source"],
            "identity",
        )


def update(path, report_id, p, reader=None, clock=lambda: datetime.now(UTC)):
    validate(p)
    profile = archive.profile_bytes(path, True)
    check(archive.approved_bank_profile(archive.decode_profile(profile)), "base")
    # Checked before the source is read, and again inside the write transaction.
    with closing(archive.connect(path)) as db:
        check(
            db.execute("SELECT max(id) FROM reports").fetchone()[0] == report_id, "base"
        )
        lock = locked_mapping(db, report_id)
        check(lock["ids"],"mapping_required")
    # One additional bounded sweep only for a racing update. Never splice reads.
    for attempt in range(2):
        try:
            captured = clock()
            permitted(lock, captured.isoformat(), set(), {})
            token = _authorized_profile.set(digest(p))
            try:
                reads = (reader or read_excel)(p)
            finally:
                _authorized_profile.reset(token)
            stamp, market = decode(p, reads)
            break
        except ValueError as exc:
            if attempt or str(exc) != "unstable":
                raise
    limit = p["max_age_seconds"]
    check(fresh(stamp, captured, limit), "stale")
    with closing(archive.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        check(
            db.execute("SELECT max(id) FROM reports").fetchone()[0] == report_id, "base"
        )
        parent = archive.manifest(db, report_id)
        check(
            "fund_pairs" in parent
            and parent["rules"] == archive.versions()
            and parent["mapping_hash"] == sha256(profile).hexdigest(),
            "base",
        )
        bank = archive.load(db, "bank", parent["refs"]["bank"])
        check(
            bank["day"] <= stamp[:10] and not archive.reconciliation_blocked(bank),
            "base",
        )
        refs, writes, changes = archive.plan(db, bank, market, stamp)
        check(not changes and refs["bank"] == parent["refs"]["bank"], "conflict")
        if not writes:
            check(parent["refs"] == refs and "capture" in parent, "conflict")
            return report_id
        check(set(writes) == {"market"}, "base")
        last = db.execute(
            "SELECT max(point) FROM sources WHERE kind='market' AND point NOT LIKE 'unknown-%'"
        ).fetchone()[0]
        check(not last or stamp > last, "older")
        pairs, timelines = archive.valuation_history(db, bank, stamp, refs, changes)
        check(not changes, "base")
        check(locked_mapping(db, report_id)==lock, "identity")
        permitted(
            lock,
            stamp,
            {h["Security ID"] for h in bank["holdings"].values()},
            market["market"],
        )
        snapshot = archive.joined(bank, market)
        check(any(pair[0] for pair in snapshot["coverage"].values()), "unmatched")
        previous = archive.previous_market(db, stamp)
        # A raw import is not a baseline for a verified live observation.
        if previous and ("capture" not in parent or tuple(parent["refs"]["market"]) != tuple(previous)
                or parent["capture"]["profile"] != digest(p)):
            previous = None
        if previous:
            prior = archive.load(db, "market", previous)["market"]
            held = {h["Security ID"] for h in bank["holdings"].values()}
            permitted(lock, previous[0], held, prior)
            check(not ((held & prior.keys()) - market["market"].keys()), "incomplete")
            check(
                all(
                    prior[k]["source"] == market["market"][k]["source"]
                    for k in held & prior.keys() & market["market"].keys()
                ),
                "identity",
            )
        m = {
            **parent,
            "refs": refs,
            "pairs": pairs,
            "fund_pairs": timelines,
            "confirmed": stamp,
            "previous": previous,
            "source": digest(market),
            "diagnostics": snapshot["issues"],
            "approved": [],
            "capture": {
                "at": captured.isoformat(),
                "profile": digest(p),
                "max_age_seconds": limit,
                "base": report_id,
            },
        }
        m.pop("canonical", None)
        db.execute(
            "INSERT INTO sources VALUES (?,?,?,?,?)",
            ("market", *refs["market"], json.dumps(writes["market"])),
        )
        m["result"] = digest(archive.valuation_build(db, m)[:2])
        saved = clock()
        check(fresh(stamp, saved, limit), "stale")
        m["imported_at"] = saved.isoformat()
        return db.execute(
            "INSERT INTO reports(day,stamp,manifest,hash) VALUES(?,?,?,?)",
            (bank["day"], stamp, json.dumps(m), digest(m)),
        ).lastrowid
