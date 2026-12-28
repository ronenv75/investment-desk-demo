"""Local file workspace. Shares the desk navigation, theme, tables and analytics."""

import os
import sqlite3
import subprocess
from datetime import UTC, date, datetime
from decimal import ConversionSyntax, Decimal, InvalidOperation, localcontext
from hashlib import sha256

import streamlit as st

import desk_errors
import market_snapshot
import morning_ui
import rights
import valuation as derived
from desk import (
    bar,
    business,
    coverage,
    e,
    events,
    exposure_table,
    html,
    ltr,
    number,
    overview,
    portfolio,
    security,
    table,
)
from diagnose_workbook import structural_report
from financial.engine import calculate
from financial.history_view import bond_scope, comparison_issue, relative_coverage
from financial.issuers import aggregate
from financial.metrics import context, display
from financial.metrics import number as metric_number
from imports import (
    DEV_DB,
    approved_bank_profile,
    catalog,
    commit,
    create_development_map,
    decode_profile,
    local_funds,
    preview,
    profile_bytes,
    reconciliation_blocked,
    replay,
    reviewed_profile,
    saved_types,
)
from ingestion import dictionary as dd
from ingestion.reader import BlockedXML
from ingestion.workbook import (
    ACCOUNTING,
    BANK_CODES,
    CONTROL,
    INFO,
    dictionary_blocker,
    dictionary_role,
    parse,
    type_map,
)

S = st.session_state


def switch(business_entry=False, development=False):
    change_profile()
    S.development = development
    S.business_entry = business_entry
    S.files = business_entry or not S.files
    S.page = "data" if S.files else "overview"


def open_report(i):
    S.show_import = False
    S.file_id = i
    S.page = "overview"
    S.file_fund = "all"
    S.file_period = "daily"
    S.pop("file_date", None)


def choose(f):
    S.file_fund = f
    S.page = "portfolio"


def source_warnings(s, has_policy=False):
    names = {
        "Equities": "מניות",
        "rated": "אג״ח מדורגות",
        "Government": "אג״ח ממשלתיות",
        "unrated": "אג״ח לא מדורגות",
    }
    missing = [
        name for slot, name in names.items() if slot + " missing_sheet" in s["issues"]
    ]
    absent = [
        issue.split()[0] for issue in s["issues"] if issue.endswith(" missing_rating")
    ]
    if absent:
        missing.append("דירוגי אג״ח " + ", ".join(absent))
    if missing:
        st.warning(
            "כיסוי שוק חלקי · גיליונות חסרים — "
            + " · ".join(missing)
            + ". חישובי שוק חסומים לניירות ללא נתונים."
        )
    if not has_policy and "bank missing_policy" in s["issues"]:
        st.warning(
            "אין מגבלות מאושרות לקרנות במסלול הבנק. בדיקות חריגה ממגבלות אינן זמינות."
        )


def sign_errors(snapshot, control):
    """Only strict sign reversals among already identified K discrepancies."""
    nav = Decimal(control["nav"]) if control.get("nav") else None
    if not nav:
        return None
    count = 0
    for group, key in control.get("discrepancies", ()):
        if group not in ("holdings", "accounting"):
            continue
        row = snapshot[group][key]
        amount = Decimal(row["Market Value in ILS"])
        weight = Decimal(row["Weight in Total Fund"])
        if amount and weight and ((amount < 0) ^ (nav < 0) ^ (weight < 0)):
            count += 1
    return count


def bank_chart(snapshot, fund):
    """Present archived D/K buckets, without deriving weights from positions."""
    allocation = snapshot["reconciliation"][fund]["allocation"]
    accounting = {
        row["asset_code"]
        for row in snapshot.get("accounting", {}).values()
        if row["Fund ID"] == fund and row["asset_code"] != "100"
    }
    with localcontext(context()):
        entries = []
        items = []
        for code, bucket in sorted(allocation.items()):
            weight = bucket["weight"]
            value = Decimal(weight) if weight is not None else None
            if code in accounting:
                items.append((value, bucket["covered"], bucket["count"]))
            else:
                label = dd.LABELS.get(code, f"סיווג מקומי {code}")
                entries.append((label, value, bucket["covered"], bucket["count"]))
        if items:
            covered = sum(n for _, n, _ in items)
            subtotal = sum(v for v, _, _ in items if v is not None) if covered else None
            entries.append(
                ("סעיפים חשבונאיים", subtotal, covered, sum(n for _, _, n in items))
            )
        values = [v for _, v, _, _ in entries if v is not None]
        scale = max(map(abs, values), default=Decimal(0))
        lines = []
        for label, value, covered, count in entries:
            if covered != count:
                label += f" · כיסוי {covered}/{count}"
            axis = bar(value, scale) if value is not None else "<span></span>"
            lines.append(
                f'<div class="segment"><span>{e(label)}</span>{axis}{number(value, "%")}</div>'
            )
        total = sum(values) if values else None
        if total is None or any(n != count for _, _, n, count in entries):
            footer = f"כיסוי חלקי · סכום משקלים זמינים {number(total, '%')}"
        else:
            footer = f"סך הכול {number(total, '%')} · יתרה מול 100% {number(Decimal(100) - total, '%')}"
        return (
            '<section class="panel"><h4>התפלגות נכסי הקרן · ציר אפס במרכז</h4>'
            + "".join(lines)
            + f'<div class="foot">{footer}</div></section>'
        )


BLOCKERS = {
    "unknown_code": (
        "קוד לא מוכר",
        "לסווג באבחון העסקי המקומי (סעיף 2) לאחר אימות מול מקור מוסמך. הסיווג יישמר ויחול ביבוא הבא על אותו צמד קוד ותיאור.",
    ),
    "conflict": (
        "תיאור סותר",
        "קוד מוכר בתיאור שונה מהמילון. אין אפשרות לסווג. יש לאמת מול מקור מוסמך, לתקן את החוברת ולייבא מחדש.",
    ),
    "missing_code": (
        "קוד חסר",
        "אין אפשרות לסווג. יש להשלים את הקוד בעמודה D במקור המוסמך ולייבא מחדש.",
    ),
    "missing_description": (
        "תיאור חסר",
        "אין אפשרות לסווג. יש להשלים את התיאור בעמודה C במקור המוסמך ולייבא מחדש.",
    ),
    "invalid_cell": (
        "תא לא תקין",
        "תא C או D מכיל שגיאה. יש לתקן את הערך במקור ולייבא מחדש.",
    ),
}


def blocker_row(n, code, description, errors, **extra):
    kind = dictionary_blocker(code, description, errors) or "conflict"
    reason, fix = BLOCKERS[kind]
    return {
        "שורה": n,
        **extra,
        "קוד": code,
        "תיאור": description,
        "סיבה": reason,
        "נדרש": fix,
    }


