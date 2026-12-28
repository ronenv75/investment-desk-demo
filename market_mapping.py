"""Optional report-bound index of verified local Terminal exports."""

import json
import re
from contextlib import closing
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import openpyxl

import imports
from financial.engine import iso
from ingestion.reader import check
from uat_paths import external

KIND = "terminal-reference-v1"
FILE = "terminal-reference.json"
ROLES = {"001": "Equities", "010": "Bonds", "012": "Government", "051": "ETF"}
FILES = {
    "Equities": "terminal_equities.xlsx",
    "Bonds": "terminal_corporate_bonds.xlsx",
    "Government": "terminal_government_bonds.xlsx",
    "ETF": "kranot sal.xlsx",
}


def match(rows, refs, existing, markets=None):
    check(len({int(k) for k in refs}) == len(refs), "identity")
    seen = {}
    ids = {}
    for h in rows:
        k = h["Security ID"]
        code = h["asset_code"]
        check(seen.setdefault(k, code) == code, "identity")
        if markets is not None and h.get("Trading Market") not in markets:
            check(k not in refs, "identity")
            continue
        if k not in refs or code not in ROLES:
            continue
        ref = refs[k]
        role = ROLES[code]
        check(ref["role"] == role and existing.get(k, role) == role, "identity")
        if "currency" in ref:
            check(ref["currency"] == h["Currency"], "identity")
        elif h["Currency"] != "ILS":
            # A TASE export carries no currency. Only shekel holdings qualify.
            continue
        ids[k] = role
    check(all(ids.get(k) == v for k, v in existing.items()), "conflict")
    return ids


def review(rows, refs, ids):
    """Matched numbers whose names share no word. Shown locally before locking."""

    def words(text):
        return set(re.findall(r"[^\W\d_]{2,}", text or ""))

    return sorted(
        {
            h["Security ID"]
            for h in rows
            if h["Security ID"] in ids
            and not words(h.get("Security Name"))
            & words(refs[h["Security ID"]].get("name"))
        }
    )


def guard(raw):
    """RTD workbooks carry formulas. Reject active or linked content; never evaluate."""
    with ZipFile(BytesIO(raw)) as z:
        parts = z.infolist()
        check(
            len(parts) <= 32 and sum(p.file_size for p in parts) <= 8388608,
            "expanded_limit",
        )
        for part in parts:
            check(
                not re.search(
                    "vba|connection|embed|activex|externallink", part.filename, re.IGNORECASE
                ),
                "active_content",
            )
            text = z.read(part).decode("utf-8-sig")
            check(
                "<!" not in text
                and not re.search("macroenabled|vbaproject|externallink", text, re.IGNORECASE),
                "active_content",
            )


def read_export(raw, spec, role):
    """One populated sheet of literal ids beside RTD formulas for the same id."""
    check(sha256(raw).hexdigest() == spec["sha256"], "reference_hash")
    guard(raw)
    cols = spec["columns"]
    check(
        set(cols) == {"id", "name"}
        and len(set(cols.values())) == 2
        and all(isinstance(v, str) and v for v in cols.values()),
        "headers",
    )
    books = [
        openpyxl.load_workbook(
            BytesIO(raw), read_only=True, keep_links=False, data_only=cached
        )
        for cached in (False, True)
    ]
    try:
        sheets = []
        for book in books:
            for sheet in book:
                sheet.reset_dimensions()
            filled = [
                rows
                for rows in ([*sheet.iter_rows()] for sheet in book)
                if any(c.value is not None for row in rows for c in row)
            ]
            check(len(filled) == 1, "sheets")
            sheets.append(filled[0])
        formulas, values = sheets
        header = [c.value for c in formulas[0]]
        check(all(header.count(v) == 1 for v in cols.values()), "headers")
        index = {k: header.index(v) for k, v in cols.items()}
        for row, cached in zip(formulas[1:], values[1:], strict=True):
            if not any(c.value is not None for c in row):
                continue
            check(len(row) > max(index.values()), "cell")
            sid = row[index["id"]]
            number_format = getattr(sid, "number_format", None)
            sid_type, sid = sid.data_type, sid.value
            if type(sid) is int and number_format in ("General", "0"):
                sid = str(sid)
            check(
                sid_type != "f"
                and isinstance(sid, str)
                and re.fullmatch("[0-9]{1,15}", sid)
                and int(sid) > 0,
                "identity",
            )
            rtd = re.compile(r'=RTD\("terminal",,0*' + str(int(sid)) + r',"\w+"\)')
            check(
                all(
                    c.data_type != "e"
                    and (c.data_type != "f" or rtd.fullmatch(str(c.value)))
                    for c in row
                ),
                "cell",
            )
            name = cached[index["name"]]
            check(
                name.data_type != "e"
                and isinstance(name.value, str)
                and name.value.strip()
                and not name.value.startswith("="),
                "classification",
            )
            yield sid, {"role": role, "name": name.value.strip()}
    finally:
        for book in books:
            book.close()


