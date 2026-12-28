"""The four business screens over the verified bank archive.

Hebrew RTL, Decimal only. Every figure comes from an existing verified source. A
missing value is shown as missing and never as zero. Tables are HTML so that the dark
theme stays dark, with sorting, filtering and search done here on exact values.
"""

import sqlite3
from datetime import date, timedelta
from decimal import Decimal as D
from pathlib import Path

import streamlit as st

import bank_policy as bp
import business_view as bv
import first_page
import folder_import
import global_snapshot
import imports
import morning as mo
import morning_ui
import snapshot_history as sh
import valuation as derived
from desk import cards, e, events, html, ltr, table
from financial.metrics import display
from import_ui import (
    bank_chart,
    capture_status,
    choose,
    dictionary_control,
    fund_control,
    market_panel,
    open_report,
    source_warnings,
    summary,
    upload,
)
from ingestion.dictionary import LABELS

S = st.session_state
EXPECTED = (ValueError, KeyError, TypeError, ArithmeticError, sqlite3.Error, OSError)
LEVEL_TEXT = {"RED": "חריגה", "AMBER": "בגבול", "GREEN": "תקין", "NEUTRAL": "לא נבדק"}
BOND_CODES = ("009", "010", "012", "013")
EQUITY_CODE = "001"
CATEGORIES = {
    "breach": "חריגת מדיניות",
    "boundary": "חשיפה בגבול",
    "equity": "שוק · מניות",
    "bond": "שוק · אג״ח",
    "holding": "שינוי אחזקה",
    "quality": "איכות נתונים",
}
NAV_TEXT = {"ok": "תקין", "warning": "אזהרה", "blocked": "חסום"}
# shares, ETFs, participation units, warrants, calls, puts, corporate and government
# bonds, interest and dividends receivable
SHOWN_ASSETS = frozenset(
    ["001", "051", "003", "006", "014", "015", "010", "012", "212", "213"]
)
PRIORITY = {"HIGH": "גבוהה", "NORMAL": "רגילה", "INFO": "מידע"}
REASONS = {
    "missing_calendar": "אין לוח שיערוך מאומת לקרן",
    "calendar_out_of_range": "אין כיסוי לוח לתאריך הקודם",
    "missing_snapshot": "חסר דוח ביום המסחר הקודם",
    "mixed_fund_dates": "תאריכי שיערוך שונים בין קרנות",
}


# ---------------------------------------------------------------- pure helpers


NAV_COLOR = {"blocked": "RED", "warning": "AMBER", "ok": "GREEN"}


def nav_state(c):
    if c.get("blocked") or c.get("nav_status") == "blocked":
        return "blocked"
    return "ok" if c.get("nav_status") == "ok" else "warning"


def rounded(x):
    return plain(display(D(x))) if x is not None else plain(None)


def percent(x, unit="", *, change=False):
    if x is None:
        return '<span class="muted">חסר</span>'
    prefix = "+" if change and x is not None and D(x) > 0 else ""
    label = prefix + rounded(x) + unit
    if x is not None and D(x) and not D(display(D(x))):
        label = ("0 < x < 0.01" if D(x) > 0 else "-0.01 < x < 0") + unit
    short = ltr(
        label,
        ("up" if D(x) > 0 else "down") if change and D(x) else "",
    )
    if rounded(x) == plain(x):
        return short
    return (
        "<details><summary>"
        + short
        + "</summary>"
        + ltr(plain(x) + unit)
        + "</details>"
    )


def plain(x):
    """Exact decimal text without exponent or trailing zeros. Missing stays missing."""
    if x is None:
        return "חסר"
    x = D(x)
    number = format(x if x else D(0), ",f")
    return number.rstrip("0").rstrip(".") if "." in number else number


def money(x):
    """Exact amount with thousands separators. Missing stays missing."""
    return "חסר" if x is None else format(D(x), ",f")


def signed(x, unit=""):
    if x is None:
        return '<span class="muted">חסר</span>'
    x = D(x)
    if unit in ("%", " pp"):
        return percent(x, unit, change=True)
    tone = "up" if x > 0 else "down" if x < 0 else ""
    return ltr(("+" if x > 0 else "") + plain(x) + unit, tone)


def fund_names(s):
    return {
        h["Fund ID"]: h.get("Fund Name")
        for h in s["holdings"].values()
        if h.get("Fund Name")
    }


def fund_label(f, names):
    return f"{names[f]} · {f}" if names.get(f) else f


def chip(level):
    return f'<span class="chip {level}">{LEVEL_TEXT.get(level, level)}</span>'


def unit_count(s, f):
    return sum(
        1
        for h in s["holdings"].values()
        if h["Fund ID"] == f and h.get("classification") == "Securities"
    )


def total_nav(s, funds):
    values = [s["reconciliation"][f].get("nav") for f in funds]
    return None if any(v is None for v in values) else sum(map(D, values), D(0))


def policy_state(path, i):
    """Single source of the policy picture for every screen."""
    local = (path.parent / bp.FILE).is_file()
    out = {"cfg": None, "funds": {}, "status": "none", "local": local, "reason": None}
    try:
        cfg = out["cfg"] = bp.bound(path, i)
    except EXPECTED:
        out["status"] = "blocked"
        out["reason"] = "ארכיון המדיניות אינו קריא או אינו תקין"
        return out
    if not cfg:
        out["reason"] = (
            "קיימת מדיניות מקומית שטרם נעולה לדוח זה"
            if local
            else "לא נקבעה מדיניות לדוח זה"
        )
        return out
    try:
        bank = mo.base(path, i)["bank"]
        bp.isolated(cfg, path)
        bp.applicable(bank, cfg)
        out["funds"] = {f: bp.measure(bank, f, cfg) for f in sorted(bank["fund_dates"])}
        out["status"] = "ok"
    except EXPECTED:
        out["status"] = "blocked"
        out["reason"] = "המדיניות אינה תואמת לדוח, לסביבה או לכל הקרנות והמגבלות"
    return out


def market_state(path, i, fund=None, *, selectors=False):
    """Verified Terminal comparison on the report's fixed universe, or why none exists."""
    try:
        b = mo.base(path, i)
    except EXPECTED:
        return {"state": "blocked", "reason": "לא ניתן לאמת את סל הניירות של הדוח"}
    total = len({h["Security ID"] for h in b["bank"]["holdings"].values()})
    out = {"state": "none", "ids": len(b["ids"]), "universe": total, "rows": {}}
    if not b["ids"]:
        out["reason"] = (
            "אין ניירות עם מזהה ציבורי מאומת בסל הדוח. מזהים סינתטיים אינם נשלחים לספק."
        )
        return out
    if "mapping" not in b:
        out["state"] = "blocked"
        out["reason"] = (
            "זהות הניירות לא אומתה מול מיפוי Terminal נעול לדוח. תצפיות גולמיות אינן מחושבות."
        )
        return out
    try:
        saved = mo.history(path, b)
    except EXPECTED:
        out["state"], out["reason"] = "blocked", "היסטוריית התצפיות אינה עוברת אימות"
        return out
    days = sorted(saved)
    if not days:
        out["reason"] = "טרם נשמרו תצפיות Terminal מאומתות לדוח זה"
        return out
    current = days[-1]
    prior = days[-2] if len(days) > 1 else None
    if selectors and morning_ui.local_access():
        with st.expander("ימי שוק מאומתים לסל הדוח"):
            current, prior = morning_ui.market_dates(i, saved)
    if not all(mo.bound_to(b, saved[d]) for d in (current, prior) if d):
        out["state"], out["reason"] = (
            "blocked",
            "זהות הניירות בתצפית לא אומתה מול המיפוי הנעול. אין התראות שוק.",
        )
        return out
    rows, events = mo.overview(b, saved[current], saved.get(prior), fund)
    out.update(state="ok", day=current, prior=prior, rows=rows, events=events)
    return out


