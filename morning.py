"""Historical Terminal observations on a fixed, archived holdings universe."""

import json
import os
import re
import subprocess
from contextlib import closing
from datetime import UTC, date, datetime
from decimal import Decimal, localcontext
from pathlib import Path

import imports
import market_mapping as mm
from alerts.engine import active_rules, market_events
from desk_history import digest
from financial.analytics import analytics
from financial.calendar import adjacent, calendar, previous, trading
from financial.engine import holdings, iso
from financial.metrics import context, difference, display
from ingestion.reader import check

# AC-18/19 · CloseShrBase is CloseShr of the previous session, read in the same run.
# ETFs have no price alert and are not paired.
CLOSES = ("CloseShr", "CloseShrBase")
BOND = ["BrutoYield", "DurationBruto"]
FIELDS = {
    "Equities": [*CLOSES],
    # Priced only. No equity alert or look-through is inferred for an ETF.
    "ETF": ["CloseShr"],
    "Government": [*BOND, *CLOSES],
    "Bonds": [*BOND, "InterpolatedCorporationDiff", *CLOSES],
}
# Paired roles, with their archived layout size. Old rows load without a price change.
LEGACY = {"Equities": 1, "Government": 2, "Bonds": 3}
NAMES = {
    "CloseShr": "Last Price",
    "CloseShrBase": "Basis Price",
    "BrutoYield": "Gross Holding Yield",
    "DurationBruto": "Gross Duration",
    "InterpolatedCorporationDiff": "Government Spread",
}
KIND = "terminal-day-v1"
# A completion is a new version. The first capture is never rewritten.
REVISION = "terminal-day-revision-v1"
# The event attestation covers dividends and bond partial redemptions.
EVENTS = "equity-etf-bond"


def check_day(day):
    check(trading(day) and date.fromisoformat(day) < date.today(), "day")


def base(path, i):
    with closing(imports.connect_ro(path)) as db:
        manifest = imports.manifest(db, i)
        check(
            "fund_pairs" in manifest and manifest["rules"] == imports.versions(), "base"
        )
        refs = manifest["refs"]
        bank = imports.load(db, "bank", refs["bank"])
        check(not imports.reconciliation_blocked(bank), "base")
        market = imports.load(db, "market", refs["market"])["market"]
        held = sorted({h["Security ID"] for h in bank["holdings"].values()})
        ids = {
            k: market[k]["source"]
            for k in held
            if k in market
            and market[k]["source"] in FIELDS
            and re.fullmatch("[0-9]{1,15}", k)
            and int(k)
        }
        key = digest(manifest)
        locked = mm.locked(db, i, key)
        extra = {}
        if locked:
            check(locked["profile"].get("verified") is True, "mapping_required")
            decisions = locked.get("decisions", {})
            rejected = {k for k, d in decisions.items() if d["decision"] == "rejected"}
            ids = mm.match(
                bank["holdings"].values(),
                locked["identities"],
                {k: v for k, v in ids.items() if k not in rejected},
                locked["profile"]["bank_markets"],
            )
            check(ids == locked["ids"], "mapping")
            extra = {
                "mapping": locked["profile"],
                "identity": digest(locked),
                "archive": path,
                # A lock written before explicit decisions carries names nobody decided on.
                "unresolved": sorted(
                    k for k in locked.get("review", []) if k not in decisions
                ),
            }
        check(len({int(k) for k in ids}) == len(ids), "identity")
        return {
            **extra,
            "report": i,
            "bank": bank,
            "ids": ids,
            "excluded": sorted(set(held) - ids.keys()),
            "key": digest(manifest),
            "config": manifest["config"],
        }


def read(day, ids, fields=None, *, context=None):
    check(context is not None, "mapping_required")
    units = fields if fields is not None else {k: FIELDS[v] for k, v in ids.items()}
    verify_request(context, day, units)
    check(ids == {k: context["ids"][k] for k in units}, "identity")
    return _transport(day, ids, fields)


