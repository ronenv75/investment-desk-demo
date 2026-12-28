"""Versioned valuation overlay. Original reports are always replayed and verified first."""

import json
from contextlib import closing
from pathlib import Path

import imports
from financial import calendar as cal
from ingestion.reader import check

KIND = "bank-valuation-v1"
FILE = "valuation-calendar.json"
DEMO_DB = "imports.sqlite"


def validate(binding, c, manifest):
    check(
        set(binding) == {"from", "until", "verified", "authority", "calendar", "funds"}
        and binding["verified"] is True
        and isinstance(binding["authority"], str)
        and binding["authority"].strip()
        and binding["calendar"] == c["version"],
        "calendar_authority",
    )
    days = cal.sessions(c, binding["from"], binding["until"])
    funds = binding["funds"]
    check(
        isinstance(funds, list)
        and funds
        and len(set(funds)) == len(funds)
        and all(manifest["fund_dates"].get(f) in days for f in funds),
        "calendar_applicability",
    )
    return days


def bind(path, i, binding):
    imports.replay(path, i)
    c = cal.calendar()
    with closing(imports.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        m = imports.manifest(db, i)
        validate(binding, c, m)
        obj = {
            "binding": binding,
            "schedule": c,
            "report": imports.digest(m),
            "method": KIND,
        }
        check(
            not db.execute(
                "SELECT 1 FROM sources WHERE kind=? AND point=?", (KIND, str(i))
            ).fetchone(),
            "locked",
        )
        db.execute(
            "INSERT INTO sources VALUES(?,?,?,?,?)",
            (KIND, str(i), 1, imports.digest(obj), json.dumps(obj)),
        )


def bound(db, i, m):
    row = db.execute(
        "SELECT hash FROM sources WHERE kind=? AND point=? AND version=1",
        (KIND, str(i)),
    ).fetchone()
    if row:
        obj = imports.load(db, KIND, (str(i), 1, row[0]))
        check(
            obj["report"] == imports.digest(m) and obj["method"] == KIND,
            "calendar_version_mismatch",
        )
        return obj


def unavailable(r, a, reason, earlier=True):
    daily=r["comparisons"]["daily"]
    if daily["status"]=="VALID" and daily.get("day") and reason!="mixed_fund_dates":
        r["comparisons"]["last_available"]={**daily,"status":"WARNING","reason":"history_gap",
          "positions":{k:dict(v,weight_hit=None) for k,v in daily["positions"].items()}}
    # Without any earlier snapshot the engine's own reason stays the accurate one.
    for name, cmp in r["comparisons"].items():
        if name not in ("selected", "last_available"):
            if not earlier and cmp["status"] == "UNAVAILABLE":
                continue
            cmp.clear()
            cmp.update(
                day=None,
                version=None,
                status="UNAVAILABLE",
                reason=reason,
                positions={},
            )
    a["daily"] = {
        k: v for k, v in r["comparisons"]["daily"].items() if k != "positions"
    }
    a["missing_positions"] = {}
    for item in r["market"].values():
        item.update(yield_bp=None,spread_bp=None,triggers=[])
    a["events"] = [e for e in a["events"] if e["type"] == "exposure"]
    r["valuation_warning"] = reason


def synthetic(path, m):
    """Explicitly isolated workflows. Both markers separate them from business data."""
    if m.get("environment") == "development":
        return True
    # The demonstration archive. Business reports live in another file.
    return Path(path).name == DEMO_DB and "confirmed_unrated" not in m["mapping"]


def view(path, i, fund=None, selected=None):
    """Current business interpretation. imports.replay keeps the recorded result."""
    r, a, data, m = imports.replay(path, i, fund, selected)
    if synthetic(path, m):
        return r, a, data, m
    if "fund_pairs" not in m:
        # No per-fund valuation dates, so no calendar can ever apply.
        earlier = any(day < r["day"] for day in data)
        unavailable(r, a, "missing_calendar", earlier)
        r["recorded_only"] = True
        return r, a, data, m
    with closing(imports.connect(path)) as db:
        db.execute("BEGIN")
        obj = bound(db, i, m)
        funds = {fund} if fund else set(m["fund_dates"])
        if obj and funds <= set(obj["binding"]["funds"]):
            binding, c = obj["binding"], obj["schedule"]
            days = validate(binding, c, m)
            derived = {**m, "config": {**m["config"], "calendar": days}}
            r, a, data, _ = imports.valuation_build(db, derived, fund, selected)
            r["valuation_version"] = (KIND, c["version"], imports.digest(obj))
            if len(set(r["fund_dates"].values())) > 1:
                unavailable(r, a, "mixed_fund_dates")
            elif cal.previous(r["day"], c) not in days:
                unavailable(r, a, "calendar_out_of_range")
            elif r["comparisons"]["daily"]["status"] != "VALID":
                r["valuation_warning"] = "missing_snapshot"
        else:
            earlier = any(day < r["day"] for day in data)
            unavailable(r, a, "missing_calendar", earlier)
    return r, a, data, m


def offer(st, path, i, m):
    with closing(imports.connect(path)) as db:
        if bound(db, i, m):
            return
    file = Path(path).parent / FILE
    if not file.is_file():
        return
    try:
        check(file.resolve().parent == Path(path).parent.resolve(), "calendar_path")
        cfg = imports.decode_profile(file.read_bytes())
        validate(cfg, cal.calendar(), m)
        with st.expander("אימות תחולת לוח השיערוך לדוח"):
            st.json(cfg)
            if st.button(
                "אימתתי את האסמכתה ואת תחולת הלוח. נעילה לדוח", key=f"calendar_bind_{i}"
            ):
                check(cfg == imports.decode_profile(file.read_bytes()), "changed")
                bind(path, i, cfg)
                st.rerun()
    except (ValueError, KeyError, TypeError, OSError):
        st.warning("לא ניתן לאמת את לוח השיערוך לדוח.")