def alert_limit(row):
    if row["status"] == "AT_LIMIT":
        return row["value"]
    return row["minimum"] if row["status"] == "BELOW" else row["maximum"]


def matches_fund(owners, fund):
    return fund == "all" or owners == "—" or fund in owners.split(", ")


def market_availability(market, scope):
    """Per market kind, whether the funds in scope were evaluated: (ok, partial note)."""
    out = {}
    for kind in ("equity", "bond"):
        rows = [
            r
            for r in market["rows"].values()
            if r["kind"] == kind and set(r.get("funds", {})) & set(scope)
        ]
        have = [
            r
            for r in rows
            if any(r[k] is not None for k in ("price", "yield_bp", "spread_bp"))
        ]
        if not have:
            out[kind] = (False, "אין שינוי שוק מאומת להשוואה בקרן הנבחרת")
            continue
        owning = {f for r in rows for f in r["funds"] if f in scope}
        covered = {f for r in have for f in r["funds"] if f in scope}
        partial = len(have) < len(rows) or covered != owning
        out[kind] = (
            True,
            f"כיסוי חלקי · {len(have)}/{len(rows)} ניירות · {len(covered)}/{len(owning)} קרנות"
            if partial
            else None,
        )
    return out


BLOCKED = "חסום"


def availability(done, total, reason):
    """Single verdict rule: none evaluable, fully evaluated, or partial (never a silent zero)."""
    if not total or not done:
        return False, reason
    if done < total:
        return True, f"כיסוי חלקי · {done}/{total} קרנות"
    return True, None


def collect(ctx, fund="all"):
    """Every alert across the six categories, plus which categories were evaluated.

    Availability is computed for the effective scope: the report, the top-bar fund and the
    secondary alert fund filter. A fund outside the verified market data is not evaluated.
    """
    items, evaluated = [], {k: (False, None) for k in CATEGORIES}
    _names, pol, market = ctx["names"], ctx["policy"], ctx["market"]
    funds = ctx["funds"] if fund == "all" else [f for f in ctx["funds"] if f == fund]
    if not funds:
        return [], {k: (False, "הקרן אינה בהיקף הדוח") for k in CATEGORIES}
    evaluated["quality"] = (True, None)
    if pol["status"] == "ok":
        rows = bv.policy_rows({f: pol["funds"][f] for f in funds})
        unverified = {r["fund"] for r in rows if r["level"] == "NEUTRAL"}
        done = len(
            [
                f
                for f in funds
                if f not in unverified and any(r["fund"] == f for r in rows)
            ]
        )
        evaluated["breach"] = evaluated["boundary"] = availability(
            done, len(funds), "חסרים נתוני חשיפה לחלק מהבדיקות"
        )
        for r in rows:
            if r["level"] not in ("RED", "AMBER"):
                continue
            red = r["level"] == "RED"
            limit = alert_limit(r)
            items.append(
                {
                    "category": "breach" if red else "boundary",
                    "priority": "HIGH" if red else "NORMAL",
                    "fund": r["fund"],
                    "subject": r["title"],
                    "actual": r["value"],
                    "limit": limit,
                    "magnitude": r["gap"],
                    "text": r["label"],
                    "source": f"מדיניות {pol['cfg']['version']} · K בנק",
                    "detail": {
                        k: str(v)
                        for k, v in r.items()
                        if k in ("value", "minimum", "maximum", "status", "gap")
                    },
                }
            )
    else:
        reason = pol["reason"] or "לא נבדק"
        if pol["status"] == "blocked":
            reason = f"{BLOCKED} · {reason}"
        evaluated["breach"] = evaluated["boundary"] = (False, reason)
    if market["state"] == "ok":
        evaluated.update(market_availability(market, funds))
        for ev in market["events"]:
            row = market["rows"].get(ev["security"], {})
            if not set(row.get("funds", {})) & set(funds):
                continue
            cat = "equity" if row.get("kind") == "equity" else "bond"
            if not evaluated[cat][0]:
                evaluated[cat] = (True, None)
            items.append(
                {
                    "category": cat,
                    "priority": "NORMAL",
                    "fund": ", ".join(sorted(row.get("funds", {}))) or "—",
                    "subject": f"{row.get('name', ev['security'])} ({ev['security']})",
                    "actual": None,
                    "limit": None,
                    "magnitude": None,
                    "text": " · ".join(sorted(ev["reasons"])),
                    "source": f"Terminal {market['day']}",
                    "detail": {k: str(v) for k, v in ev.items() if k != "reasons"},
                }
            )
    else:
        reason = market.get("reason")
        if market["state"] == "blocked":
            reason = f"{BLOCKED} · {reason}"
        evaluated["equity"] = evaluated["bond"] = (False, reason)
    daily = ctx["r"].get("comparisons", {}).get("daily", {})
    valid = bool(
        daily.get("status") == "VALID"
        and daily.get("day")
        and not ctx.get("mixed")
        and not ctx["r"].get("valuation_warning")
    )
    eligible = [
        f for f in funds if nav_state(ctx["s"]["reconciliation"][f]) != "blocked"
    ]
    if not valid:
        evaluated["holding"] = (False, "אין יום שיערוך רציף מאומת")
    elif not eligible:
        evaluated["holding"] = (False, f"{BLOCKED} · NAV לא תקין בקרנות בהיקף")
    else:
        done, note = availability(len(eligible), len(funds), "")
        evaluated["holding"] = (True, note and note + " · NAV חסום בשאר")
    if valid:
        for key, delta in daily.get("positions", {}).items():
            pos = ctx["r"]["positions"].get(key)
            if (
                not pos
                or pos["fund"] not in funds
                or delta.get("weight_hit") is not True
                or delta.get("weight") is None
                or delta.get("reason")
            ):
                continue
            if pos["fund"] not in eligible:
                continue
            items.append(
                {
                    "category": "holding",
                    "priority": "NORMAL",
                    "fund": pos["fund"],
                    "subject": pos["security"],
                    "actual": delta["weight"],
                    "limit": None,
                    "magnitude": None,
                    "text": "שינוי משקל יומי בנקודות אחוז",
                    "source": daily["day"],
                    "detail": {k: str(v) for k, v in delta.items()},
                }
            )
    for f in funds:
        c = ctx["s"]["reconciliation"][f]
        if nav_state(c) != "ok":
            items.append(
                {
                    "category": "quality",
                    "priority": "HIGH" if nav_state(c) == "blocked" else "NORMAL",
                    "fund": f,
                    "subject": "התאמת NAV",
                    "actual": c.get("difference"),
                    "limit": None,
                    "magnitude": None,
                    "text": f"סטטוס {NAV_TEXT[nav_state(c)]}",
                    "source": "בקרת NAV",
                    "detail": {
                        k: str(c.get(k))
                        for k in ("nav", "calculated_nav", "difference")
                    },
                }
            )
    if warning := ctx["r"].get("valuation_warning"):
        items.append(
            {
                "category": "quality",
                "priority": "NORMAL",
                "fund": "—",
                "subject": "לוח שיערוך",
                "actual": None,
                "limit": None,
                "magnitude": None,
                "text": REASONS.get(warning, warning)
                + " · אין השוואת אחזקות יומית רציפה או התראות כמות יומיות",
                "source": "לוח שיערוך",
                "detail": {"reason": warning},
            }
        )
    covered = sum(a for a, _ in (ctx["r"]["coverage"][f] for f in funds))
    total = sum(b for _, b in (ctx["r"]["coverage"][f] for f in funds))
    if total and covered < total:
        items.append(
            {
                "category": "quality",
                "priority": "INFO",
                "fund": "—",
                "subject": "כיסוי שוק",
                "actual": None,
                "limit": None,
                "magnitude": None,
                "text": f"{covered}/{total} אחזקות עם התאמת שוק. השאר מוחרגות מחישובים התלויים במיפוי.",
                "source": "מיפוי Terminal",
                "detail": {"covered": covered, "total": total},
            }
        )
    order = {"HIGH": 0, "NORMAL": 1, "INFO": 2}
    items.sort(
        key=lambda x: (order[x["priority"]], list(CATEGORIES).index(x["category"]))
    )
    return items, evaluated