def candidate(path, base):
    home = external(Path(path).parent, Path(__file__).resolve().parent)
    folder = external(home.parent / "ReferenceData", Path(__file__).resolve().parent)
    file = home / FILE
    check(file.resolve() == file, "link")
    cfg = imports.decode_profile(file.read_bytes())
    check(
        cfg["verified"] is True
        and cfg["scope"] == "IL"
        and cfg["identity"] == "Terminal"
        and all(
            isinstance(cfg[k], str) and cfg[k].strip() for k in ("authority", "version")
        ),
        "authority",
    )
    check(
        iso(cfg["from"]) <= iso(cfg["until"]) and set(cfg["exports"]) == set(FILES),
        "reference_window",
    )
    markets=cfg["bank_markets"]
    check(isinstance(markets,list) and markets and all(isinstance(v,str) and v.strip() for v in markets),"scope")
    refs = {}
    for role, name in FILES.items():
        p = folder / name
        check(p.resolve() == p and p.stat().st_size <= 2097152, "reference")
        count = len(refs)
        for sid, row in read_export(p.read_bytes(), cfg["exports"][role], role):
            check(sid not in refs, "identity")
            refs[sid] = row
        check(len(refs) > count, "empty_export")
    ids = match(base["bank"]["holdings"].values(), refs, base["ids"], markets)
    check(ids, "empty")
    return {
        "report": base["key"],
        "profile": cfg,
        "ids": ids,
        "identities": {k: refs[k] for k in ids},
        "review": review(base["bank"]["holdings"].values(), refs, ids),
    }


def locked(db, i, key):
    row = db.execute(
        "SELECT hash FROM sources WHERE kind=? AND point=? AND version=1",
        (KIND, str(i)),
    ).fetchone()
    if row:
        obj = imports.load(db, KIND, (str(i), 1, row[0]))
        check(obj["report"] == key, "mapping")
        return obj


def evidence(base, proposal, sid):
    """What an identity decision rests on. A change here voids the decision."""
    cfg = proposal["profile"]
    held = [h for h in base["bank"]["holdings"].values() if h["Security ID"] == sid]

    def values(key):
        return sorted({str(h.get(key) or "") for h in held})

    return {
        "security": sid,
        "bank_names": values("Security Name"),
        "asset_codes": values("asset_code"),
        "currencies": values("Currency"),
        "markets": values("Trading Market"),
        "reference_name": proposal["identities"][sid]["name"],
        "role": proposal["ids"][sid],
        "authority": cfg["authority"],
        "scope": cfg["scope"],
        "identity": cfg["identity"],
    }


def reusable(path, base, proposal):
    """Earlier approvals whose identity and evidence are unchanged."""
    current = {
        sid: imports.digest(evidence(base, proposal, sid)) for sid in proposal["review"]
    }
    found = {}
    with closing(imports.connect(path)) as db:
        rows = db.execute(
            "SELECT point,hash FROM sources WHERE kind=? AND version=1", (KIND,)
        ).fetchall()
        for point, h in sorted(rows, key=lambda r: int(r[0])):
            prior = imports.load(db, KIND, (point, 1, h))
            for sid, record in prior.get("decisions", {}).items():
                if record["evidence_hash"] != current.get(sid):
                    continue
                if record["decision"] == "approved":
                    found[sid] = {"reused_from_report": int(point), **record}
                else:
                    found.pop(sid, None)
    return found


def decide(path, base, proposal, decisions):
    """Every discrepancy is approved or rejected individually before the lock."""
    records = reusable(path, base, proposal)
    decisions = dict(decisions or {})
    check(
        set(decisions) == set(proposal["review"]) - set(records)
        and all(v in ("approved", "rejected") for v in decisions.values()),
        "unresolved",
    )
    at = datetime.now(UTC).isoformat()
    for sid, decision in decisions.items():
        item = evidence(base, proposal, sid)
        records[sid] = {
            "security": sid,
            "decision": decision,
            "evidence": item,
            "evidence_hash": imports.digest(item),
            "mapping_version": proposal["profile"]["version"],
            "approved_via": "local-dashboard",
            "at": at,
        }
    rejected = {k for k, v in records.items() if v["decision"] == "rejected"}
    ids = {k: v for k, v in proposal["ids"].items() if k not in rejected}
    check(ids, "empty")
    return dict(
        proposal,
        ids=ids,
        identities={k: proposal["identities"][k] for k in ids},
        decisions=records,
    )


def bind(path, base, proposal, decisions=None):
    import morning
    current=morning.base(path,base["report"])
    check(current["key"]==base["key"] and candidate(path, current) == proposal, "changed")
    obj = decide(path, current, proposal, decisions)
    i = base["report"]
    with closing(imports.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        check(
            db.execute("SELECT max(id) FROM reports").fetchone()[0] == i
            and imports.digest(imports.manifest(db, i)) == proposal["report"],
            "base",
        )
        check(
            not locked(db, i, base["key"])
            and not db.execute(
                "SELECT 1 FROM sources WHERE kind=? AND version=?",
                ("terminal-day-v1", i),
            ).fetchone(),
            "locked",
        )
        for point,h in db.execute("SELECT point,hash FROM sources WHERE kind=? AND version=1",(KIND,)):
            prior=imports.load(db,KIND,(point,1,h))["profile"]
            check(prior["version"]!=proposal["profile"]["version"] or prior==proposal["profile"],"conflict")
        db.execute(
            "INSERT INTO sources VALUES(?,?,?,?,?)",
            (KIND, str(i), 1, imports.digest(obj), json.dumps(obj)),
        )