def dictionary_control(s, controls, notices=st):
    st.markdown("#### בקרת NAV · מילון 0.2")
    if s.get("pending"):
        notices.error(
            "יש שורות ללא סיווג. השווי המוצג חלקי והשמירה חסומה. הטבלה מפרטת לכל שורה את הסיבה והפעולה הנדרשת. קוד לא מוכר מסווגים באבחון העסקי המקומי. סתירה, קוד חסר, תיאור חסר ותא לא תקין מתוקנים במקור."
        )
        st.dataframe(
            [
                blocker_row(
                    v["source_row"],
                    v["asset_code"],
                    v["raw"].get("C"),
                    v["errors"],
                    קרן=v["Fund ID"],
                )
                for v in s["pending"].values()
                if v["Fund ID"] in controls
            ],
            hide_index=True,
        )
    if s["provisional"]:
        notices.warning(
            "הנחה זמנית · 335–337 ו־402–403 מוצגים כמידע בלבד. יש לוודא מול המקור שאין השמטת דמי הצלחה."
        )
    if any(c["nav_status"] == "warning" for c in controls.values()):
        notices.warning(
            "פער NAV מעל 0.001% ועד 0.01% כולל. נדרשת בדיקת הפער לפני אישור."
        )
    if any(c["weight_errors"] for c in controls.values()):
        notices.warning(
            "פערי משקל K מול H/NAV הם אזהרה בלבד. ערכי המקור נשמרים. לא נקבע סף חומרה."
        )
    if reconciliation_blocked(s):
        notices.error(
            "אישור חסום · יש לבדוק סיווגים, NAV חסר או אפס ופער העולה על 0.01%."
        )
    status = {"ok": "תקין", "warning": "אזהרה", "blocked": "חסום"}
    st.dataframe(
        [
            {
                "קרן": f,
                "סטטוס": "סיווג חסר" if c.get("pending") else status[c["nav_status"]],
                "פער מוחלט באחוזים": None
                if c["gap_percent"] is None
                else format(Decimal(c["gap_percent"]), ".8g"),
                "משקלים לבדיקה": c["weight_errors"],
                "מתוכם סימנים הפוכים": sign_errors(s, c),
            }
            for f, c in controls.items()
        ],
        hide_index=True,
    )
    st.markdown("#### התפלגות נכסים · משקלי K מול שווי H חלקי שווי הקרן המדווח")
    st.dataframe(
        [
            {
                "קרן": f,
                "D": code,
                "סוג": "מזומן ופיקדונות"
                if code == "100"
                else dd.LABELS.get(code, "סיווג מקומי"),
                "שווי ₪": b["amount"],
                "משקל K מכוסה %": b["weight"],
                "כיסוי K": f"{b['covered']}/{b['count']}",
                "בקרה %": None
                if b["control"] is None
                else format(Decimal(b["control"]), ".8g"),
            }
            for f, c in controls.items()
            for code, b in sorted(c.get("allocation", {}).items())
        ],
        hide_index=True,
    )
    deposits = [
        {
            "קרן": x["Fund ID"],
            "בנק X": x["credit_bank"],
            "פיקדון ₪": x["Market Value in ILS"],
        }
        for x in s.get("accounting", {}).values()
        if x["asset_code"] == "100" and x["Fund ID"] in controls
    ]
    if deposits:
        with st.expander("פיקדונות · חשיפת אשראי לבנק"):
            st.dataframe(deposits, hide_index=True)
    st.markdown("#### דיווחי בנק · ערכי מקור לבקרה בלבד")
    st.caption(
        "הנתונים כאן הם דיווחי המקור. לבדיקת מגבלות נדרשת מדיניות עם יחידות מאומתות בסקירת הבוקר."
    )
    reports = [
        {"קרן": f, "קוד": code, "דיווח": dd.LABELS[code], **v}
        for f, items in s["reported"].items()
        if f in controls
        for code, v in sorted(items.items())
    ]
    if reports:
        st.dataframe(reports, hide_index=True)
    if "coverage" in s:
        st.caption("כיסוי שוק לפי מספר נייר בלבד · התאמות מתוך ניירות")
        st.dataframe(
            [
                {"קרן": f, "התאמות": v[0], "ניירות": v[1], "ללא נתוני שוק": v[1] - v[0]}
                for f, v in s["coverage"].items()
                if f in controls
            ],
            hide_index=True,
        )


def fund_control(s, notices=st):
    controls = s.get("reconciliation", {})
    if not controls:
        return
    table(
        "בקרת שיוך והתאמת סכומים",
        "קרן|תאריך שיערוך|ניירות|סיכומים|מידע ובקרה|לפי שם|שווי ניירות ₪|סעיפים חשבונאיים|סכום חשבונאי ₪|שווי מחושב ₪|שווי רשמי ₪|פער ₪|פערי משקל|פערי חשיפה",
        [
            [
                ltr(f),
                ltr(s.get("fund_dates", {}).get(f, s["day"])),
                ltr(c["holdings"]),
                ltr(c["summaries"]),
                ltr(c.get("information", 0)),
                ltr(c["by_name"]),
                number(c["total"]),
                ltr(c.get("accounting", 0)),
                number(c.get("accounting_total")),
                number(c.get("calculated_nav", c["total"])),
                number(c["nav"], exact=True),
                number(c["difference"], exact=True),
                ltr(c.get("weight_errors", "—")),
                ltr(c.get("exposure_errors", "—")),
            ]
            for f, c in sorted(controls.items())
        ],
    )
    if s.get("information"):
        with st.expander("נתוני מידע ובקרה · אינם נכללים בשווי ובחשיפות"):
            st.dataframe(
                [
                    {
                        "קרן": v["Fund ID"],
                        "שורה": k.split("/")[-1],
                        **{c: v["raw"][c] for c in "DCHK"},
                    }
                    for k, v in s["information"].items()
                ],
                hide_index=True,
            )
    if s.get("accounting"):
        with st.expander("פירוט סעיפים חשבונאיים · ללא שיוך לחשיפות"):
            st.dataframe(
                [
                    {
                        "קרן": x["Fund ID"],
                        "שורה": k.split("/")[-1],
                        "תיאור": x["raw"]["C"],
                        "מטבע מקור": x["raw"]["P"],
                        "מטבע": x["Currency"],
                        "שווי חתום בש״ח": x["Market Value in ILS"],
                    }
                    for k, x in s["accounting"].items()
                ],
                hide_index=True,
            )
    if s.get("dictionary"):
        dictionary_control(s, controls, notices)
        return
    if reconciliation_blocked(s):
        notices.error("השמירה חסומה. יש לבדוק שווי נקי, משקלים וסכומי חשיפה בכל קרן.")
        return
    if any(c["difference"] is None for c in controls.values()):
        notices.warning("חסר שווי נקי רשמי בחלק מהקרנות. לא ניתן לחשב פער עבורן.")
    if any(
        c["difference"] is not None and Decimal(c["difference"]) != 0
        for c in controls.values()
    ):
        notices.warning(
            "נמצא פער בין סך האחזקות לשווי הנקי הרשמי. שורות סיכום אינן נכללות בסך האחזקות. יש לבדוק את הפער מול המקור."
        )


def summary(s, notices=None, has_policy=False):
    if notices is None:
        source_warnings(s, has_policy)
    fund_control(s, notices if notices is not None else st)
    holdings = s["holdings"]
    st.write(
        f"{len(s['coverage'])} קרנות · {len(holdings)} אחזקות · {len({h['Security ID'] for h in holdings.values()})} ניירות ייחודיים · {len(s['market'])} רשומות שוק"
    )
    fields = [
        "Equity Exposure",
        "FX Exposure",
        "Positive Bond Exposure",
        "Negative Bond Exposure",
    ]
    rows = []
    for f, pair in sorted(s["coverage"].items()):
        bank = s["bank"].get(f, {})
        rows.append(
            [
                ltr(f),
                ltr(coverage(*pair)),
                number(bank.get("NAV")),
                *[
                    number(bank.get(k), "%") + " / " + number(bank.get(k + " ILS"))
                    for k in fields
                ],
            ]
        )
    if not s.get("dictionary"):
        table(
            "נתוני בנק רשמיים · אחוזים / ש״ח",
            "קרן|כיסוי התאמות|שווי נקי ₪|מניות|מט״ח|אג״ח חיובי|אג״ח שלילי",
            rows,
        )
    if s["issues"]:
        groups = {}
        for issue in s["issues"]:
            loc, _, reason = issue.rpartition(" ")
            groups.setdefault(reason, []).append(loc)
        table(
            "בדיקת איכות · מיקום במקור",
            "מצב|כמות|גיליון, שורה ועמודה",
            [
                [
                    e(
                        {
                            "missing": "חסר",
                            "Excel": "שגיאת Excel",
                            "missing_tab": "גיליון מקור חסר",
                            "missing_rating": "גיליון דירוג חסר",
                            "missing_sheet": "גיליון חסר",
                            "missing_policy": "אין מדיניות מגבלות",
                            "outside_mapping": "תאים מחוץ למיפוי",
                            "unidentified_market": "שורת שוק ללא מזהה · נשמרה מחוץ להתאמות",
                            "confirmed_role": "סיווג באישור מפורש",
                            "unmatched": "ללא התאמה",
                        }.get(reason, reason)
                    ),
                    ltr(len(items)),
                    " · ".join(ltr(item) for item in items),
                ]
                for reason, items in groups.items()
            ],
        )
    else:
        st.success("אין חוסרים או כפילויות")


def reset_confirmation():
    S.confirm_time = False
    S.pop("preview_token", None)


def show_blocks(raw, bank_format, profile):
    findings = structural_report(raw, bank_format, profile)
    if findings:
        st.warning("חסימות מבניות ומגבלות סריקה · לפי הפרופיל הפעיל")
        st.code(
            "\n".join(f"{reason} · {n}" for reason, n in sorted(findings.items())),
            language="text",
        )