# --------------------------------------------------------------- context & bar


def default_report(records):
    """The newest valuation date, not the last file imported."""
    return max(records, key=lambda r: (r[1], r[0]))[0]


def context(path, records):
    """Shared selectors and the verified data every screen reads."""
    ids = [r[0] for r in records]
    labels = {i: f"דוח #{i} · שיערוך {d}" for i, d, _ in records}
    left, mid, right, last = st.columns([1.4, 1.4, 1.4, 1], vertical_alignment="bottom")
    if S.get("file_id") not in ids:
        S.file_id = default_report(records)
    i = left.selectbox("דוח", ids, key="file_id", format_func=labels.get)
    r, a, data, m = derived.view(path, i)
    day = r["day"]
    s = data[day]
    names = fund_names(s)
    funds = sorted(s["coverage"])
    if S.get("file_fund") not in ["all", *funds]:
        S.file_fund = "all"
    f = mid.selectbox(
        "קרן",
        ["all", *funds],
        key="file_fund",
        format_func=lambda x: "כל הקרנות" if x == "all" else fund_label(x, names),
    )
    if S.get("file_period") not in sh.PERIODS:
        S.file_period = "daily"
    mixed = f == "all" and len(set(s.get("fund_dates", {}).values())) > 1
    if f != "all":
        # A fund is compared on its own valuation date and its own timeline.
        r, a, data, m = derived.view(path, i, f)
        day = r["day"]
        s = data[day]
    period = right.selectbox(
        "תקופת השוואה",
        list(sh.PERIODS),
        key="file_period",
        format_func=sh.PERIODS.get,
        disabled=mixed,
    )
    selected = None
    if period == "selected":
        latest = date.fromisoformat(day) - timedelta(days=1)
        if S.get("file_date") and S.file_date > latest:
            S.pop("file_date")
        selected = last.date_input(
            "תאריך יעד",
            value=date.fromisoformat(
                max((d for d in data if d < day), default=None)
                or (date.fromisoformat(day) - timedelta(days=1)).isoformat()
            ),
            max_value=latest,
            key="file_date",
        ).isoformat()
    scope = funds if f == "all" else [f]
    verified = None
    if period == "verified":
        # Only a calendar-verified consecutive valuation day qualifies.
        daily = r["comparisons"].get("daily", {})
        verified = daily.get("day") if daily.get("status") == "VALID" else None
    cmp = sh.compare(data, day, scope, period, selected, verified)
    return {
        "path": path,
        "i": i,
        "r": r,
        "a": a,
        "data": data,
        "m": m,
        "s": s,
        "day": day,
        "names": names,
        "funds": scope,
        "all_funds": funds,
        "fund": f,
        "period": period,
        "mixed": mixed,
        "cmp": cmp,
        "policy": policy_state(path, i),
        "market": market_state(path, i, None if f == "all" else f, selectors=True),
    }


def notices(ctx):
    """Valuation, legacy and capture notices, and the policy provenance line."""
    r, m = ctx["r"], ctx["m"]
    if ctx["market"]["state"] == "blocked":
        st.warning(ctx["market"]["reason"])
    if ctx["mixed"]:
        st.info("תאריכי השיערוך שונים. בחרו קרן להשוואה לפי תאריכי השיערוך שלה.")
    if "capture" in m:
        capture_status(m["confirmed"], m["capture"])
    if reason := r.get("valuation_warning"):
        st.warning(
            "אין השוואת אחזקות יומית רציפה או התראות כמות יומיות · "
            + REASONS.get(reason, reason)
            + " · שיערוך קודם זמין הוא להשוואה היסטורית בלבד."
        )
    if r.get("recorded_only"):
        st.warning(
            "דוח ישן · תוצאות כפי שנרשמו בזמן היבוא אינן מאומתות לפעולה. המקור נשמר לשחזור."
        )
    # Provenance, warnings and the local-policy lock offer. It also feeds the alert engine.
    ctx["has_policy"] = "fund_pairs" in m and morning_ui.policy(
        ctx["path"], ctx["i"], ctx["s"], r, ctx["a"]
    )


def detail(ctx):
    """The historical Terminal day view. Only reports with per-fund valuation dates."""
    market = ctx["market"]
    return (
        market["state"] == "ok"
        and "fund_pairs" in ctx["m"]
        and morning_ui.morning_view(
            ctx["path"],
            ctx["i"],
            ctx["fund"],
            ctx["a"],
            (market["day"], market["prior"]),
        )
    )


def basis_line(ctx):
    c = ctx["cmp"]
    if ctx["period"] in ("mtd", "ytd") and c.get("base") == ctx["day"]:
        text = f"בסיס בפועל {ltr(c['base'])} · הדוח הנבחר הוא בסיס התקופה. טרם הצטבר שינוי ואין שתי תצפיות נפרדות."
    elif c.get("base"):
        gap = f" · פער {c['gap']} ימים"
        text = (
            f"יעד {ltr(c['target'])} · בסיס בפועל {ltr(c['base'])}{gap} · "
            "השוואת צילומי דוחות, אינה עסקה או תשואה"
        )
    else:
        text = f"יעד {ltr(c['target'] or '—')} · בסיס לא זמין · {e(c['reason'])}"
    check = ctx["r"].get("comparisons", {}).get("daily", {})
    warning = ctx["r"].get("valuation_warning")
    valid = check.get("status") == "VALID" and check.get("day") and not warning
    daily = (
        "מאומת"
        if valid
        else "חסום · " + e(REASONS.get(warning, warning or "אין בסיס יומי מאומת"))
    )
    html(
        f'<div class="note">שיערוך {ltr(ctx["day"])} · {sh.PERIODS[ctx["period"]]} · {text}'
        f" · השוואה יומית רציפה: {daily}</div>"
    )


def reason_box(text):
    html(f'<div class="reason">{e(text)}</div>')


# ------------------------------------------------------------------- overview


def policy_level(levels):
    return next(
        (level for level in ("RED", "NEUTRAL", "AMBER") if level in levels), "GREEN"
    )