def _transport(day, ids, fields=None):
    check_day(day)
    shell = (
        Path(os.environ["SystemRoot"])
        / "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    script = Path(__file__).with_name("morning.ps1").read_text(encoding="ascii")
    request = {
        "day": day,
        "basis": previous(day, calendar()),
        "items": [
            {"id": k, "fields": fields[k] if fields else FIELDS[v]}
            for k, v in ids.items()
        ],
    }
    result = subprocess.run(
        [str(shell), "-NoProfile", "-NonInteractive", "-STA", "-Command", script],
        check=False,
        input=json.dumps(request).encode("ascii"),
        capture_output=True,
        timeout=120,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if result.returncode:
        raise ValueError(
            {b"pending": "pending", b"cell": "cell"}.get(result.stderr.strip(), "excel")
        )
    return json.loads(result.stdout.decode("utf-8-sig"))


def cell(field, x):
    if x is None:
        return
    check(
        isinstance(x, str)
        and re.fullmatch(r"-?[0-9]{1,16}(?:\.[0-9]{1,24})?(?:[Ee][+-]?[0-9]{1,2})?", x),
        "cell",
    )
    check(field not in ("DurationBruto", *CLOSES) or Decimal(x) >= 0, "cell")


def validate(day, ids, rows, *, archived=False):
    if archived:
        iso(day)
    else:
        check_day(day)
    check(
        0 < len(ids) <= 5000 and isinstance(rows, dict) and rows.keys() == ids.keys(),
        "incomplete",
    )
    for k, role in ids.items():
        values = rows[k]
        sizes = {len(FIELDS[role])}
        if archived and role in LEGACY:
            sizes.add(LEGACY[role])
        check(isinstance(values, list) and len(values) in sizes, "incomplete")
        for field, x in zip(FIELDS[role], values):
            cell(field, x)
    check(any(x is not None for row in rows.values() for x in row), "empty")


def applies(cfg, day):
    """Inclusive effective window. Missing or reversed limits never apply."""
    first, last = cfg.get("from"), cfg.get("until")
    return bool(day and first and last and first <= day <= last)


def require_mapping(b, day=None):
    """Business market data needs the report's verified, locked mapping."""
    check("mapping" in b and b.get("identity") and b.get("archive"), "mapping_required")
    if day:
        check(applies(b["mapping"], day), "reference_window")
    check(Path(b["archive"]).is_file(), "mapping_required")
    authoritative = base(b["archive"], b["report"])
    check("mapping" in authoritative, "mapping_required")
    check(authoritative == b, "identity")


def verify_request(b, day, units):
    require_mapping(b, day)
    check_day(day)
    check(0 < len(units) <= 5000, "incomplete")
    for k, names in units.items():
        check(k in b["ids"] and k not in b["unresolved"], "identity")
        check(
            names and names == [f for f in FIELDS[b["ids"][k]] if f in names], "fields"
        )
        check(
            "CloseShrBase" not in names
            or ("CloseShr" in names and paired_basis(b, day)),
            "reference_window",
        )


def matches(b, obj):
    return bool(
        obj
        and obj.get("key") == b["key"]
        and obj.get("report") == b["report"]
        and "mapping" in b
        and applies(b["mapping"], obj["day"])
        and all(obj.get(k) == v for k, v in identity(b, obj["day"]).items())
    )


def bound_to(b, obj):
    """Only an observation captured under this lock may raise an alert."""
    try:
        require_mapping(b)
    except ValueError:
        return False
    return matches(b, obj)


def identity(b, day):
    if "mapping" not in b:
        return {}
    check(applies(b["mapping"], day), "reference_window")
    return {
        "identity": b["identity"],
        "semantics": digest([FIELDS, NAMES, "terminal-units-v1"]),
    }


def paired_basis(b, day):
    """A base date outside the mapping is never requested."""
    basis = previous(day, calendar())
    return basis if "mapping" not in b or applies(b["mapping"], basis) else None


def wanted(role, row, basis):
    """Missing retrieval units. A paired price is only ever refreshed whole."""
    fields = FIELDS[role]
    have = dict(zip(fields, row))
    need = [f for f in fields if have.get(f) is None and f not in CLOSES]
    if role in LEGACY:
        pair = list(CLOSES) if basis else [CLOSES[0]]
        if any(have.get(f) is None for f in pair):
            need += pair
    elif have.get("CloseShr") is None:
        need.append("CloseShr")
    return [f for f in fields if f in need]


def request(b, rows, basis):
    units = {}
    for k, role in b["ids"].items():
        if k in b.get("unresolved", ()):
            continue
        need = wanted(role, rows.get(k, []), basis)
        if need:
            units[k] = need
    return units


def retrieve(b, day, units, reader, *, explicit=False):
    verify_request(b, day, units)
    ids = {k: b["ids"][k] for k in units}
    if reader is None:
        rows = read(day, ids, units, context=b)
    elif explicit or any(units[k] != FIELDS[v] for k, v in ids.items()):
        rows = reader(day, ids, units)
    else:
        rows = reader(day, ids)
    check(
        isinstance(rows, dict)
        and rows.keys() == units.keys()
        and all(
            isinstance(rows[k], list) and len(rows[k]) == len(units[k]) for k in units
        ),
        "incomplete",
    )
    got = {k: dict(zip(units[k], rows[k])) for k in units}
    for values in got.values():
        for field, x in values.items():
            cell(field, x)
    return got


def preview(b, day, approved, reader=None):
    check(approved and b["ids"], "calendar")
    check_day(day)
    require_mapping(b, day)
    stamp = identity(b, day)
    if stamp and "archive" in b:
        saved = history(b["archive"], b).get(day)
        if saved:
            check(
                saved.get("calendar") == calendar()["version"],
                "calendar_version_mismatch",
            )
            return saved
    check(0 < len(b["ids"]) <= 5000, "incomplete")
    basis = paired_basis(b, day)
    units = request(b, {}, basis)
    check(units, "incomplete")
    got = retrieve(b, day, units, reader)
    rows = {
        k: [got.get(k, {}).get(f) for f in FIELDS[role]] for k, role in b["ids"].items()
    }
    validate(day, b["ids"], rows)
    return {
        "day": day,
        "basis": basis,
        **stamp,
        "report": b["report"],
        "key": b["key"],
        "rows": rows,
        "at": datetime.now(UTC).isoformat(),
    }


def status(role, values):
    """Per security. An invalid value never reaches storage."""
    known = sum(v is not None for v in values[: len(FIELDS[role])])
    if not known:
        return "unavailable"
    return "complete" if known == len(FIELDS[role]) else "partial"


def outstanding(b, saved):
    return request(b, saved["rows"], paired_basis(b, saved["day"]))


def padded(role, values):
    return [*values, *[None] * (len(FIELDS[role]) - len(values))]


def known(values):
    return sum(x is not None for x in values)


def merge(role, old, got):
    """Fill blanks. A price pair is replaced whole, from one capture, or kept."""
    fields = FIELDS[role]
    new = list(old)
    for i, field in enumerate(fields):
        if not (role in LEGACY and field in CLOSES) and old[i] is None:
            new[i] = got.get(field)
    if role in LEGACY and CLOSES[0] in got:
        i = fields.index(CLOSES[0])
        pair = [got.get(f) for f in CLOSES]
        # A restated equity close contradicts the stored one. Keep the original.
        restated = (
            role == "Equities"
            and None not in (old[i], pair[0])
            and Decimal(old[i]) != Decimal(pair[0])
        )
        if not restated and known(pair) > known(old[i : i + 2]):
            new[i : i + 2] = pair
    return new


def complete(b, saved, approved, reader=None):
    """One bounded retrieval of missing units. None when nothing improved."""
    check(approved and b["ids"], "calendar")
    require_mapping(b)
    day = saved["day"]
    check_day(day)
    check(saved.get("calendar") == calendar()["version"], "calendar_version_mismatch")
    stamp = identity(b, day)
    check(all(saved.get(k) == v for k, v in stamp.items()), "identity")
    check(saved["report"] == b["report"] and saved["key"] == b["key"], "base")
    units = outstanding(b, saved)
    if not units:
        return None
    got = retrieve(b, day, units, reader, explicit=True)
    old = {k: padded(role, saved["rows"][k]) for k, role in b["ids"].items()}
    rows = {k: merge(role, old[k], got.get(k, {})) for k, role in b["ids"].items()}
    if rows == old:
        return None
    validate(day, b["ids"], rows)
    return {
        "day": day,
        "basis": paired_basis(b, day),
        **stamp,
        "report": b["report"],
        "key": b["key"],
        "rows": rows,
        "captured": got,
        "parent": digest(saved),
        "at": datetime.now(UTC).isoformat(),
    }


def history(path, b):
    """The latest valid version of each day. Every version stays stored."""
    check(
        base(path, b["report"]) | {"archive": path} == b | {"archive": path}, "identity"
    )
    with closing(imports.connect(path)) as db:

        def load(kind, point, version, h, day):
            obj = imports.load(db, kind, (point, version, h))
            check(
                obj["key"] == b["key"]
                and obj["day"] == day
                and obj["report"] == b["report"]
                and obj["verified"] is True,
                "integrity",
            )
            check(all(obj.get(k) == v for k, v in identity(b, day).items()), "identity")
            validate(day, b["ids"], obj["rows"], archived=True)
            return obj

        saved = {}
        for point, h in db.execute(
            "SELECT point,hash FROM sources WHERE kind=? AND version=? ORDER BY point DESC",
            (KIND, b["report"]),
        ).fetchall():
            obj = load(KIND, point, b["report"], h, point)
            chain = f"{point}/{b['report']}"
            for version, child in db.execute(
                "SELECT version,hash FROM sources WHERE kind=? AND point=? ORDER BY version",
                (REVISION, chain),
            ).fetchall():
                revision = load(REVISION, chain, version, child, point)
                check(revision["parent"] == digest(obj), "integrity")
                obj = revision
            saved[point] = obj
        return saved


def check_revision(b, latest, obj, comparable, excluded):
    check(latest and digest(latest) == obj["parent"], "stale")
    check(
        latest.get("comparable", False) == comparable
        and latest.get("excluded", []) == excluded,
        "decision",
    )
    for k, role in b["ids"].items():
        fields = FIELDS[role]
        old = padded(role, latest["rows"][k])
        new = obj["rows"][k]
        for i, field in enumerate(fields):
            if not (role in LEGACY and field in CLOSES):
                check(old[i] is None or new[i] == old[i], "conflict")
        if role in LEGACY:
            i = fields.index(CLOSES[0])
            if new[i : i + 2] != old[i : i + 2]:
                source = obj["captured"].get(k, {})
                check(new[i : i + 2] == [source.get(f) for f in CLOSES], "pair")


def save(path, obj, verified, *, comparable=False, excluded=()):
    check(verified, "units")
    i = obj["report"]
    b = base(path, i)
    require_mapping(b)
    check(obj["key"] == b["key"], "base")
    check(all(obj.get(k) == v for k, v in identity(b, obj["day"]).items()), "identity")
    validate(obj["day"], b["ids"], obj["rows"])
    # Neither an undecided security nor an unmapped base date is stored.
    for k, role in b["ids"].items():
        row = dict(zip(FIELDS[role], obj["rows"][k]))
        check(
            k not in b.get("unresolved", ()) or all(x is None for x in row.values()),
            "unresolved",
        )
        check(
            paired_basis(b, obj["day"]) or row.get("CloseShrBase") is None,
            "reference_window",
        )
    check(
        isinstance(comparable, bool)
        and isinstance(excluded, (list, tuple))
        and all(k in b["ids"] for k in excluded),
        "decision",
    )
    body = dict(
        obj,
        excluded=sorted(set(excluded)),
        verified=True,
        comparable=comparable is True,
        calendar=calendar()["version"],
        events_scope=EVENTS,
        missing={
            k: [f for f, v in zip(FIELDS[b["ids"][k]], vals, strict=True) if v is None]
            for k, vals in obj["rows"].items()
            if None in vals
        },
    )
    revision = "parent" in obj
    if revision:
        latest = history(path, b).get(obj["day"])
        check_revision(b, latest, obj, comparable, body["excluded"])
        body["revision"] = latest.get("revision", 0) + 1
        # The decisions are inherited, and so is what they attested to.
        del body["events_scope"]
        if "events_scope" in latest:
            body["events_scope"] = latest["events_scope"]
    with closing(imports.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        check(
            db.execute("SELECT max(id) FROM reports").fetchone()[0] == i
            and digest(imports.manifest(db, i)) == obj["key"],
            "base",
        )
        locked = mm.locked(db, i, b["key"])
        check((digest(locked) if locked else None) == obj.get("identity"), "identity")
        duplicate = False
        for kind, point, version, h in db.execute(
            "SELECT kind,point,version,hash FROM sources "
            "WHERE (kind=? AND point=?) OR (kind=? AND point LIKE ?)",
            (KIND, obj["day"], REVISION, obj["day"] + "/%"),
        ).fetchall():
            prior = imports.load(db, kind, (point, version, h))
            for k in prior["rows"].keys() & obj["rows"].keys():
                # The source restates bond closes after every coupon. An equity
                # close stays checked, and only the paired base is skipped.
                # A blank is missing data and contradicts nothing.
                n = LEGACY.get(b["ids"].get(k))
                check(
                    all(
                        x is None or y is None or x == y
                        for x, y in zip(prior["rows"][k][:n], obj["rows"][k][:n])
                    ),
                    "conflict",
                )
            if kind == KIND and version == i and not revision:
                check(
                    prior.get("comparable", False) == comparable
                    and prior.get("excluded", []) == body["excluded"],
                    "decision",
                )
                duplicate = True
        if not duplicate:
            key = (
                (REVISION, f"{obj['day']}/{i}", body["revision"])
                if revision
                else (KIND, obj["day"], i)
            )
            db.execute(
                "INSERT INTO sources VALUES(?,?,?,?,?)",
                (*key, digest(body), json.dumps(body)),
            )
    return not duplicate


def calculate(b, current, prior=None):
    require_mapping(b, current["day"])
    if prior:
        require_mapping(b, prior["day"])
    check(matches(b, current) and (prior is None or matches(b, prior)), "identity")

    def market(obj):
        result = {}
        for k, role in b["ids"].items():
            row = result[k] = {"source": role}
            values = [] if k in b.get("unresolved", ()) else obj["rows"][k]
            for f, v in zip(FIELDS[role], values):
                row[NAMES[f]] = (
                    None
                    if v is None
                    else Decimal(v) * (100 if f == "InterpolatedCorporationDiff" else 1)
                )
        return result

    with localcontext(context()):
        now = market(current)
        changes = {}
        if prior:
            check(prior["day"] < current["day"], "day")
            old = market(prior)
            for k, role in b["ids"].items():
                changes[k] = []
                for f in FIELDS[role]:
                    # A paired price is never differenced across two captures.
                    delta = (
                        None
                        if role in LEGACY and f in CLOSES
                        else difference(now[k], old[k], NAMES[f])
                    )
                    changes[k].append(
                        display(delta * (100 if f == "BrutoYield" else 1))
                        if delta is not None
                        else None
                    )
        positions = holdings(b["bank"], None)
        return analytics(
            positions, now, sorted({p["fund"] for p in positions.values()})
        ), changes


def price_change(row, role, b, current, prior, sid, index, daily):
    """AC-18/19. Both closes come from the current capture, so restatements cancel."""
    pair = current["rows"][sid][index : index + 2]
    reason = None
    if "mapping" in b and not applies(
        b["mapping"], previous(current["day"], calendar())
    ):
        reason = "מחיר · המיפוי אינו תקף ליום הבסיס"
    elif len(pair) < 2:
        reason = "מחיר · תצפית ישנה ללא מחיר בסיס"
    elif not daily:
        reason = "אין זוג ימי מסחר עוקבים מאומת"
    elif current.get("basis") != prior["day"]:
        reason = "מחיר · שני הימים לא נשלפו באותה שליפה"
    elif any(sid in o.get("excluded", []) for o in (current, prior)):
        reason = "הוחרג · אירוע חברה או השוואתיות לא מאומתת"
    elif not all(o.get("comparable") is True for o in (current, prior)) or (
        role != "Equities"
        and not all(o.get("events_scope") == EVENTS for o in (current, prior))
    ):
        reason = "מחיר · אירועי חברה, דיבידנד, פדיון חלקי או יחידות לא אומתו"
    elif None in pair:
        reason = "מחיר חסר במקור"
    elif Decimal(pair[1]) <= 0:
        reason = "בסיס אפס"
    if reason:
        row["missing"].append(reason)
    else:
        now, base = (Decimal(x) for x in pair)
        row["price"] = (now - base) * 100 / base


def overview(b, current, prior=None, fund=None):
    """Compute market changes on one holdings universe, without rounded triggers."""
    if prior:
        check(prior["day"] < current["day"], "day")
    cal = calendar()
    verified = all(
        o and o.get("verified") is True and trading(o["day"], cal)
        for o in (current, prior)
    )
    daily = (
        verified
        and all(o.get("calendar") == cal["version"] for o in (current, prior))
        and adjacent(prior["day"], current["day"])
    )
    # ETFs only. Paired roles are checked in price_change.
    comparable = (
        daily and current.get("comparable") is True and prior.get("comparable") is True
    )
    # Unverified observations stay readable and never become actionable.
    trusted = all(bound_to(b, o) for o in (current, prior))
    if "mapping" in b and not trusted:
        daily = verified = False
    owners = {}
    names = {}
    for h in b["bank"]["holdings"].values():
        if fund and fund != h["Fund ID"]:
            continue
        if not Decimal(h["Quantity"]):
            continue
        k = h["Security ID"]
        owners.setdefault(k, {})[h["Fund ID"]] = Decimal(h["Weight in Total Fund"])
        names[k] = h.get("Security Name") or k
    rows = {}
    with localcontext(context()):
        for k in sorted(owners):
            role = b["ids"].get(k)
            row = rows[k] = {
                "name": names[k],
                "source": role,
                "funds": owners[k],
                "kind": "equity"
                if role == "Equities"
                else "bond"
                if role in ("Government", "Bonds")
                else None,
                "identity_verified": trusted,
                "turnover_status": "UNAVAILABLE",
                "price": None,
                "yield_bp": None,
                "duration": None,
                "spread_bp": None,
                "missing": [],
                "values": {},
            }
            if not role:
                row["missing"].append("אין שיוך שוק")
                continue
            if k in b.get("unresolved", ()):
                row["missing"].append("זהות נייר לא אושרה")
                continue
            if "mapping" in b and not all(
                applies(b["mapping"], o["day"]) for o in (current, prior) if o
            ):
                row["missing"].append("מחיר ושדות · המיפוי אינו תקף ליום התצפית")
                continue
            before = prior["rows"][k] if prior else []
            for index, (field, x) in enumerate(zip(FIELDS[role], current["rows"][k])):
                y = before[index] if index < len(before) else None
                row["values"][field] = x
                if role in LEGACY and field in CLOSES:
                    if field == "CloseShr":
                        price_change(row, role, b, current, prior, k, index, daily)
                    continue
                if x is None or y is None:
                    row["missing"].append(
                        field + (" · חסר במקור" if x is None else " · חסר בסיס")
                    )
                    continue
                if not verified:
                    row["missing"].append("אימות יום או גרסת לוח חסר")
                    continue
                now, old = Decimal(x), Decimal(y)
                if field == "CloseShr":
                    if not daily:
                        row["missing"].append("אין זוג ימי מסחר עוקבים מאומת")
                    elif any(k in o.get("excluded", []) for o in (current, prior)):
                        row["missing"].append(
                            "הוחרג · אירוע חברה או השוואתיות לא מאומתת"
                        )
                    elif not comparable or old <= 0:
                        row["missing"].append(
                            "בסיס אפס" if old <= 0 else "אירועי חברה או יחידות לא אומתו"
                        )
                    else:
                        row["price"] = (now - old) * 100 / old
                elif field == "DurationBruto":
                    row["duration"] = now - old
                else:
                    row["yield_bp" if field == "BrutoYield" else "spread_bp"] = (
                        now - old
                    ) * 100
            # Old layouts end before the price fields. Say so instead of staying quiet.
            if role in LEGACY and FIELDS[role].index(CLOSES[0]) >= len(
                current["rows"][k]
            ):
                row["missing"].append("מחיר · תצפית ישנה ללא מחיר בסיס")
        version, limits = active_rules(b["config"], current["day"])
        events = (
            [
                dict(e, day=current["day"], previous=prior["day"], rules=version)
                for e in market_events({"market": rows}, limits, {"status": "VALID"})
            ]
            if daily and trusted
            else []
        )
    return rows, events