def currency_reason(v):
    from ingestion.validation import valid

    if not v:
        return "חסר"
    if v in BANK_CODES:
        return BANK_CODES[v]
    if v in BANK_CODES.values():
        return "תקין"
    if valid("Currency", v) or v.isdigit():
        return "קוד לא מוכר"
    reasons = []
    if v.strip() != v:
        reasons.append("רווחי קצה")
    if len(v.strip()) != 3:
        reasons.append("אורך שונה משלוש")
    if not v.strip().isascii() or not v.strip().isalpha():
        reasons.append("תווים שאינם אותיות לטיניות")
    elif not v.strip().isupper():
        reasons.append("אותיות קטנות")
    return " · ".join(reasons)


def audit_enabled(raw, profile):
    key = sha256(raw + str(profile).encode()).hexdigest()
    if st.get_option("server.address") not in (
        "127.0.0.1",
        "::1",
    ) or st.context.ip_address not in (None, "127.0.0.1", "::1", "::ffff:127.0.0.1"):
        st.caption(
            "אבחון עסקי זמין רק בהפעלת השרת המקומי עם ‎--server.address=127.0.0.1"
        )
        return None
    with st.expander("פתרון תקלות"):
        return st.checkbox(
            "אבחון עסקי מקומי · יש לי הרשאה לצפות בנתוני החוברת",
            key="audit" + key,
            on_change=reset_confirmation,
        )


def review_panel(raw, profile, unrated, path):
    from collections import Counter

    from openpyxl.utils.cell import range_boundaries

    from diagnose_workbook import business_audit
    from ingestion.workbook import label_key

    key = sha256(raw + str(profile).encode()).hexdigest()
    a = business_audit(raw, profile, unrated=unrated)
    st.subheader("בקרת יבוא · לפני שיוך ושמירה")
    fields = profile["fields"]["bank"]
    labels = profile["column_aliases"]["bank"]
    headers = []
    for c, role in fields.items():
        h = a["headers"][c]
        matches = [k for k, options in labels.items() if label_key(h) in options]
        status = (
            "תואם"
            if c in matches or h == c
            else (
                "חשד להחלפה עם " + ",".join(matches) if matches else "נדרש אימות כותרת"
            )
        )
        headers.append({"עמודה": c, "תפקיד": role, "כותרת בפועל": h, "בדיקה": status})
    st.dataframe(headers, hide_index=True)
    if not a["valid"]:
        st.error("הכותרות לא תואמות לפרופיל המאושר. נדרש תיקון הייצוא לפני יבוא.")
    merged = {}
    if a["merges"]:
        st.dataframe([{"טווח ממוזג": ref} for ref in a["merges"]], hide_index=True)
    for ref in a["merges"]:
        x, y, end, last = range_boundaries(ref)
        if None in (x, y, end, last) or y < 1 or last > 1048576 or end < x or last < y:
            raise ValueError("invalid_merge")
        for c in "ABEP":
            if x <= ord(c) - 64 <= end:
                for n in range(y, min(last, 5000) + 1):
                    if (n, c) in merged:
                        raise ValueError("invalid_merge")
                    merged[n, c] = ref
    pairs = Counter()
    detail = []
    types = Counter()
    missing = []
    currencies = Counter()
    names = set()
    choices = {}
    blockers = []
    saved = type_map(profile["_saved_types"], profile)
    dictionary = dd.uses_dictionary(a["records"])
    codes = Counter()
    previous = None
    prior_name = None
    runs = Counter()
    explicit = {}
    for _, row, err in a["records"]:
        if row["A"] and row["B"] and not ({"A", "B"} & err.keys()):
            explicit.setdefault(row["B"], set()).add(row["A"])
    for n, row, err in sorted(a["records"], key=lambda record: record[0]):
        f, b, d, s, v = (row[k] or "" for k in "ABCEP")
        summary = profile["summaries"].get(label_key(d))
        state = " + ".join(
            k + (" מלא" if (row[k] or "").strip() else " ריק") for k in "AB"
        )
        pairs[f, b, state] += 1
        if not f.strip() and b.strip():
            names.add(b)
        if f.strip():
            previous = n
        if b.strip():
            prior_name = n
        if not f.strip() and not b.strip():
            runs["שתי העמודות ריקות"] += 1
        elif not f.strip():
            runs["שם ללא מזהה"] += 1
        elif not b.strip():
            runs["מזהה ללא שם"] += 1
        else:
            runs["צמד מלא"] += 1
        spans = " · ".join(c + " " + merged[n, c] for c in "ABEP" if (n, c) in merged)
        occupied = ", ".join(a["occupied"][n])
        detail.append(
            {
                "שורה": n,
                "A": f,
                "B": b,
                "מבנה": state,
                "מיזוגים": spans,
                "שורת A קודמת": previous if not f.strip() else None,
                "שורת B קודמת": prior_name if not b.strip() else None,
                "שגיאות תא": ", ".join(err),
                "רמת מתאר": a["outline"][n],
                "עמודות": occupied,
            }
        )
        if dictionary:
            code = dd.code_of(row["D"])
            role = dictionary_role(code, d)
            if (
                code not in dd.LABELS
                and code
                and label_key(d)
                and not {"C", "D"} & err.keys()
            ):
                choices.setdefault((code, d, None), []).append(n)
                role = saved.get((code, d), role)
            reason = dictionary_blocker(code, d, err)
            if reason and not (reason == "unknown_code" and (code, d) in saved):
                blockers.append(blocker_row(n, code, d, err))
            codes[code, role] += 1
            if role in (dd.SECURITY, ACCOUNTING):
                currencies[
                    v, "ILS" if code == "100" and v == "05" else currency_reason(v)
                ] += 1
            continue
        if not s.strip():
            code = row["D"] or ""
            kind = (
                "שגיאת תא"
                if err
                else summary
                or saved.get((code, d))
                or ("בירור שורת אחזקה" if row["D"] or row["G"] else "תיאור ללא נייר")
            )
            types[code, d, kind, occupied] += 1
            item = {
                "שורה": str(n),
                "סוג": kind,
                **{c: row[c] for c in "ABCDGHKP"},
                "עמודות": occupied,
            }
            missing.append(item)
            if not err and not summary and label_key(d):
                group = (code, d, None if code.strip() else str(n))
                choices.setdefault(group, []).append(n)
        else:
            currencies[v, "שגיאת תא" if "P" in err else currency_reason(v)] += 1
    st.markdown("#### 1 · קרנות ומבנה הדוח")
    st.caption(" · ".join(f"{k} {n}" for k, n in runs.items()))
    if not explicit:
        st.warning(
            "אין צמדים מלאים לבניית מיפוי. בדקו אם מדובר בדוח היררכי או בעמודת מזהה חסרה."
        )
    if any(len(ids) > 1 for ids in explicit.values()):
        st.warning("שם קרן מקושר למספר מזהים בחוברת. אי אפשר לשייך לפי שם.")
    st.dataframe(
        [
            {"A": f, "B": b, "מבנה": state, "שורות": count}
            for (f, b, state), count in pairs.items()
        ],
        hide_index=True,
    )
    st.caption(
        f"מיזוגים בגיליון {len(a['merges'])} · שורות עם רמת מתאר {sum(x['רמת מתאר'] != '0' for x in detail)} · המשך אפשרי אחרי A מלאה {sum(x['שורת A קודמת'] is not None for x in detail)}. אין מילוי אוטומטי."
    )
    st.dataframe(detail, hide_index=True)

    def edit(rows, col, options=None):
        if not rows:
            return []
        config = (
            st.column_config.SelectboxColumn(options=options)
            if options
            else st.column_config.TextColumn()
        )
        edited = st.data_editor(
            rows,
            disabled=[k for k in rows[0] if k != col],
            column_config={col: config},
            hide_index=True,
            key=key + col,
            on_change=reset_confirmation,
        )
        return [{**item, col: new[col]} for item, new in zip(rows, edited, strict=True)]

    development = profile["_development"]
    if development and not profile["_verified"]:
        st.caption(
            "פיתוח בלבד · יצירת מזהים סינתטיים קבועים בקובץ fund-map.json נפרד. יש להשתמש בשמות סינתטיים בלבד."
        )
        if (
            a["valid"]
            and names
            and all(
                not (row["A"] or "").strip()
                and (row["B"] or "").strip()
                and not ({"A", "B"} & err.keys())
                for _, row, err in a["records"]
            )
            and st.button("יצירת מיפוי סינתטי קבוע לשמות אלה", key="create" + key)
        ):
            create_development_map(path, names)
            st.rerun()
    funds = (
        []
        if development
        else edit(
            [
                {
                    "שם מדויק": name,
                    "מזהים בחוברת": ", ".join(sorted(explicit.get(name, ()))),
                    "מזהה קיים": profile["_verified"].get(name, ""),
                }
                for name in sorted(names)
            ],
            "מזהה קיים",
        )
    )
    st.markdown(
        "#### 2 · סיווג לפי מילון 0.2"
        if dictionary
        else "#### 2 · שורות ללא נייר בעמודה E"
    )
    if dictionary:
        st.dataframe(
            [
                {
                    "קוד": code,
                    "תיאור": dd.LABELS.get(code),
                    "סיווג": role,
                    "שורות": count,
                }
                for (code, role), count in codes.items()
            ],
            hide_index=True,
        )
        st.caption(
            "קוד מוכר עם תיאור סותר דורש בירור במקור. מספר ב־E אינו גובר על סיווג D."
        )
        if blockers:
            st.error(
                f"{len(blockers)} שורות חוסמות. לכל שורה מצוינות הסיבה והפעולה הנדרשת. רק קוד לא מוכר ניתן לסיווג בטבלה שלמטה."
            )
            st.dataframe(blockers, hide_index=True)
    elif missing:
        st.caption(
            f"{len(missing)} שורות ללא E · {len({(c, d) for c, d, _, _ in types})} צמדי קוד ותיאור · {len(detail) - len(missing)} שורות עם מספר נייר"
        )
        with st.expander("פירוט שורות המקור ללא E"):
            st.dataframe(
                [
                    {"D": c, "C": d, "סוג": k, "עמודות": cols, "שורות": count}
                    for (c, d, k, cols), count in types.items()
                ],
                hide_index=True,
            )
            st.dataframe(missing, hide_index=True)
    else:
        st.caption("אין שורות ללא נייר")
    st.caption(
        "Accounting Item נכלל בשווי לפי הסימן ב־H. Information / Control הוא מידע בלבד. Fund Summary הוא סיכום לבקרה. בחרו NAV לשווי הרשמי. Securities מחייבים מספר נייר ב־E."
    )
    st.markdown("#### מיפוי חד־פעמי לפי קוד D ותיאור C")
    st.caption(
        "האישור חל על כל הקרנות בארכיון זה. רק צמד מלא וזהה יישמר עם אישור היבוא. "
        + (
            "קוד חסר מחייב בירור."
            if dictionary
            else "בהיעדר קוד נדרש אישור נפרד לשורה."
        )
    )
    pending = []
    known = []
    for (code, desc, single), indices in choices.items():
        row = {
            "D": code,
            "C": desc,
            "שורות": len(indices),
            "שורה ראשונה": indices[0],
            "תחולה": "שורה בלבד" if single else "סוג קבוע",
        }
        if (code, desc) in saved:
            known.append({**row, "סיווג מאומת": saved[code, desc]})
        else:
            pending.append({**row, "סיווג מאומת": ""})
    if known:
        st.caption("מיפויים שמורים שהותאמו לחוברת")
        st.dataframe(known, hide_index=True)
    if pending:
        st.caption(
            f"לסיווג נותרו {len(pending)} בחירות המכסות {sum(x['שורות'] for x in pending)} שורות."
        )
    summaries = edit(
        pending,
        "סיווג מאומת",
        ["", dd.SECURITY, ACCOUNTING, INFO, CONTROL]
        if dictionary
        else [
            "",
            ACCOUNTING,
            INFO,
            CONTROL,
            *sorted(set(profile["summaries"].values())),
        ],
    )
    st.markdown("#### 3 · מטבע אחזקות בעמודה P")
    if currencies:
        st.dataframe(
            [
                {"מקור": repr(v), "בדיקה": reason, "שורות": count}
                for (v, reason), count in currencies.items()
            ],
            hide_index=True,
        )
    tokens = [
        v
        for v, reason in currencies
        if v.strip().upper() in BANK_CODES.values()
        and reason not in ("תקין", "שגיאת תא")
    ]
    codes = edit([{"מקור": repr(v), "קוד מאומת": ""} for v in tokens], "קוד מאומת")
    st.caption(
        "01 = ILS · 02 = USD · 05 = ILS לפיקדון 100 בלבד. שווי סעיף חשבונאי נקרא בש״ח ללא המרה נוספת."
    )
    review = {
        "funds": {x["שם מדויק"]: x["מזהה קיים"] for x in funds if x["מזהה קיים"]},
        "summary": {
            str(x["שורה ראשונה"]): x["סיווג מאומת"]
            for x in summaries
            if x["סיווג מאומת"] and not x["D"].strip()
        },
        "types": [
            [x["D"], x["C"], x["סיווג מאומת"]]
            for x in summaries
            if x["סיווג מאומת"] and x["D"].strip()
        ],
        "currency": {
            v: x["קוד מאומת"]
            for v, x in zip(tokens, codes, strict=True)
            if x["קוד מאומת"]
        },
    }
    if not a["valid"]:
        return False
    if any(review.values()):
        if not st.checkbox(
            "אימתתי שיוכים, מטבעות, סימני הסעיפים וסיכומים מול מקור מוסמך. אין ניירות שסווגו כסעיפים או כסיכום.",
            key=key + sha256(str(review).encode()).hexdigest(),
            on_change=reset_confirmation,
        ):
            return False
        return review
    return None