def policy_table(ctx):
    pol = ctx["policy"]
    if pol["status"] != "ok":
        reason_box(pol["reason"] + " · אין קביעת עמידה במדיניות")
        return []
    rows = bv.policy_rows({f: pol["funds"][f] for f in ctx["funds"]})
    by_fund = {}
    for r in rows:
        by_fund.setdefault(r["fund"], {})[r["key"]] = r
    out = []
    for f, cols in by_fund.items():
        levels = [c["level"] for c in cols.values()]
        worst = policy_level(levels)
        out.append(
            [
                e(fund_label(f, ctx["names"])),
                *[
                    percent(cols[k]["value"], "%")
                    + f' <small class="muted">({percent(cols[k]["minimum"])}–{percent(cols[k]["maximum"])})</small> '
                    + chip(cols[k]["level"])
                    for k in bv.ORDER
                ],
                chip(worst),
            ]
        )
    table(
        "חשיפת קרנות מול מדיניות",
        "קרן|מניות (טווח)|מט״ח (טווח)|אג״ח חיובי (טווח)|מצב",
        out,
    )
    return rows


def holdings_changes(ctx, limit=8):
    c = ctx["cmp"]
    if c.get("base") == ctx["day"]:
        reason_box("הדוח הנבחר הוא בסיס התקופה · אין שתי תצפיות נפרדות")
        return
    if not c.get("base"):
        reason_box("אין בסיס להשוואת אחזקות · " + (c.get("reason") or ""))
        return
    rows = c["rows"]
    counts = {k: sum(r["status"] == k for r in rows) for k in ("חדשה", "נגרעה")}
    counts["שינוי כמות"] = sum(r["status"] in ("עלייה", "ירידה") for r in rows)
    counts["ללא שינוי בכמות"] = sum(r["status"] == "ללא שינוי בכמות" for r in rows)
    st.caption(
        " · ".join(f"{k} {v}" for k, v in counts.items())
        + " · שינוי באחזקה אינו עסקה מאושרת"
    )
    moved = sorted(
        (r for r in rows if r["dvalue"] is not None and r["dvalue"] != 0),
        key=lambda r: abs(r["dvalue"]),
        reverse=True,
    )[:limit]
    table(
        "שינויי אחזקות מובילים (שווי ₪)",
        "קרן|נייר|סטטוס|כמות בבסיס|כמות נוכחית|Δ שווי ₪|Δ משקל נק׳ אחוז",
        [
            [
                ltr(r["fund"]),
                e(f"{r['name'] or ''} {r['id']}"),
                e(r["status"]),
                ltr(plain(r["qty0"])),
                ltr(plain(r["qty"])),
                signed(r["dvalue"]),
                percent(r["dweight"], change=True),
            ]
            for r in moved
        ],
    )
    exp = [x for x in c["exposures"] if x["fund"] in ctx["funds"]]
    table(
        "שינוי בחשיפות המדווחות (K בנק, נקודות אחוז)",
        "קרן|חשיפה|בסיס|נוכחי|שינוי",
        [
            [
                ltr(x["fund"]),
                e({"319": "מניות", "320": "מט״ח", "326": "אג״ח חיובי"}[x["code"]]),
                percent(x["base"]),
                percent(x["current"]),
                signed(x["delta"], " pp"),
            ]
            for x in exp
        ],
    )


def market_movements(ctx, kind, title):
    mk = ctx["market"]
    if mk["state"] != "ok":
        reason_box(f"{title} · לא נבדק · {mk.get('reason', '')}")
        return
    rows = [x for x in mk["rows"].values() if x["kind"] == kind]
    ok = [
        x
        for x in rows
        if x["price"] is not None
        or x["yield_bp"] is not None
        or x["spread_bp"] is not None
    ]
    st.caption(
        f"{title} · {mk['day']} מול {mk['prior'] or 'ללא בסיס'} · כיסוי {len(ok)}/{len(rows)}"
        " · שינוי מחיר מותאם בלבד, אינו תשואה כוללת"
    )
    if kind == "equity":
        ok.sort(key=lambda x: abs(x["price"] or 0), reverse=True)
        heads, line = (
            "נייר|שינוי מחיר %",
            lambda x: [e(x["name"]), percent(x["price"], change=True)],
        )
    else:
        ok.sort(key=lambda x: abs(x["yield_bp"] or 0), reverse=True)
        heads = "נייר|שינוי מחיר %|תשואה (bp)|מרווח (bp)|מח״מ"
        line = lambda x: [
            e(x["name"]),
            percent(x["price"], change=True),
            signed(x["yield_bp"]),
            signed(x["spread_bp"]),
            signed(x["duration"]),
        ]
    table(title, heads, [line(x) for x in ok[:8]], empty="אין שינויים מאומתים")


def morning_page(ctx):
    """The first page, with the previous overview one click away."""
    first, more = st.tabs(["תמונת בוקר", "עוד בסקירה"])
    with first:
        items, evaluated = collect(ctx)
        # "Yesterday" stays yesterday: the period selector belongs to the other tab.
        daily = sh.compare(ctx["data"], ctx["day"], ctx["funds"], "daily")
        first_page.render(
            {**ctx, "evaluated": evaluated, "cmp": daily},
            items,
            lambda f: fund_label(f, ctx["names"]) if f != "—" else f,
        )
        fund_buttons(ctx)
    with more:
        overview(ctx)


def fund_buttons(ctx):
    for col, x in zip(st.columns(len(ctx["all_funds"])), ctx["all_funds"], strict=True):
        col.button(
            "ניתוח הקרן · " + fund_label(x, ctx["names"]),
            key="import_" + x,
            on_click=choose,
            args=(x,),
            width="stretch",
        )


def overview(ctx):
    global_snapshot.render(ctx["path"].parent, ctx["day"])
    s, funds = ctx["s"], ctx["funds"]
    basis_line(ctx)
    rows = (
        bv.policy_rows({f: ctx["policy"]["funds"][f] for f in funds})
        if ctx["policy"]["status"] == "ok"
        else []
    )
    summ = bv.summary(rows)
    groups = {}
    for f in funds:
        day = s.get("fund_dates", {}).get(f)
        groups.setdefault(day or f"חסר · {f}", []).append(f)
    nav_label = "<br>".join(
        (ltr(day) + " · " if len(groups) > 1 else "")
        + ltr(money(total_nav(s, group)))
        + " ₪"
        for day, group in sorted(groups.items())
    )
    states = [nav_state(s["reconciliation"][f]) for f in funds]
    state = (
        "blocked" if "blocked" in states else "warning" if "warning" in states else "ok"
    )
    covered = sum(a for a, _ in (ctx["r"]["coverage"][f] for f in funds))
    total = sum(b for _, b in (ctx["r"]["coverage"][f] for f in funds))
    ok_policy = ctx["policy"]["status"] == "ok" and not summ["unavailable"]
    cards(
        [
            (
                "שווי נכסים נקי",
                nav_label,
                f"{len(funds)} קרנות",
                "NEUTRAL",
            ),
            (
                "חריגות מדיניות בפועל",
                summ["breaches"] if ok_policy else "לא נבדק",
                "אחרי החלת הסף על הערך המדויק",
                ("RED" if summ["breaches"] else "GREEN") if ok_policy else "NEUTRAL",
            ),
            (
                "חשיפות בדיוק בגבול",
                summ["boundaries"] if ok_policy else "לא נבדק",
                "ללא חריגה",
                ("AMBER" if summ["boundaries"] else "GREEN")
                if ok_policy
                else "NEUTRAL",
            ),
            (
                "התאמת NAV",
                NAV_TEXT[state],
                f"כיסוי שוק {covered}/{total}",
                NAV_COLOR[state],
            ),
        ]
    )
    policy_table(ctx)
    items, evaluated = collect(ctx)
    attention = [x for x in items if x["category"] in ("breach", "boundary")]
    st.subheader("אירועים הדורשים תשומת לב")
    if not evaluated["breach"][0] and rows:
        reason_box(str(evaluated["breach"][1]))
    if evaluated["breach"][0] and not attention:
        st.success("אין חריגות או חשיפות בגבול בקרנות שנבחרו")
    elif attention:
        table(
            "חריגות וגבולות",
            "קרן|חשיפה|ערך|גבול %|חריגה (נק׳ אחוז)|סטטוס",
            [
                [
                    e(
                        ", ".join(
                            fund_label(f, ctx["names"]) for f in x["fund"].split(", ")
                        )
                    ),
                    e(x["subject"]),
                    percent(x["actual"], "%"),
                    percent(x["limit"], "%"),
                    percent(x["magnitude"]),
                    chip("RED" if x["category"] == "breach" else "AMBER"),
                ]
                for x in attention
            ],
        )
    st.caption("התראות שינוי תקופתי, שוק ואיכות נתונים מרוכזות במרכז ההתראות.")
    st.subheader("שינויי אחזקות וחשיפות")
    holdings_changes(ctx)
    left, right = st.columns(2)
    with left:
        market_movements(ctx, "equity", "תנועות מניות משמעותיות")
    with right:
        market_movements(ctx, "bond", "שינויי מחיר, תשואה ומרווח באג״ח")
    if ctx["market"]["state"] == "ok":
        with st.expander("פירוט שוק היסטורי"):
            detail(ctx)
    with st.expander("מידע טכני ואיכות נתונים"):
        source_warnings(s, ctx["policy"]["status"] == "ok")
        fund_control(s)
        st.json({k: v for k, v in ctx["m"].items() if k != "item_types"})


