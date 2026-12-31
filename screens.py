"""The business screens over the verified bank archive.

Hebrew RTL, Decimal only. Every figure comes from an existing verified source. A
missing value is shown as missing and never as zero. Tables are HTML so that the dark
theme stays dark, with sorting, filtering and search done here on exact values.
"""

import sqlite3

import streamlit as st

import bank_policy as bp
import business_view as bv
import folder_import
import imports
import morning as mo
import morning_ui
from import_ui import (
    upload,
)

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


def fund_names(s):
    return {
        h["Fund ID"]: h.get("Fund Name")
        for h in s["holdings"].values()
        if h.get("Fund Name")
    }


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


# ------------------------------------------------------------------- overview


# --------------------------------------------------------------------- alerts


# ------------------------------------------------------------------ portfolio


# ---------------------------------------------------------------- data center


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
    if page == "findings" or not records:
        if st.button("עדכון נתוני הבוקר", key="morning_update", type="primary"):
            S.show_import = not S.get("show_import", False)
        folder_loader(path)
        if S.get("show_import") or not records:
            folder_setting(path)
            upload(path)
    else:
        S.show_import = False
    if not records:
        st.info("אין דוחות. יש לבחור חוברת בעדכון נתוני הבוקר.")
        return
    if page == "fund":
        fund_view.render(path, records)
    elif page == "sheet":
        fund_sheet.render(path, records)
    else:
        findings_ui.render(path, records)