def upload(path):
    st.subheader("יבוא חוברת Excel")
    if not S.get("business_entry"):
        st.caption(
            "1 בחירת חוברת ובדיקת מקור · 2 אישור מועד השוק · 3 בדיקת התצוגה ואישור יבוא"
        )
    st.caption(
        (
            "נתונים מקומיים בלבד"
            if S.get("business_entry") and not S.get("development")
            else "נתונים סינתטיים בלבד"
        )
        + " · ערכים מודבקים ללא נוסחאות וקישורים · עד 2 MiB"
    )
    file = st.file_uploader(
        "בחירת חוברת מקומית",
        type=["xlsx"],
        key="workbook",
        on_change=reset_confirmation,
    )
    if not file:
        return
    raw = file.getvalue()
    profile = None
    try:
        bank_format = path.name in ("bank-imports.sqlite", DEV_DB)
        profile = decode_profile(profile_bytes(path, bank_format))
        if S.get("business_entry") and not approved_bank_profile(profile):
            raise ValueError("invalid_profile")
        profile["_saved_types"] = (
            saved_types(path) if bank_format and approved_bank_profile(profile) else []
        )
        profile["_verified"] = local_funds(path, bank_format)
        profile["_development"] = path.name == DEV_DB
        review = None
        profile["_review"] = {}
        audit = bank_format and S.get("business_entry") and audit_enabled(raw, profile)

        holdings_only = False

        def read(confirmed_role):
            nonlocal review, profile, holdings_only
            if audit:
                review = review_panel(raw, profile, confirmed_role, path)
                if review is False:
                    return None
                profile = reviewed_profile(profile, review)
            bank_part, market_part = parse(
                raw, profile, bank_format=bank_format, unrated=confirmed_role
            )[:2]
            if bank_format and S.get("business_entry"):
                extra = rights.review(bank_part, review)
                if extra is not review:
                    review = extra
                    profile = reviewed_profile(profile, review)
                    bank_part = parse(
                        raw, profile, bank_format=bank_format, unrated=confirmed_role
                    )[0]
            holdings_only = not market_part["market"] and not market_part.get(
                "unidentified"
            )
            return bank_part

        unrated = False
        try:
            bank = read(False)
        except ValueError as err:
            if not bank_format or str(err) != "unknown_sheet_confirm_unrated":
                raise
            unrated = st.checkbox(
                "אני מאשר שהגיליון השלישי שאינו מזוהה לצד אחזקות ומניות הוא אג״ח לא מדורגות",
                key="role_" + sha256(raw + str(profile).encode()).hexdigest(),
                on_change=reset_confirmation,
            )
            if not unrated:
                st.warning(
                    "סיווג האג״ח אינו נקבע לפי מבנה העמודות. נדרש אישור לחוברת זו בלבד."
                )
                return
            bank = read(True)
        if bank is None:
            return
    except BlockedXML as ex:
        reason = {
            "definedName": "שם מוגדר בחוברת, למשל אזור הדפסה או טווח סינון",
            "extLst": "רשימת הרחבות של Excel",
            "dataValidations": "כללי אימות נתונים",
            "f": "נוסחת תא",
            "formula": "מבנה נוסחה שאינו נתמך",
            "formula1": "נוסחת אימות ראשונה",
            "formula2": "נוסחת אימות שנייה",
            "hyperlink": "היפר־קישור",
            "externalReferences": "הפניות חיצוניות",
            "oleObjects": "אובייקטים מוטמעים",
            "Relationship": "קישור חיצוני או יעד שאינו מורשה",
        }[ex.tag]
        st.error(f"החוברת נדחתה · {reason}. הנתונים הקודמים נשמרו.")
        st.code(f"{desk_errors.code(ex)} | {ex.part} | {ex.tag}", language="text")
        show_blocks(raw, bank_format, profile)
        return
    except ValueError as ex:
        if str(ex) in {
            "invalid_profile",
            "unsupported_units",
            "invalid_column_mapping",
            "sheet_config",
            "ambiguous_alias",
            "invalid_alias",
            "invalid_funds",
            "duplicate_profile_key",
        }:
            st.error(
                "פרופיל היבוא אינו תקין. יש לבדוק מיפוי, יחידות, גיליונות ומזהי קרנות. הנתונים הקודמים נשמרו."
            )
        elif str(ex).startswith("conflicting_fund_date"):
            st.error(
                "באותה קרן נמצאו תאריכי שיערוך סותרים בעמודה Y. יש לבדוק את שורת המקור המצוינת."
            )
        elif str(ex) == "missing_date":
            st.error("חסר תאריך שיערוך תקין בעמודה Y.")
        elif str(ex) == "identity_changed":
            st.error(
                "שיוך פיתוח השתנה לעומת הארכיון. יש לשחזר את הצמדים הקבועים בקובץ המיפוי. מותר להוסיף צמדים חדשים."
            )
        elif str(ex).startswith("duplicate_security "):
            st.error(
                "מספר נייר חוזר בנתוני השוק עם ערכים שונים או בגיליונות שונים. המספר אחרי שם הגיליון מציין שורת מקור. נדרש בירור לפני שמירה."
            )
        elif str(ex).startswith("ambiguous_market_header "):
            st.error(
                "נמצאה כותרת שוק חלקית או מעורבת בנתונים. יש לבדוק את השורה המצוינת."
            )
        elif str(ex).startswith("duplicate_holding "):
            st.error("אותו נייר מופיע יותר מפעם אחת באותה קרן. נדרש בירור לפני שמירה.")
        elif str(ex) == "duplicate_accounting":
            st.error(
                "נמצאו סעיפים חשבונאיים זהים באותה קרן. נדרש בירור במקור למניעת ספירה כפולה."
            )
        elif str(ex) == "invalid_item_type":
            st.error(
                "מיפוי סוגי הסעיפים אינו תקין או סותר החלטה שמורה. יש לבדוק את הצמדים המדויקים באבחון המקומי."
            )
        elif str(ex) == "unclassified_record":
            st.error(
                "נדרש סיווג מפורש לכל שורה ללא נייר שאינה סיכום מוכר. פתחו אבחון עסקי מקומי."
            )
        elif str(ex) == "invalid_currency":
            st.error("מטבע חסר או לא מוכר. הקודים המאושרים הם 01 ו־02 או ILS ו־USD.")
        elif str(ex) == "invalid_summary":
            st.error("נדרש סיכום מוכר בשורה ללא נייר וללא שגיאות.")
        elif str(ex).startswith("unexpected_fund"):
            st.error(
                "לא ניתן לאמת את שיוך הקרן. נדרשת התאמה מדויקת וחד־ערכית בחוברת או במיפוי המקומי המאומת fund-map.json."
            )
        elif str(ex).startswith("conflicting_row"):
            st.error(
                "החוברת נדחתה · שורת סיכום רשמית מכילה מזהה אחזקה או כמות. יש להפריד בין אחזקות לסיכומי בנק."
            )
        elif str(ex).startswith(("percentage_format ", "unresolved_format ")):
            location = str(ex).split(" ", 1)[1]
            reason = (
                "עיצוב אחוזים אינו נתמך"
                if str(ex).startswith("percentage_format")
                else "לא ניתן לאמת את יחידות העיצוב"
            )
            st.error(
                f"החוברת נדחתה · {location} · {reason}. יש להסיר עיצוב מספרי מטעה או לא מזוהה ולהזין נקודות אחוז כמספר רגיל, למשל 1.2 עבור 1.2%. הנתונים הקודמים נשמרו."
            )
        else:
            st.error(
                "החוברת נדחתה · יש לבדוק מבנה, כפילויות, שדות חובה וקישורים. הנתונים הקודמים נשמרו."
            )
        with st.expander("פרטי שגיאת המקור"):
            st.code(desk_errors.code(ex))
        if profile is not None:
            show_blocks(raw, bank_format, profile)
        return
    if audit and (reconciliation_blocked(bank) or (review or {}).get("types")):
        fund_control(bank)
    date_col = next(
        k for k, v in profile["fields"]["bank"].items() if v == "Holdings Date"
    )
    dates = sorted(set(bank.get("fund_dates", {}).values()))
    plain = bool(holdings_only and bank.get("dictionary") and S.get("business_entry"))
    if plain:
        pass  # the date is shown once, next to the approval button
    elif len(dates) > 1:
        st.write(f"תאריכי שיערוך לפי קרן מעמודה {date_col}")
        st.dataframe(
            [
                {"קרן": f, "תאריך שיערוך": d}
                for f, d in sorted(bank["fund_dates"].items())
            ],
            hide_index=True,
        )
    else:
        st.write(f"תאריך אחזקות מעמודה {date_col} · " + bank["day"])
    if not plain and not S.get("confirm_time"):
        st.markdown(
            f"**סיכום יבוא ראשוני** · {len(bank['fund_dates'])} קרנות · "
            f"{len(bank['holdings'])} אחזקות · טרם נבדקו כפילויות בארכיון"
        )
    # A holdings tab alone carries no market figures, so there is no time to ask for.
    no_market = plain
    unknown_time = no_market or (
        bank.get("dictionary")
        and st.checkbox(
            "מועד תצפית השוק אינו ידוע",
            key="unknown_market_time",
            on_change=reset_confirmation,
        )
    )
    t = (
        None
        if unknown_time
        else st.text_input(
            "מועד תצפית שוק כולל הפרש מ־UTC",
            placeholder="2026-12-17T07:00+02:00",
            key="observed",
            on_change=reset_confirmation,
        )
    )
    confirmed = no_market or st.checkbox(
        "אישרתי שאין מועד שוק מאומת"
        if unknown_time
        else "אישרתי את מועד התצפית בלבד, לא את יום המסחר האפקטיבי",
        key="confirm_time",
    )
    if not confirmed:
        st.info(
            "אישור היבוא חסום עד לאישור מועד השוק בתיבה למעלה. נדרש תאריך ושעה עם אזור זמן שאינם קודמים לשיערוך, או סימון מפורש של מועד לא ידוע כשהאפשרות זמינה."
        )
        return
    try:
        p = preview(
            path,
            raw,
            t,
            bank_format=bank_format,
            unrated=unrated,
            review=review,
            require_approved=S.get("business_entry", False),
        )
    except (ValueError, OverflowError):
        st.error(
            "נדרשת שעה עם אזור זמן ותאריך שאינו קודם לאחזקות. יש לבדוק גם את תקינות המקורות."
        )
        return
    # On the business screen the checks stay folded away unless something blocks.
    clean = bool(S.get("business_entry")) and not reconciliation_blocked(p["snapshot"])
    if not clean:
        st.subheader("תצוגה מקדימה · טרם נשמר")
    stale = "האישור הקודם פג · המקור, הגרסאות, התצורה או הכללים השתנו. יש לבדוק את התצוגה החדשה ולאשר מחדש."
    if S.get("preview_token", p["token"]) != p["token"]:
        st.warning(stale)
    S.preview_token = p["token"]
    snapshot = p["snapshot"]
    matched, total = map(sum, zip(*snapshot["coverage"].values()))
    counts = f"{len(snapshot['coverage'])} קרנות · {len(snapshot['holdings'])} אחזקות"
    if clean:
        st.markdown(f"**מוכן לשמירה** · {counts} · {bank['day']}")
        action = st.container()
    technical = st.expander("פרטים טכניים") if clean else st.container()
    with technical:
        with st.expander("אבחון מקור, גרסאות ומיפוי"):
            st.caption(f"תצורה {p['config']['version']} · מיפוי {p['mapping_version']}")
            if "canonical" in p:
                trace = p["canonical"]
                repeats = sum(
                    len(rows) for rows in trace.get("market_headers", {}).values()
                )
                if repeats or trace.get("identical_market_rows"):
                    st.caption(
                        f"כותרות שוק חוזרות {repeats} · שורות שוק זהות שאוחדו {trace.get('identical_market_rows', 0)} · מספרי השורות נשמרו לשחזור"
                    )
                if trace.get("isolated_taskpanes"):
                    st.info(
                        "זוהתה חלונית תוסף Office. רכיביה בודדו בזיכרון. התוסף לא הופעל וקובץ המקור נשאר ללא שינוי."
                    )
                st.caption(
                    f"חוברת ערכים מקומית · תאים מחוץ למיפוי {trace['outside_mapping']} · "
                    f"תאי עזר {trace['auxiliary_cells']} · שורות פתיחה וכותרות חוזרות {trace['preamble_or_repeat_rows']}"
                )
                with st.expander("עקיבות וחתימות SHA-256"):
                    st.write(
                        f"מטא־דאטה שאומת והופרד מהערכים · חלקי Office {trace['office_parts']} · "
                        f"חלקי עזר {trace['auxiliary_parts']} · שמות {trace['defined_names']} · הרחבות {trace['extension_groups']}"
                    )
                    st.code(
                        f"source  {trace['source']}\nvalues  {trace['values_sha256']}",
                        language="text",
                    )
        with st.expander("מגבלות וספים לאישור"):
            st.json(p["config"])
        st.write("מועד תצפית UTC · " + (p["stamp"] if p["confirmed"] else "לא ידוע"))
        source_warnings(snapshot)
        notices = st.container()
        st.markdown(
            f"**סיכום יבוא** · {counts} · התאמות שוק {matched}/{total} · {len(snapshot['issues'])} הערות איכות"
        )
        if not clean:
            action = st.container()
        with st.expander("פירוט בדיקות, התאמות וטבלאות המקור"):
            summary(snapshot, notices)
    if reconciliation_blocked(p["snapshot"]):
        action.error("אישור היבוא חסום עקב פערים בבקרת הקרן. ראו פירוט למטה.")
        locations = p["canonical"]["rows"]
        rows = [
            {
                "קרן": fund,
                "שורה": locations[group][key],
                "סוג": group,
                "שווי H": p["snapshot"][group][key]["raw"]["H"],
                "אחוז K": p["snapshot"][group][key]["raw"]["K"],
            }
            for fund, c in p["snapshot"]["reconciliation"].items()
            for group, key in c.get("discrepancies", [])
        ]
        if rows:
            st.caption(
                "שורות שבהן השווי והמשקל אינם תואמים לשווי הנקי הרשמי או שחסר נתון לאימות."
            )
            st.dataframe(rows, hide_index=True)
        return
    if p["duplicate"]:
        st.info(f"כפילות · דוח #{p['duplicate']} כבר נשמר")
        return
    correction = bool(p["changes"])
    if correction:
        st.warning("תיקון גרסה קיימת · נדרש אישור מפורש")
        rows = []
        for kind, items in p["changes"].items():
            for group, key, before, after in items:
                old = (before or {}).get("raw", {})
                new = (after or {}).get("raw", {})
                for k in sorted(old.keys() | new.keys()):
                    if old.get(k) != new.get(k) or (before or {}).get("errors", {}).get(
                        k
                    ) != (after or {}).get("errors", {}).get(k):
                        rows.append(
                            [
                                e(kind),
                                e(group),
                                ltr(key),
                                "הוספה" if not old else "הסרה" if not new else "עדכון",
                                ltr(k),
                                ltr(old.get(k)),
                                ltr(new.get(k)),
                            ]
                        )
        table("שינויים במקור", "ציר|סוג|מזהה|פעולה|עמודה|קודם|חדש", rows)
        with st.expander("פרטי השינויים המלאים"):
            st.json(p["changes"])
    if (st if correction else action).button(
        "אישור תיקון ושמירה" if correction else "אישור יבוא",
        type="primary",
        key="save_" + p["token"],
    ):
        try:
            i = commit(path, p, approve=correction)
        except ValueError as exc:
            if str(exc) != "stale_preview":
                raise
            st.warning(stale)
            return
        S.pop("preview_token", None)
        S.notice = f"היבוא נשמר · דוח #{i}"
        S.pending_report = i
        st.rerun()
    if st.button("ביטול יבוא", key="abort_import"):
        S.page = "overview"
        st.rerun()