# --------------------------------------------------------------------- alerts


def alerts(ctx):
    basis_line(ctx)
    st.caption(
        "המדיניות נבדקת מול הדוח שנבחר. התקופה משנה רק את ההשוואה ההיסטורית. המסננים הבאים חלים על ההתראות בלבד."
    )
    scope = (ctx["i"], ctx["fund"])
    if S.get("alert_scope") != scope:
        S.alert_scope = scope
        S.alert_fund = "all"
    c1, c2, c3 = st.columns(3)
    fund = c1.selectbox(
        "סינון התראות לפי קרן",
        ["all", *ctx["funds"]],
        key="alert_fund",
        format_func=lambda x: (
            "כל הקרנות" if x == "all" else fund_label(x, ctx["names"])
        ),
    )
    cat = c2.selectbox(
        "קטגוריה",
        ["all", *CATEGORIES],
        key="alert_category",
        format_func=lambda x: "כל הקטגוריות" if x == "all" else CATEGORIES[x],
    )
    pr = c3.selectbox(
        "עדיפות",
        ["all", *PRIORITY],
        key="alert_priority",
        format_func=lambda x: "כל העדיפויות" if x == "all" else PRIORITY[x],
    )
    items, evaluated = collect(ctx, fund)
    shown = [
        x
        for x in items
        if matches_fund(x["fund"], fund)
        and (cat == "all" or x["category"] == cat)
        and (pr == "all" or x["priority"] == pr)
    ]
    counts = {k: sum(x["category"] == k for x in shown) for k in CATEGORIES}

    def card(k):
        ok, why = evaluated[k]
        level = {
            "breach": "RED",
            "boundary": "AMBER",
        }.get(k, "NEUTRAL")
        value = (
            "—"
            if cat not in ("all", k)
            else counts[k]
            if ok or counts[k]
            else BLOCKED
            if str(why).startswith(BLOCKED)
            else "לא נבדק"
        )
        return (
            CATEGORIES[k],
            value,
            "" if cat not in ("all", k) else e(why or ""),
            level if counts[k] else "NEUTRAL",
        )

    cards([card(k) for k in list(CATEGORIES)[:3]])
    cards([card(k) for k in list(CATEGORIES)[3:]])
    if not shown:
        scoped = [v for k, v in evaluated.items() if cat in ("all", k)]
        if all(ok for ok, _ in scoped) and not any(why for _, why in scoped):
            st.success("נבדק ללא התראות בבחירה")
        elif all(ok for ok, _ in scoped):
            st.info("נבדק חלקית ללא התראות בבחירה. כיסוי חלקי מפורט בכרטיסים")
        else:
            st.info("אין התראות בבחירה. קטגוריות שלא נבדקו מפורטות בכרטיסים")
    else:
        table(
            f"התראות ({len(shown)})",
            "עדיפות|קטגוריה|קרן|נושא|ערך בפועל|גבול|חריגה (נק׳ אחוז)|פירוט|מקור",
            [
                [
                    e(PRIORITY[x["priority"]]),
                    e(CATEGORIES[x["category"]]),
                    e(fund_label(x["fund"], ctx["names"])),
                    e(x["subject"]),
                    percent(x["actual"], " pp" if x["category"] == "holding" else "%")
                    if x["category"] in ("holding", "boundary", "breach")
                    else ltr(
                        plain(x["actual"]) + (" ₪" if x["actual"] is not None else "")
                    ),
                    percent(x["limit"]) if x["limit"] is not None else "—",
                    percent(x["magnitude"]) if x["magnitude"] is not None else "—",
                    e(x["text"]),
                    e(x["source"]),
                ]
                for x in shown
            ],
        )
    st.markdown("### שינויים היסטוריים · " + sh.PERIODS[ctx["period"]])
    st.caption("לפי הקרן בסרגל העליון · מידע תיאורי בלבד, מחוץ למניין ההתראות היומיות")
    if ctx["mixed"]:
        reason_box("מועדי שיערוך שונים · יש לבחור קרן")
    else:
        holdings_changes(ctx)
    with st.expander("יומן אירועי מנוע ההתראות"):
        events(ctx["a"], ctx["names"])
    if ctx["market"]["state"] == "ok":
        with st.expander("פירוט שוק היסטורי"):
            detail(ctx)
    with st.expander("ערכים מדויקים, חישוב ומקור"):
        st.json([{k: str(v) for k, v in x.items()} for x in shown])
        st.caption(
            "חריגה = ערך מעל המקסימום, או מתחת למינימום, בנקודות אחוז. הסף מוחל לפני עיגול תצוגה."
        )


# ------------------------------------------------------------------ portfolio


def holdings_tab(ctx, f):
    c = ctx["cmp"]
    basis_line(ctx)
    if not c.get("base"):
        reason_box(
            "מידע חסר · אין תמונה בתאריך היעד או בסיס מתאים · מוצגות אחזקות נוכחיות בלבד"
        )
    rows = [r for r in c["rows"] if r["fund"] == f]
    kinds = sorted({r["code"] for r in rows if r["code"]})
    c1, c2, c3, c4 = st.columns([2, 1.5, 1.5, 1.5])
    text = c1.text_input("חיפוש נייר או שם", key="hold_search")
    kind = c2.selectbox(
        "סוג נכס",
        ["all", *kinds],
        key="hold_kind",
        format_func=lambda x: "כל הסוגים" if x == "all" else LABELS.get(x, x),
    )
    status = c3.selectbox(
        "סטטוס",
        ["all", *sorted({r["status"] for r in rows})],
        key="hold_status",
        format_func=lambda x: "הכול" if x == "all" else x,
    )
    sort = c4.selectbox(
        "מיון",
        ["value", "dvalue", "dweight", "id"],
        key="hold_sort",
        format_func={
            "value": "שווי נוכחי",
            "dvalue": "שינוי שווי",
            "dweight": "שינוי משקל",
            "id": "מזהה",
        }.get,
    )
    shown = [
        r
        for r in rows
        if (kind == "all" or r["code"] == kind)
        and (status == "all" or r["status"] == status)
        and text.strip().lower() in f"{r['id']} {r['name'] or ''}".lower()
    ]
    shown.sort(
        key=lambda r: (
            r[sort] is None,
            -abs(r[sort]) if sort != "id" and r[sort] is not None else 0,
            r["id"],
        )
    )
    st.caption(
        f"{len(shown)}/{len(rows)} · חדשות {sum(r['status'] == 'חדשה' for r in shown)} · "
        f"שנגרעו {sum(r['status'] == 'נגרעה' for r in shown)} · ללא שינוי בכמות "
        f"{sum(r['status'] == 'ללא שינוי בכמות' for r in shown)} · שינוי אחזקה אינו עסקה"
    )
    table(
        "אחזקות ושינויים",
        "נייר|סוג|סטטוס|כמות בבסיס|כמות|Δ כמות|שווי בבסיס ₪|שווי ₪|Δ שווי|משקל בבסיס|משקל %|Δ משקל",
        [
            [
                e(f"{r['name'] or ''} {r['id']}"),
                e(LABELS.get(r["code"], r["code"])),
                e(r["status"]),
                ltr(plain(r["qty0"])),
                ltr(plain(r["qty"])),
                signed(r["dqty"]),
                ltr(money(r["value0"])),
                ltr(money(r["value"])),
                signed(r["dvalue"]),
                percent(r["weight0"]),
                percent(r["weight"]),
                percent(r["dweight"], change=True),
            ]
            for r in shown
        ],
        empty="אין אחזקות בסינון",
    )


def composition_tab(ctx, f):
    s = ctx["s"]
    c = s["reconciliation"][f]
    names = ctx["names"]
    nav = c.get("nav")
    cards(
        [
            (
                "שווי נכסים נקי",
                ltr(money(nav)) + " ₪",
                f"{fund_label(f, names)}",
                "NEUTRAL",
            ),
            (
                "ניירות ערך",
                unit_count(s, f),
                f"התאמת NAV · {NAV_TEXT[nav_state(c)]}",
                NAV_COLOR[nav_state(c)],
            ),
        ]
    )
    pol = ctx["policy"]
    if pol["status"] == "ok":
        table(
            "חשיפה מול מדיניות",
            "חשיפה|ערך|מינימום|מקסימום|חריגה (נק׳ אחוז)|מצב",
            [
                [
                    e(r["title"]),
                    percent(r["value"], "%"),
                    percent(r["minimum"]),
                    percent(r["maximum"]),
                    percent(r["gap"]),
                    chip(r["level"]),
                ]
                for r in bv.policy_rows({f: pol["funds"][f]})
            ],
        )
    else:
        reason_box(pol["reason"])
    if s.get("dictionary"):
        html(bank_chart(s, f))
    alloc = c.get("allocation", {})
    scale = max((abs(D(v["control"])) for v in alloc.values()), default=D(1)) or D(1)
    table(
        "הרכב הנכסים (משקל נכס, לא חשיפה כלכלית)",
        "סוג|משקל % מה־NAV|שווי ₪|ניירות|",
        [
            [
                e(LABELS.get(k, k)),
                signed(v["control"], "%"),
                ltr(money(v["amount"])),
                ltr(str(v["count"])),
                (
                    f'<span class="bar" style="width:{min(abs(D(v["control"])) * 100 / scale, D(100))}%;'
                    f'background:{"var(--neg)" if D(v["control"]) < 0 else "var(--accent)"}"></span>'
                ),
            ]
            for k, v in sorted(alloc.items(), key=lambda kv: -abs(D(kv[1]["control"])))
            # Only the types that are shown; the rest still counts in the NAV.
            if k in SHOWN_ASSETS
        ],
    )
    st.caption(
        "רכיבים חשבונאיים שליליים נשמרים. חשיפה כלכלית (K319/K320/K326) מוצגת בנפרד ממשקל נכס, וקרנות סל או חו״ל עשויות להיכלל בה."
    )


def equity_tab(ctx, f):
    s = ctx["s"]
    rows = [
        h
        for h in s["holdings"].values()
        if h["Fund ID"] == f
        and h.get("asset_code") == EQUITY_CODE
        and D(h["Quantity"]) > 0
    ]
    nav = s["reconciliation"][f].get("nav")
    top5, top10 = bv.concentration(
        [h for h in s["holdings"].values() if h["Fund ID"] == f], nav or 0
    )
    value = sum((D(h["Market Value in ILS"]) for h in rows), D(0))
    weight = sum((D(h["Weight in Total Fund"]) for h in rows), D(0))
    cards(
        [
            (
                "משקל מניות ישירות",
                percent(weight, "%"),
                f"{len(rows)} אחזקות · לא כולל קרנות סל",
                "NEUTRAL",
            ),
            ("שווי מניות ישירות", ltr(money(value)) + " ₪", "ש״ח", "NEUTRAL"),
            (
                "ריכוז Top 5",
                percent(top5, "%") if top5 is not None else "חסר",
                "מה־NAV, מניות ישירות בלבד",
                "NEUTRAL",
            ),
            (
                "ריכוז Top 10",
                percent(top10, "%") if top10 is not None else "חסר",
                "מה־NAV, מניות ישירות בלבד",
                "NEUTRAL",
            ),
        ]
    )
    table(
        "אחזקות מניות",
        "נייר|כמות|שווי ₪|משקל %|מחיר (אגורות)",
        [
            [
                e(f"{h.get('Security Name') or ''} {h['Security ID']}"),
                ltr(money(h["Quantity"])),
                ltr(money(h["Market Value in ILS"])),
                percent(h["Weight in Total Fund"]),
                ltr(plain(h.get("Price"))),
            ]
            for h in sorted(rows, key=lambda h: -D(h["Market Value in ILS"]))
        ],
        empty="אין אחזקות מניות",
    )
    mk = ctx["market"]
    if mk["state"] == "ok":
        market_movements(ctx, "equity", "תנועות מחיר מאומתות")
    else:
        reason_box("שינויי מחיר ומחזור מאומתים · לא זמינים · " + mk.get("reason", ""))
    reason_box(
        "מכפילי רווח והון (P/E, P/B), פילוח ענפי וגיאוגרפי: לא מוצגים. אין נתונים מאומתים ומתודולוגיה מאושרת, ולא מחושבים מכפילים מצטברים."
    )