def observations(r, a, names, confirmed):
    def delta(x, key):
        if not confirmed or not r["previous"]:
            return number(None)
        return number(x, "", True) + (
            " ◆ סף" if x is not None and x.copy_abs() >= a["thresholds"][key] else ""
        )

    st.caption("שינוי בין תצפיות בלבד בנ״ב · ◆ הגעה לסף או מעבר לו · ללא התראה יומית")
    observed = "לא ידוע" if r["stamp"].startswith("unknown-") else r["stamp"]
    html(
        f"""<div class="strip"><span>תצפית קודמת · {ltr(r["previous"] or "חסר")}</span><span>תצפית נוכחית · {ltr(observed)}</span></div>"""
    )
    table(
        "תצפיות שוק",
        "נייר|שינוי יומי מדווח|מחזור מדווח|Δ תשואה נ״ב|Δ מרווח נ״ב",
        [
            [
                security(s, names),
                number(x["price"], "%", True),
                number(x["reported_turnover"]),
                delta(r["deltas"][s][0], "yield"),
                delta(r["deltas"][s][1], "spread"),
            ]
            for s, x in r["market"].items()
        ],
    )


def capture_status(stamp, capture):
    now = datetime.now(UTC)
    state = (
        "בתוקף לפי הגיל המוגדר"
        if market_snapshot.fresh(stamp, now, capture["max_age_seconds"])
        else "מחוץ לחלון הטריות"
    )
    st.caption(
        f"שוק {stamp} · לכידה {capture['at']} · {state} בבדיקה {now:%H:%M:%S} UTC · אין ניטור רציף"
    )


def market_panel(path, record):
    st.subheader("תמונת שוק יומית")
    last = market_snapshot.latest(path)
    if last:
        capture_status(last["stamp"], last)
        st.button(
            f"שחזור תמונת שוק אחרונה #{last['id']}",
            key="market_restore",
            on_click=open_report,
            args=(last["id"],),
        )
    else:
        st.caption("טרם נשמרה תמונת שוק דרך Excel פתוח.")
    if not morning_ui.local_access():
        st.caption("לכידה זמינה רק בחיבור מקומי לשרת מקומי.")
        return
    profile = path.parent / market_snapshot.PROFILE
    if not profile.is_file():
        st.info(
            "ללכידה נדרש קובץ market-snapshot.json מקומי עם מיפוי מאומת של מקורות Terminal."
        )
        st.button("עדכון ושמירת תמונת שוק", key="market_capture", disabled=True)
        return
    i, days, _ = record
    st.caption(
        f"בסיס האחזקות הוא הדוח האחרון שנשמר #{i} · שיערוך {days}. יש לפתוח את חוברות המניות והאג״ח באותו מופע Excel. הפעולה אינה מרעננת את המקור."
    )
    if not st.button("עדכון ושמירת תמונת שוק", key="market_capture", type="primary"):
        return
    try:
        config = decode_profile(profile.read_bytes())
        with st.spinner("בדיקת חיבור, טריות ועקביות בין החוברות"):
            saved = market_snapshot.update(path, i, config)
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        ArithmeticError,
        OverflowError,
        OSError,
        sqlite3.Error,
        subprocess.SubprocessError,
    ) as exc:
        reason = {
            "count": "ספירת המקור חסרה או אינה תואמת לטווח",
            "cell": "תא נדרש ריק או מכיל שגיאת Excel",
            "header": "כותרות המקור אינן תואמות לפרופיל",
            "id": "לא ניתן לקרוא מזהה נייר ללא אובדן דיוק",
            "age": "לא הוגדר חלון טריות תקין",
            "stale": "מועד השוק ישן או עתידי",
            "clock": "נדרש מועד שוק אחיד כולל אזור זמן",
            "offline": "אין אישור לחיבור פעיל",
            "excel": "אין גישה למופע Excel פעיל",
            "closed": "חוברת מקור אינה פתוחה במופע הפעיל",
            "unstable": "הנתונים השתנו במהלך הקריאה",
            "busy": "Excel עסוק בחישוב",
            "conflict": "קיימת תצפית אחרת באותו מועד",
            "older": "כבר קיימת תצפית מאוחרת יותר",
            "base": "דוח האחזקות השתנה או אינו מתאים ללכידה",
            "mapping_required": "נדרש מיפוי Terminal מאומת ונעול לדוח",
            "reference_window": "מיפוי Terminal אינו תקף למועד התצפית",
            "incomplete": "נתונים חלקיים או חסרים",
            "identity": "מזהה חסר, כפול או סיווג סותר",
            "unmatched": "אין התאמה לאחזקות",
            "units": "יחידות המקור אינן תואמות",
        }.get(str(exc), "יש לבדוק את המיפוי, החיבור ותקינות הנתונים")
        if isinstance(exc, subprocess.TimeoutExpired):
            reason = "Excel לא השיב בזמן"
        st.error(f"תמונת השוק לא נשמרה · {reason}. ההיסטוריה נשמרה.")
        return
    S.notice = "התצפית כבר שמורה" if saved == i else f"תמונת השוק נשמרה בדוח #{saved}"
    S.pending_report = saved
    st.rerun()