def bond_tab(ctx, f):
    s = ctx["s"]
    bonds = [
        h
        for h in s["holdings"].values()
        if h["Fund ID"] == f
        and h.get("asset_code") in BOND_CODES
        and D(h["Quantity"]) != 0
    ]
    nav = s["reconciliation"][f].get("nav")
    for code, title in (
        ("012", "אג״ח ממשלתיות"),
        ("010", "אג״ח קונצרניות"),
        ("009", "אג״ח · תת סוג פתוח"),
        ("013", "מק״מ"),
    ):
        part = [h for h in bonds if h["asset_code"] == code]
        if not part and code in ("009", "013"):
            continue
        w = sum((D(h["Weight in Total Fund"]) for h in part), D(0))
        v = sum((D(h["Market Value in ILS"]) for h in part), D(0))
        if rounded(w) != plain(w):
            with st.expander(f"{title} · משקל מדויק"):
                st.text(plain(w) + "%")
        table(
            f"{title} · משקל {rounded(w)}% · שווי {money(v)} ₪",
            "נייר|כמות|שווי ₪|משקל %",
            [
                [
                    e(f"{h.get('Security Name') or ''} {h['Security ID']}"),
                    ltr(money(h["Quantity"])),
                    ltr(money(h["Market Value in ILS"])),
                    percent(h["Weight in Total Fund"]),
                ]
                for h in sorted(part, key=lambda h: -D(h["Market Value in ILS"]))
            ],
            empty="אין אחזקות",
        )
    analytics = ctx["r"]["analytics"].get(f, {}).get("LONG", {}).get("bonds", {})
    allb = analytics.get("all") if isinstance(analytics, dict) else None
    if allb:
        with st.expander("נתוני חישוב אג״ח"):
            st.json(allb)
    else:
        reason_box(
            "מח״מ משוקלל, תשואה לפדיון, מרווחים, דירוג, הצמדה ומדדי ריכוז מנפיק · לא מחושבים: אין תצפיות שוק מאומתות לניירות הקרן (ללא ממוצע תשואות לא תואמות, וללא ערך חסר כאפס)."
        )
    market_movements(ctx, "bond", "שינויי מחיר, תשואה ומרווח מאומתים")
    weight = sum((D(h["Weight in Total Fund"]) for h in bonds), D(0))
    html(f"אחוז מה־NAV של הקרן {percent(weight, '%')} · NAV {money(nav)}")


def controls_tab(ctx, f):
    s = ctx["s"]
    cov = ctx["r"]["coverage"][f]
    st.caption(f"כיסוי שוק {cov[0]}/{cov[1]}")
    with st.expander("גרסאות ואבחון טכני"):
        st.json(
            {
                "calendar": ctx["r"].get("valuation_warning") or "verified",
                "mapping": ctx["market"].get("reason") or ctx["market"]["state"],
                "policy": (ctx["policy"]["cfg"] or {}).get("version")
                or ctx["policy"]["reason"],
                "versions": {
                    k: v
                    for k, v in ctx["m"].items()
                    if k in ("rules", "parser", "config_hash", "mapping_hash")
                },
                "rules_version": ctx["a"].get("rules_version"),
            }
        )
    if s.get("dictionary"):
        with st.expander("התאמות ובקרות חשבונאיות לקרן"):
            dictionary_control(s, {f: s["reconciliation"][f]})
    st.subheader("נתוני מקור מהבנק")
    with st.expander("שדות מקור מדויקים"):
        st.caption("D · קוד נכס | H · שווי | K · משקל")
    table(
        "קודי דיווח בנקאיים",
        "קוד|שם|H|K",
        [
            [
                ltr(k),
                e(LABELS.get(k, k)),
                ltr(plain(v.get("H")) if v.get("H") is not None else "—"),
                ltr(plain(v.get("K")) if v.get("K") is not None else "—"),
            ]
            for k, v in sorted(s.get("reported", {}).get(f, {}).items())
        ],
    )


def portfolio(ctx):
    f = ctx["fund"]
    if f == "all":
        st.info("חקר קרנות פועל על קרן אחת. יש לבחור קרן בסרגל העליון.")
        for col, x in zip(st.columns(len(ctx["all_funds"])), ctx["all_funds"]):
            col.button(
                fund_label(x, ctx["names"]),
                key=f"pick_{x}",
                on_click=lambda x=x: S.update(file_fund=x),
                width="stretch",
            )
        return
    nav = {"ok": "תקין", "blocked": "חסום", "warning": "אזהרה"}[
        nav_state(ctx["s"]["reconciliation"][f])
    ]
    pol = ctx["policy"]
    status = "לא נבדקה"
    if pol["status"] == "ok":
        rows = bv.policy_rows({f: pol["funds"][f]})
        if rows:
            status = {
                "GREEN": "תקינה",
                "RED": "חריגה",
                "AMBER": "קרבה לגבול",
                "NEUTRAL": "חסר מידע",
            }[policy_level([row["level"] for row in rows])]
    covered, total = ctx["r"]["coverage"][f]
    st.caption(
        f"התאמת NAV · {nav} | מדיניות · {status} | כיסוי שוק · {covered}/{total}"
    )
    tabs = st.tabs(["הרכב הקרן", "בקרות", "אחזקות ושינויים", "מניות", "אג״ח"])
    for tab, fn in zip(
        tabs, (composition_tab, controls_tab, holdings_tab, equity_tab, bond_tab)
    ):
        with tab:
            fn(ctx, f)


# ---------------------------------------------------------------- data center


@st.cache_data(show_spinner=False)
def archive_row(path, i, stamp):
    r, _a, data, m = imports.replay(Path(path), i)
    s = data[r["day"]]
    return {
        "dates": s.get("fund_dates", {}),
        "nav": {
            f: (c.get("nav"), c.get("nav_status"))
            for f, c in s["reconciliation"].items()
        },
        "version": r.get("version"),
        "imported": m.get("imported_at"),
    }


def restore_buttons(records):
    with st.expander("ארכיון יבוא · שחזור דוחות"):
        for i, d, t in records:
            st.button(
                f"שחזור #{i} · {d} · {'מועד שוק לא ידוע' if t.startswith('unknown-') else t}",
                key=f"restore{i}",
                on_click=open_report,
                args=(i,),
            )


def archive_tab(path, records):
    if not records:
        st.info("אין דוחות בארכיון")
        return
    stamp = path.stat().st_mtime_ns
    rows = []
    for i, d, _ in records:
        info = archive_row(str(path), i, stamp)
        rows.append(
            [
                ltr(f"#{i}"),
                ltr(d),
                ltr(str(info["version"])),
                " · ".join(
                    f"{f}: {n[0]} ({n[1]})" for f, n in sorted(info["nav"].items())
                ),
                ltr(str(info["imported"] or "לא תועד")),
            ]
        )
    table(
        "ארכיון דוחות · מקור שמור ללא שינוי", "דוח|שיערוך|גרסה|NAV לפי קרן|יבוא", rows
    )
    restore_buttons(records)
    pick = st.selectbox(
        "פתיחת דוח היסטורי",
        [r[0] for r in records],
        key="archive_pick",
        format_func=lambda i: f"#{i} · {next(d for j, d, _ in records if j == i)}",
    )
    st.button(
        "פתיחה בסקירת בוקר", key="archive_open", on_click=open_report, args=(pick,)
    )
    st.caption(
        "דוחות מקור אינם נערכים. כפילויות נחסמות, שחזור מתבצע מהמקור השמור. גיבוי ושחזור: desk_storage.backup / restore."
    )