def render(path, periods, labels):
    if "pending_report" in S:
        morning = S.get("page") == "findings"
        saved = S.pop("pending_report")
        if S.get("business_entry") and (records := catalog(path)):
            # A file of an earlier date is history: keep showing the newest day.
            import screens

            saved = screens.default_report(records)
        open_report(saved)
        if morning:
            S.page = "findings"  # loaded from the morning page: stay on it
    records = catalog(path, valuation_labels=True)
    if S.get("business_entry") and not S.get("development"):
        import screens

        return screens.business(path, records)
    if S.page == "data":
        if records and S.get("business_entry"):
            morning_report = st.selectbox("דוח לתמונת בוקר", [r[0] for r in records])
            morning_ui.panel(path, morning_report)
            with st.expander("לכידה חיה · Live Capture"):
                market_panel(path, records[0])
        upload(path)
    if not records:
        st.info("אין דוחות יבוא · בחירת חוברת במרכז הנתונים")
        return
    if "notice" in S:
        st.success(S.pop("notice"))
    with st.expander("ארכיון יבוא · שחזור דוחות"):
        for i, d, t in records:
            if t.startswith("unknown-"):
                t = "מועד שוק לא ידוע"
            st.button(
                f"שחזור #{i} · {d} · {t}",
                key=f"restore{i}",
                on_click=open_report,
                args=(i,),
            )
    i = S.get("file_id", records[0][0])
    r, a, data, m = replay(path, i)
    if "capture" in m:
        capture_status(m["confirmed"], m["capture"])
    day = r["day"]
    s = data[day]
    left, mid, right = st.columns(3)
    funds = sorted(s["coverage"])
    f = left.selectbox(
        "קרן",
        ["all", *funds],
        key="file_fund",
        format_func=lambda f: "כל הקרנות" if f == "all" else f,
    )
    dates = s.get("fund_dates", {})
    mixed = f == "all" and len(set(dates.values())) > 1
    if mixed:
        st.info("תאריכי השיערוך שונים. בחרו קרן להשוואה לפי תאריכי השיערוך שלה.")
    valuation = dates.get(f, day)
    from datetime import timedelta

    latest = date.fromisoformat(valuation) - timedelta(days=1)
    previous = max(
        (d for d in m.get("fund_pairs", {}).get(f, data) if d < valuation), default=None
    )
    if not mixed:
        st.caption(f"שיערוך אחזקות {valuation} · שיערוך קודם זמין {previous or 'חסר'}")
    if S.get("file_date") and S.file_date > latest:
        S.pop("file_date", None)
    period = mid.selectbox(
        "השוואת אחזקות",
        list(periods),
        format_func=lambda k: "שיערוך קודם זמין" if k == "daily" else periods[k],
        key="file_period",
        disabled=mixed,
    )
    sel = (
        right.date_input(
            "תאריך בסיס",
            max_value=latest,
            value=date.fromisoformat(previous) if previous else latest,
            key="file_date",
        ).isoformat()
        if period == "selected" and not mixed
        else None
    )
    if (
        "fund_pairs" in m
        and m.get("environment") != "development"
        and S.get("business_entry")
        and morning_ui.local_access()
    ):
        derived.offer(st, path, i, m)
    # Every report passes the valuation controls, including the old layouts.
    r, a, data, m = derived.view(path, i, None if f == "all" else f, sel)
    if "valuation_version" in r:
        st.caption("השוואה נגזרת · " + " · ".join(r["valuation_version"][:2]))
    if reason := r.get("valuation_warning"):
        st.warning(
            "אין השוואה יומית או התראות שינוי אחזקה · "
            + {
                "missing_calendar": "אין לוח שיערוך מאומת לקרן",
                "calendar_out_of_range": "אין כיסוי לתאריך הקודם",
                "missing_snapshot": "חסר דוח ביום המסחר הקודם",
                "mixed_fund_dates": "יש לבחור קרן להשוואה",
            }.get(reason, reason)
            + " · שיערוך קודם זמין הוא להשוואה היסטורית בלבד."
        )
    if r.get("recorded_only"):
        st.warning(
            "דוח ישן · תוצאות כפי שנרשמו בזמן היבוא אינן מאומתות לפעולה. המקור נשמר לשחזור."
        )
    day = r["day"]
    s = data[day]
    if f != "all" or period != "daily":
        st.info("תצוגה נגזרת · מקורות נעולים")
    else:
        st.info(f"דוח יבוא מאומת #{i}")
    b = r["comparisons"]["daily" if mixed else period]
    if period == "daily" and b["status"] != "VALID":
        b = r["comparisons"].get("last_available", b)
    valuation_label = ", ".join(sorted(set(dates.values()))) if mixed else day
    base_label = "לפי קרן" if mixed else f"{b['day'] or 'חסר'} {business(b['reason'])}"
    st.write(
        f"אחזקות {valuation_label} · גרסה {r['version']} | תצפית שוק {m['confirmed'] or 'לא ידוע'} · גרסה {m['refs']['market'][1]} | יבוא {m.get('imported_at', 'לא תועד')} | בסיס {base_label} | כיסוי {coverage(*map(sum, zip(*r['coverage'].values())))}"
    )
    has_policy = has_history = False
    if S.get("business_entry") and "fund_pairs" in m and S.page != "data":
        has_policy = morning_ui.policy(path, i, s, r, a)
        if S.page in ("overview", "alerts"):
            has_history = morning_ui.morning_view(path, i, f, a)
    if not has_history:
        st.caption(
            "יבוא סטטי · שינוי יומי מדווח בלבד. התראות שוק נבדקות בנפרד בתמונת הבוקר ההיסטורית."
        )
    if not has_history and (not m["confirmed"] or not r["previous"]):
        st.info(
            "אין זוג תצפיות שוק מאומתות לשינוי היסטורי. השוואת האחזקות נבדקת בנפרד."
        )
    with st.expander("גרסאות, תצורה וכללי חישוב"):
        st.json({k: v for k, v in m.items() if k != "item_types"})
    if S.page != "data":
        source_warnings(s, has_policy)
    names = labels(s)
    if S.page == "overview":
        overview(r, a, names)
        fund_control(s)
        if has_history:
            with st.expander("תצפיות סטטיות מדוחות יבוא"):
                observations(r, a, names, m["confirmed"])
        else:
            observations(r, a, names, m["confirmed"])
    elif S.page == "alerts":
        pr = st.selectbox(
            "עדיפות",
            ["all", "HIGH", "NORMAL"],
            format_func={"all": "הכול", "HIGH": "גבוהה", "NORMAL": "רגילה"}.get,
        )
        kind = st.selectbox(
            "סוג",
            ["all", "holding", "exposure", "market"],
            format_func={
                "all": "הכול",
                "holding": "אחזקה",
                "exposure": "חשיפה",
                "market": "שוק",
            }.get,
        )
        events(a, names, priority=pr, kind=kind)
        with st.expander("סיבות לחסימה"):
            st.json(a["market_status"])
    elif S.page == "portfolio" and f != "all":
        base = None
        if b["version"]:
            old = data[b["day"]]
            base = calculate({b["day"]: old}, r["config"])
            names = {**labels(old), **names}
        chart = bank_chart(s, f) if s.get("dictionary") else None
        issue = comparison_issue(s, old if base and b["day"] < day else None, f)
        if chart is not None:
            ids = {
                sid
                for side in r["analytics"][f].values()
                for sid in side["bonds"].get("all", {}).get("ids", [])
            }
            full, covered, n, total = bond_scope(s, f, ids)
            relative = relative_coverage(full, covered)

            def pct(x):
                return display(x) + "%" if x is not None else "חסר"

            st.write(
                f"אג״ח ממשקל ה־NAV לפי K חתום · כלל האג״ח {pct(full)} · מכוסה מהקרן {pct(covered)} · כיסוי מתוך האג״ח {relative + '%' if relative else 'חסר'} · ניירות {n} מתוך {total}"
            )
            st.caption(
                "המשקל המלא כולל גם כמות אפס. הכיסוי כולל התאמות בניתוח לונג ושורט לכמויות שאינן אפס. הכיסוי הכספי לכל מדד מבוסס על שווי מוחלט בש״ח. מח״מ, תשואה ומרווח מחושבים על הניירות המכוסים בלבד. הכיסוי לכל מדד הוא מתוך ההתאמות הרלוונטיות בגיליונות השוק. שינויי שוק מוצגים בנפרד בתצפיות שוק."
            )
        portfolio(
            r, base, b, names, aggregate(s), allocation_chart=chart, history_issue=issue
        )
        if s.get("dictionary"):
            dictionary_control(s, {f: s["reconciliation"][f]})
        exposure_table([(f, k, x) for k, x in r["exposures"][f].items()])
    elif S.page == "data":
        st.subheader("הדוח השמור")
        summary(s)
    if S.page in ("overview", "portfolio") and f == "all":
        for fund in funds:
            st.button(
                "ניתוח הקרן · " + fund,
                key="import_" + fund,
                on_click=choose,
                args=(fund,),
            )