def policy_tab(path, records, i, view=None):
    if view:
        morning_ui.policy(path, i, view["s"], view["r"], view["a"])
    pol = policy_state(path, i)
    cfg = pol["cfg"]
    if not cfg:
        reason_box(pol["reason"])
        return
    names = {}
    try:
        names = fund_names(
            imports.replay(path, i)[2][next(d for j, d, _ in records if j == i)]
        )
    except EXPECTED:
        pass
    env = cfg.get("environment", "UAT")
    if env == "UAT":
        st.info("מדיניות סינתטית לבדיקות בלבד · אינה מדיניות קרן אמיתית")
    st.caption(
        f"גרסה {cfg['version']} · סביבה {env}{' · UAT-ONLY, אינה מדיניות אמיתית' if env == 'UAT' else ''} · "
        f"משויכת לדוח #{i} · זמינות בדיקת המגבלות: {'זמינה' if pol['status'] == 'ok' else 'חסומה · ' + str(pol['reason'])}"
    )
    rows = []
    for p in cfg["policies"]:
        for k, (lo, hi) in p["limits"].items():
            rows.append(
                [
                    e(fund_label(p["fund"], names)),
                    e(bv.TITLES[k]),
                    percent(lo),
                    percent(hi),
                    ltr(f"{p['from']} … {p['until']}"),
                ]
            )
    table("מגבלות מדיניות", "קרן|חשיפה|מינימום %|מקסימום %|תקף", rows)
    with st.expander("עקיבות מדיניות"):
        st.code(mo.digest(cfg))


def quality_tab(path, i, view, pol):
    s, m = view["s"], view["m"]
    summary(s, has_policy=pol["status"] == "ok")
    st.subheader("מצב לוח שיערוך ומיפוי")
    if (
        "fund_pairs" in m
        and m.get("environment") != "development"
        and S.get("business_entry")
        and morning_ui.local_access()
    ):
        derived.offer(st, path, i, m)
    if "fund_pairs" in m and S.get("business_entry"):
        st.subheader("זרימה מורשית · שיוך ונעילת מדיניות")
        morning_ui.policy_binding(path, i)
    st.caption(
        "לוח שיערוך: "
        + REASONS.get(view["r"].get("valuation_warning"), "מאומת")
        + " · מיפוי Terminal: "
        + (market_state(path, i).get("reason") or "נעול ומאומת")
    )
    with st.expander("גרסאות, תצורה וכללי חישוב"):
        st.json({k: v for k, v in m.items() if k != "item_types"})


def data_center(path, records):
    ctx = None
    if records:
        try:
            ctx = context(path, records)
        except EXPECTED:
            st.error("לא ניתן לאמת את הדוח הנבחר")
        if ctx:
            basis_line(ctx)
            st.caption("סל Terminal, שיוך מדיניות ובקרות מקור חלים על הדוח המלא.")
    tabs = st.tabs(
        ["תקינות המערכת", "מדיניות השקעה", "היסטוריית דוחות", "מקורות מידע וחיבורים"]
    )
    with tabs[2]:
        archive_tab(path, records)
    if ctx:
        i = ctx["i"]
        view = ctx
        if ctx["fund"] != "all":
            r, a, data, m = derived.view(path, i)
            view = {"r": r, "a": a, "m": m, "s": data[r["day"]]}
        if "capture" in view["m"]:
            capture_status(view["m"]["confirmed"], view["m"]["capture"])
        with tabs[3]:
            sel = i
            ms = market_state(path, sel)
            state = {"ok": "מאומת", "none": "חסר מידע", "blocked": "חסום"}[ms["state"]]
            st.caption(
                f"דוח בנק זמין · שיערוך {view['r']['day']} | Terminal · {state} | יום תצפית מאומת אחרון · {ms.get('day', 'חסר')} | חיבור חי לא נבדק"
            )
            st.caption(
                f"סל קבוע מדוח #{sel} · {ms.get('ids', 0)} מתוך {ms.get('universe', 0)} ניירות עם זהות ציבורית מאומתת"
            )
            if ms["state"] != "ok":
                reason_box(ms.get("reason", ""))
            morning_ui.panel(path, sel)
            with st.expander("לכידה חיה · Live Capture"):
                if i == records[0][0]:
                    market_panel(path, records[0])
                else:
                    st.info("לכידה חיה זמינה לדוח האחרון בלבד.")
        with tabs[1]:
            policy_tab(path, records, i, view)
        with tabs[0]:
            quality_tab(path, i, view, ctx["policy"])
    else:
        for t in (tabs[0], tabs[1], tabs[3]):
            with t:
                st.info("יש לבחור דוח תקין" if records else "יש לייבא דוח בנק תחילה")


def load_folder(path, files, first_only):
    last, failed = folder_import.load(path, files, first_only=first_only)
    if last is not None:
        # Older files fill in the history; the screen stays on the newest day.
        S.file_id = default_report(imports.catalog(path))
    S.folder_failed = failed
    S.page = "findings"


def save_folder(path):
    try:
        folder_import.choose(path, S.folder_text)
        S.pop("folder_error", None)
    except (ValueError, OSError) as exc:
        S.folder_error = folder_import.code(exc)


FOLDER_ERRORS = {
    "relative": "יש להזין נתיב מלא",
    "missing": "התיקייה לא נמצאה",
    "cloud": "תיקייה מסונכרנת לענן (כמו OneDrive) אינה מותרת",
    "network": "תיקיית רשת אינה מותרת",
    "drive": "רק כונן מקומי",
    "repo": "לא בתוך תיקיית הפרויקט",
    "git": "לא בתוך תיקיית Git",
}


def folder_loader(path):
    """New files in the chosen folder, one click."""
    folder = folder_import.chosen(path)
    if folder is None:
        return
    files = folder_import.new_files(path, folder)
    for name, why in S.get("folder_failed", []):
        st.error(f"הקובץ {name} לא נטען ({why})")
    if not files:
        return
    st.caption(f"בתיקיית הקבצים: {len(files)} קבצים חדשים · הטעינה נשמרת בלי מסך אישור")
    one, rest = st.columns(2)
    one.button(
        "טעינת הקובץ הבא",
        key="folder_next",
        on_click=load_folder,
        args=(path, files, True),
    )
    rest.button(
        f"טעינת כל החדשים ({len(files)})",
        key="folder_all",
        type="primary",
        on_click=load_folder,
        args=(path, files, False),
    )


def folder_setting(path):
    current = folder_import.chosen(path)
    with st.expander("תיקיית הקבצים היומיים", expanded=current is None):
        if current is not None:
            st.code(str(current), language=None)
        st.text_input("נתיב מלא לתיקייה", key="folder_text")
        st.button(
            "שמירת התיקייה", key="folder_save", on_click=save_folder, args=(path,)
        )
        if "folder_error" in S:
            st.error(FOLDER_ERRORS.get(S.folder_error, S.folder_error))


@bv.financial_context
def business(path, records):
    """Entry point from import_ui.render. One page per dashboard navigation key."""
    # Imported here: the findings page reads the verified context built in this module.
    import findings_ui
    import fund_sheet
    import fund_view

    page = S.get("page", "findings")
    if "notice" in S:
        st.success(S.pop("notice"))
    if page in ("findings", "overview") or not records:
        if st.button("עדכון נתוני הבוקר", key="morning_update", type="primary"):
            S.show_import = not S.get("show_import", False)
        folder_loader(path)
        if S.get("show_import") or not records:
            folder_setting(path)
            upload(path)
    else:
        S.show_import = False
    if page == "data":
        data_center(path, records)
        return
    if not records:
        st.info("אין דוחות. יש לבחור חוברת בעדכון נתוני הבוקר.")
        return
    if page == "findings":
        findings_ui.render(path, records)
        return
    if page == "fund":
        fund_view.render(path, records)
        return
    if page == "sheet":
        fund_sheet.render(path, records)
        return
    ctx = context(path, records)
    notices(ctx)
    {"overview": morning_page, "alerts": alerts, "portfolio": portfolio}.get(
        page, morning_page
    )(ctx)
    restore_buttons(records)