def change_profile():
    for key in (
        "file_id",
        "file_fund",
        "file_date",
        "file_period",
        "preview_token",
        "confirm_time",
        "observed",
        "workbook",
        "notice",
    ):
        S.pop(key, None)
    S.page = "data"


def failure_code(exc):
    """Expose only fixed technical labels, never messages, paths or input."""
    if isinstance(exc, InvalidOperation):
        if exc.args != ([ConversionSyntax],):
            return "DECIMAL_INVALID"
        tb = exc.__traceback__
        while tb:
            if tb.tb_frame.f_code is metric_number.__code__:
                field = tb.tb_frame.f_locals.get("field")
                labels = {
                    "FX Rate": "FX_RATE",
                    "Gross Holding Yield": "YIELD",
                    "Gross Duration": "DURATION",
                    "Government Spread": "SPREAD",
                    "Daily Monetary Turnover": "TURNOVER",
                    "Daily Price Change": "PRICE_CHANGE",
                    "P/E": "PE",
                    "P/B": "PB",
                }
                if field in labels:
                    return "DECIMAL_CONVERSION/" + labels[field]
            tb = tb.tb_next
        return "DECIMAL_CONVERSION"
    if isinstance(exc, ZeroDivisionError):
        return "ZERO_DIVISION"
    if isinstance(exc, sqlite3.Error):
        name = getattr(exc, "sqlite_errorname", "")
        if name.startswith("SQLITE_") and getattr(sqlite3, name, None) == getattr(
            exc, "sqlite_errorcode", -1
        ):
            return name
        return "SQLITE"
    if isinstance(exc, ValueError):
        for code in (
            "source_integrity",
            "archive_integrity",
            "result_mismatch",
            "rules_changed",
            "missing_version",
            "missing_report",
            "identity_changed",
            "fund_reconciliation",
            "approval_required",
            "invalid_profile",
            "invalid_funds",
            "unknown_fund",
        ):
            if exc.args == (code,):
                return code.upper()
        return "VALIDATION"
    for kind, label in (
        (KeyError, "KEY"),
        (TypeError, "TYPE"),
        (ArithmeticError, "ARITHMETIC"),
        (PermissionError, "ACCESS"),
        (FileNotFoundError, "MISSING_FILE"),
    ):
        if isinstance(exc, kind):
            return label
    return "IO"


def failure_stage(exc):
    stages = {
        "catalog": "CATALOG",
        "upload": "UPLOAD",
        "preview": "PREVIEW",
        "commit": "CONFIRM",
        "replay": "RESTORE",
        "render": "DISPLAY",
    }
    stage = "WORKSPACE"
    tb = exc.__traceback__
    while tb:
        fn = tb.tb_frame.f_code.co_name
        if fn in stages:
            stage = stages[fn]
        elif stage in ("CONFIRM", "RESTORE") and fn in (
            "dependencies",
            "prepare",
            "valuation_build",
            "load",
            "manifest",
        ):
            stage += "-" + fn.upper()
        tb = tb.tb_next
    return stage


def workspace(home, periods, labels, *, prod=False):
    if prod:
        S.development = False
        S.files = S.business_entry = True
        st.caption("PROD · סביבת בנק מקומית")
    bank_path = home / "bank-imports.sqlite"
    if os.getenv("DESK_ENTRY", "") == "business" and "business_entry" not in S:
        # The synthetic demo opens straight on the business screens.
        S.files = S.business_entry = True
    if S.get("development"):
        bank_path = home / "development" / DEV_DB
        bank_path.parent.mkdir(exist_ok=True)
    S.setdefault("files", bank_path.exists() or (home / "imports.sqlite").exists())
    # The morning page carries no technical controls; they appear under "ניהול".
    morning = S.get("business_entry") and S.page in ("findings", "fund", "sheet")
    if not prod and not morning:
        st.button(
            "חזרה להדגמה" if S.files else "יבוא Excel · ניהול ובקרה",
            key="file_mode",
            on_click=switch,
        )
    if not S.get("business_entry"):
        st.button(
            "פיתוח · יבוא בנק סינתטי",
            key="development_import",
            on_click=switch,
            args=(True, True),
        )
        st.button(
            "יבוא עסקי · פרופיל בנק מאושר",
            key="business_import",
            on_click=switch,
            args=(True,),
        )
    if S.files:
        try:
            if S.get("business_entry"):
                if not approved_bank_profile(
                    decode_profile(profile_bytes(bank_path, True))
                ):
                    st.error(
                        "הפרופיל המקומי אינו תואם לפרופיל המאושר. היבוא העסקי חסום."
                    )
                    st.stop()
                bank_format = True
                if S.get("development") or not morning:
                    st.caption(
                        "פיתוח בלבד · מזהים וארכיון סינתטיים נפרדים"
                        if S.get("development")
                        else "מסלול עסקי · פרופיל בנק מאושר · ארכיון נפרד"
                    )
            else:
                bank_format = st.checkbox(
                    "מבנה בנק · ארכיון נפרד ללא מגבלות הדגמה",
                    key="bank_format",
                    on_change=change_profile,
                )
                st.caption(
                    "פרופיל פעיל · בנק בבחירה ידנית"
                    if bank_format
                    else "פרופיל פעיל · הדגמה"
                )
            render(
                bank_path if bank_format else home / "imports.sqlite", periods, labels
            )
        except (
            ValueError,
            KeyError,
            TypeError,
            ArithmeticError,
            sqlite3.Error,
            OSError,
        ) as exc:
            st.error(
                "לא ניתן לאמת או לשמור את הדוח. יש לבדוק גרסאות מקור, תצורה ותצוגה מקדימה."
                f" · {failure_stage(exc)}/{failure_code(exc)}"
            )
        st.stop()
