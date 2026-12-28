"""Presentation for verified dashboard reports."""

from decimal import Decimal as D
from decimal import localcontext
from html import escape

import streamlit as st

from financial.metrics import context, display, ratio

LABELS = {
    "equity": "מניות",
    "bond": "אג״ח",
    "fx": "מט״ח",
    "high_risk": "אג״ח בסיכון גבוה",
    "price": "מחיר",
    "yield": "תשואה",
    "spread": "מרווח",
    "turnover": "מחזור",
    "weight": "משקל",
    "ENTRY": "כניסה",
    "EXIT": "יציאה",
    "REVERSAL": "היפוך",
}
STATE = {
    "ABOVE": "מעל תקרה",
    "BELOW": "מתחת לרצפה",
    "AT_LIMIT": "בגבול",
    "INSIDE": "בטווח",
    "UNAVAILABLE": "חסום",
}


def e(x):
    return escape(str(x)) if x is not None else "חסר"


def coverage(n, total):
    return (
        f"{n}/{total} ({ratio(D(n * 100), D(total))['display']}%)"
        if total
        else "לא זמין"
    )


def ltr(x, cls=""):
    return f'<bdi dir="ltr" class="{cls}">{e(x)}</bdi>'


def security(s, names):
    return ltr(s + (" · " + names[s] if names.get(s) else ""))


def number(x, unit="", signed=False, exact=False, price=False):
    if x is None:
        return '<span class="muted">חסר</span>'
    x = D(x)
    v = format(x, "f") if exact else display(x)
    if signed and x > 0 and v != "0.00":
        v = "+" + v
    return ltr(v + unit, ("down" if x < 0 else "up" if x > 0 else "") if price else "")


def html(s):
    st.markdown(s, unsafe_allow_html=True)


def table(title, heads, rows, empty="אין רשומות"):
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    cols = "".join(f"<th>{x}</th>" for x in heads.split("|"))
    html(
        f'<section class="panel"><h4>{title}</h4><table><thead><tr>{cols}</tr></thead><tbody>{body}</tbody></table>{"" if body else e(empty)}</section>'
    )


TERMS = {
    "VALID": "תקין",
    "WARNING": "אזהרה",
    "ERROR": "שגיאה",
    "PARTIAL": "כיסוי חלקי",
    "UNAVAILABLE": "לא זמין",
    "BLOCKED": "חסום",
    "partial": "נקלט עם אזהרה",
    "saved": "נקלט",
    "duplicate": "כבר קיים",
    "failed": "קליטה נכשלה",
    "pending": "ממתין לאישור",
    "missing": "נתון חסר",
    "unmatched": "ללא התאמה",
    "not_applicable": "לא חל",
    "foreign_market": "לא חל בשוק זר",
    "missing_snapshot": "אין תמונה בתאריך",
    "missing_calendar_base": "אין בסיס בלוח",
    "missing_calendar": "אין לוח שיערוך מאומת",
    "calendar_out_of_range": "אין כיסוי לוח",
    "history_gap": "פער בימים · בסיס זמין אחרון",
    "missing_policy": "חסרה מדיניות",
    "overlap": "מדיניות חופפת",
    "invalid_limits": "גבולות לא תקינים",
    "missing_exposure": "חשיפה חסרה",
    "incomplete_snapshot": "שלמות דוח האחזקות לא אומתה",
    "unverified_identity": "זהות הנייר לא אומתה",
    "unavailable_base": "אין בסיס זמין להשוואה",
    "missing_position": "חסרה אחזקה להשוואה",
    "missing_price": "מחיר חסר",
    "missing_comparable_yield": "אין תשואה להשוואה",
    "missing_comparable_spread": "אין מרווח להשוואה",
    "missing_history": "חסר רצף מחזורים",
    "missing_current": "מחזור חסר",
    "missing_input": "חסר נתון",
    "zero_denominator": "מכנה אפס",
    "unknown_market": "שוק לא מזוהה",
    "zero_baseline": "ממוצע אפס",
    "rating:missing": "דירוג חסר",
    "rating:Unrated": "לא מדורג",
    "rating:UNRATED": "לא מדורג",
    "link:none": "ללא הצמדה",
    "link:CPI": "צמוד מדד",
    "link:missing": "הצמדה חסרה",
    "all": "כל אג״ח",
    "Bonds": "קונצרני",
    "Government": "ממשלתי",
    "outside_calendar": "מחוץ ללוח המסחר",
    "negative_current": "מחזור שלילי",
    "negative_history": "מחזור היסטורי שלילי",
    "missing_units": "יחידות חסרות",
    "unverified_units": "יחידות לא מאומתות",
    "inconsistent_units": "יחידות סותרות",
    "ambiguous_units": "יחידות לא חד משמעיות",
}


def business(code):
    if not code:
        return ""
    if code.startswith(("rating:", "link:")):
        return TERMS.get(code, code.split(":", 1)[1])
    return TERMS.get(code, "נדרשת בדיקת מקור")


def cards(items):
    html(
        f'<div class="cards" style="--cols:{len(items)}">'
        + "".join(
            f'<div class="{c}"><span>{label}</span><strong>{value}</strong><small>{note}</small></div>'
            for label, value, note, c in items
        )
        + "</div>"
    )


def cover_card(n, total):
    return (
        "כיסוי שוק",
        ltr(coverage(n, total).split()[-1].strip("()")) if total else "לא זמין",
        ltr(f"{n}/{total}") + " אחזקות מותאמות",
        "warn" if n != total else "",
    )


def pct(x):
    return format(x.normalize(), "f") + "%"


def bar(value, scale, price=False):
    if value is None:
        return "חסר"
    with localcontext(context()):
        size = abs(value) * 50 / (scale or D(1))
        start = D(50) - size if value < 0 else D(50)
        tone = ("loss" if value < 0 else "gain") if price else "asset"
        return f'<div class="axis" dir="ltr" title="{value}"><i class="{tone}" style="left:{pct(start)};width:{pct(size)}"></i></div>'


def policy(x):
    v, lo, hi = (x[k] for k in ("value", "minimum", "maximum"))
    if x["status"] == "UNAVAILABLE":
        return '<span class="warn">חסום</span>'
    with localcontext(context()):
        span = max(hi - lo, abs(v - lo), abs(v - hi)) or D(1)
        origin = min(lo, v) - span / 8
        extent = max(hi, v) + span / 8 - origin
        a, b, p = [(z - origin) * 100 / extent for z in (lo, hi, v)]
        return f'<div class="range {x["status"]}" dir="ltr" title="{lo} ≤ x ≤ {hi} | x = {v}"><i style="left:{pct(a)};width:{pct(b - a)}"></i><b class="marker" style="left:{pct(p)}"></b></div>'


def composition(sides):
    entries = []
    for side, data in sides.items():
        for title, v in [
            ("מניות", data["equities"]["weight"]),
            ("אג״ח", data["bonds"].get("all", {}).get("weight")),
        ]:
            if v is not None:
                entries.append(
                    (title + (" · שורט" if side == "SHORT" else " · לונג"), v)
                )
    if not entries:
        return "אין משקלים מסווגים"
    with localcontext(context()):
        total = sum(v for _, v in entries)
        scale = max(abs(v) for _, v in entries)
        lines = "".join(
            f'<div class="segment"><span>{label}</span>{bar(v, scale)}{number(v, "%")}</div>'
            for label, v in entries
        )
        return (
            '<section class="panel"><h4>משקל אחזקות מסווגות · ציר אפס במרכז</h4>'
            + lines
            + f'<div class="foot">סכום מוצג {number(total, "%")}　 פער מול 100% {number(total - 100, "", True)} נ״א · ללא נרמול או ייחוס למזומן</div></section>'
        )


def overview(r, a, names):
    fields = [(f, k, x) for f, xs in r["exposures"].items() for k, x in xs.items()]
    rank = {"ABOVE": 0, "BELOW": 0, "AT_LIMIT": 1, "UNAVAILABLE": 2, "INSIDE": 3}
    fields.sort(key=lambda t: rank[t[2]["status"]])
    breaches = sum(x["breach"] is True for _, _, x in fields)
    touches = sum(x["status"] == "AT_LIMIT" for _, _, x in fields)
    cards(
        [
            ("חריגות בפועל", breaches, "עדיפות גבוהה", "critical" if breaches else ""),
            ("בדיוק בגבול", touches, "ללא התראת חריגה", "down" if touches else ""),
            (
                "התראות יומיות",
                len(a["events"]),
                str(len(r["market"])) + " ניירות ייחודיים",
                "blue",
            ),
            cover_card(*map(sum, zip(*r["coverage"].values()))),
        ]
    )
    exposure_table(fields)
    left, right = st.columns(2)
    with left:
        events(a, names, compact=True)
    with right:
        movers(r, a, names)


def exposure_table(fields):
    rows = []
    for f, k, x in fields:
        c = "down" if x["severity"] == "RED" else "warn" if x["reason"] else ""
        status = STATE[x["status"]]
        if x["reason"]:
            status += " · " + {
                "unverified_source_and_definition": "מקור והגדרה לא אומתו"
            }.get(x["reason"], e(business(x["reason"])))
        rows.append(
            [
                ltr(f),
                LABELS[k],
                f'<b class="{c}">' + number(x["value"], "%") + "</b>",
                number(x["minimum"], "%"),
                policy(x),
                number(x["maximum"], "%"),
                *[number(x[j], "", True) for j in ("min_distance", "max_distance")],
                f'<b class="{c}">{status}</b>',
            ]
        )
    table(
        "חשיפות מול מדיניות　 ·　 מרחק בנקודות אחוז",
        "קרן|חשיפה|בפועל|מינימום|מיקום בטווח|מקסימום|ממינימום|למקסימום|מצב",
        rows,
    )
    with st.expander("מקורות וערכים מדויקים · מט״ח חופף · מניות כוללות נגזרים"):
        table(
            "חשיפות",
            "קרן|מקור|בפועל|ממינימום|למקסימום",
            [
                [
                    ltr(f),
                    e(x.get("source")),
                    *[
                        number(x[j], exact=True)
                        for j in ("value", "min_distance", "max_distance")
                    ],
                ]
                for f, k, x in fields
            ],
        )


def movers(r, a, names):
    scale = max(
        (x["price"].copy_abs() for x in r["market"].values() if x["price"] is not None),
        default=D(1),
    )
    rows = []
    for k, groups in r["movers"].items():
        for side, ids in groups.items():
            for s in ids:
                m = r["market"][s]
                rows.append(
                    [
                        LABELS[k] + (" ↑" if side == "gainers" else " ↓"),
                        security(s, names),
                        bar(m["price"], scale, True),
                        number(m["price"], "%", True, price=True),
                        owners(m["funds"]),
                    ]
                )
    table(
        "תנועות שוק · עולות ויורדות",
        "סוג|נייר|סביב אפס|יומי מדווח|משקל בקרנות"
        if "stamp" in r
        else "סוג|נייר|סביב אפס|יומי|משקל בקרנות",
        rows,
        "אין תנועות זמינות",
    )
    if "stamp" in r:
        return
    with st.expander("מחזור, תשואה ומרווח · כל הניירות"):
        hits = {x.get("security") for x in a["events"] if "turnover" in x["reasons"]}
        table(
            "שינוי יומי",
            "נייר|יחס מחזור|תשואה נ״ב|מרווח נ״ב",
            [
                [
                    security(s, names),
                    (
                        ltr(m["ratio"]["display"] + "×", "blue" if s in hits else "")
                        + (" חריג" if s in hits else "")
                    )
                    if m["ratio"]
                    else e(business(m["turnover_reason"])),
                    *[
                        number(m[j], "", True)
                        if m[j] is not None
                        else e(business(m[j.replace("_bp", "_reason")]))
                        for j in ("yield_bp", "spread_bp")
                    ],
                ]
                for s, m in r["market"].items()
            ],
        )


def owners(funds):
    return "<br>".join(ltr(f) + " " + number(w, "%") for f, w in funds.items())


def events(a, names, compact=False, priority="all", kind="all"):
    rows = []
    high_count = 0
    for ev in a["events"]:
        if priority not in ("all", ev["priority"]) or kind not in ("all", ev["type"]):
            continue
        high = ev["priority"] == "HIGH"
        high_count += int(high)
        details = []
        for k, v in ev["reasons"].items():
            u = v["unit"]
            unit = {
                "bp": " bp",
                "pp": " pp",
                "%": "%",
                "ratio": "×",
                "quantity_delta": " qty",
            }[u]
            value = v["value"]["display"] if u == "ratio" else v["value"]
            rendered = number(
                value,
                unit,
                not high and u != "ratio",
                u == "quantity_delta",
                price=k == "price",
            )
            if high:
                rendered = f'<b class="down">{rendered}</b>'
            line = LABELS[k] + " " + rendered
            if not compact:
                line += (
                    " · תקרה "
                    if v.get("side") == "ABOVE"
                    else " · מינימום "
                    if high
                    else " · סף "
                ) + (
                    ltr(str(v["threshold"]) + unit)
                    if u != "quantity_delta"
                    else "כל שינוי מאומת מסוג זה"
                )
                if "distance" in v:
                    line += " · מרחק " + number(v["distance"], "", True, True) + " נ״א"
                if u == "ratio":
                    line += " · היום / ממוצע 20 בש״ח " + ltr(
                        f"{v['current']} / {v['average20']}"
                    )
                else:
                    line += " · מדויק " + ltr(value)
            details.append(line)
        obj = {"holding": "אחזקה", "market": "שוק", "exposure": "חשיפה"}[ev["type"]]
        if "security" in ev:
            obj += " " + security(ev["security"], names)
        funds = owners(ev["funds"]) if "funds" in ev else ltr(ev["fund"])
        if "weight" in ev:
            funds += " " + number(ev["weight"], "%")
        rows.append(
            [
                '<b class="down">גבוהה</b>' if high else "רגילה",
                obj,
                "<br>".join(details),
                funds,
            ]
        )
    if not compact:
        total = len(rows)
        html(f'<span data-counts="{total}/{high_count}/{total - high_count}"></span>')
        cards(
            [
                ("סך ההתראות", total, "לאחר סינון", "blue"),
                (
                    "עדיפות גבוהה",
                    high_count,
                    "חריגות בפועל בלבד",
                    "critical" if high_count else "",
                ),
                ("עדיפות רגילה", total - high_count, "שוק ואחזקות", ""),
            ]
        )
        if total and not st.toggle("תצוגה טבלאית", value=total > 20):
            for i, (_, obj, details, funds) in enumerate(rows):
                if i < high_count:
                    html(
                        f'<div class="breach"><b>חריגה בפועל　{funds}</b>　{details}</div>'
                    )
                else:
                    html(
                        f'<details class="event" {"open" if i == high_count else ""}><summary>{obj}　 ·　{funds.replace("<br>", "　")}</summary><div>{details}</div></details>'
                    )
            return
    table(
        "התראות יומיות · " + str(len(rows)),
        "עדיפות|אירוע|סיבות|קרנות",
        rows,
        "אין התאמה לסינון"
        if a["events"]
        else "אין התראות בנתונים הזמינים · יש לבדוק כיסוי",
    )


def issuer_table(groups, fund):
    if groups is None:
        st.info("חשיפה למנפיק אינה זמינה בדוח זה. הדוח נשמר לפני הוספת חישוב המנפיקים.")
        return
    rows = []
    for group in groups.get(fund, []):
        name = (
            e(group["name"])
            if group["name"]
            else '<span class="warn">מנפיק לא מזוהה</span> · '
            + ltr(group["holdings"][0]["security"])
        )
        side = {"LONG": "לונג", "SHORT": "שורט", "UNKNOWN": "כמות חסרה"}[group["side"]]
        lines = []
        for h in group["holdings"]:
            lines.append(
                '<div class="series">'
                + ltr(h["security"])
                + " · <bdi>"
                + e(h["name"])
                + "</bdi><br>כמות "
                + number(h["quantity"], exact=True)
                + " · שווי ₪ "
                + number(h["value"], exact=True)
                + " · משקל "
                + number(h["weight"], "%", exact=True)
                + "</div>"
            )
        details = (
            '<details class="issuer"><summary>'
            + name
            + "</summary>"
            + "".join(lines)
            + "</details>"
        )
        value = group["value"]
        money = ltr(format(D(display(value)), ",.2f")) if value is not None else "חסר"
        rows.append(
            [
                details,
                side,
                ltr(group["count"]),
                money,
                number(group["weight"], "%"),
                bar(group["weight"], group["scale"]),
            ]
        )
    table(
        "חשיפה למנפיק · אג״ח קונצרניות · משקל אחזקות מהקרן",
        "מנפיק ופירוט סדרות|צד|סדרות|שווי ₪|משקל|סביב אפס",
        rows,
        "אין אחזקות שסווגו כאג״ח קונצרניות",
    )


def portfolio(
    r,
    base,
    b,
    names,
    issuer_groups,
    *,
    allocation_chart=None,
    history_issue="missing_position",
):
    from financial.history_view import classification, missing_reason, value_change

    rows = []
    for key in sorted(r["positions"].keys() | b["positions"].keys()):
        now = r["positions"].get(key, {})
        old = base["positions"].get(key, {}) if base else {}
        x = b["positions"].get(key, {})
        state = classification(now, old, history_issue is None)
        label = {
            "existing": "קיימת",
            "removed": "הוסרה",
            "new": "חדשה",
            "missing": "מידע חסר",
        }[state]
        if state == "missing":
            reason = missing_reason(now, old, history_issue)
            if not base:
                reason = b.get("reason") or "unavailable_base"
            label += " · " + e(business(reason))
        rows.append(
            [
                security((now or old)["security"], names),
                number(now.get("value")),
                number(value_change(now, old), "", True),
                number(old.get("quantity"), exact=True),
                number(now.get("quantity"), exact=True),
                number(x.get("quantity"), "", True, True),
                number(old.get("weight"), "%"),
                number(now.get("weight"), "%"),
                number(x.get("weight"), "", True),
                label,
                e(LABELS.get(x.get("event"), "—")),
            ]
        )

    def holdings():
        table(
            "אחזקות ושינויים · ללא הסקת עסקאות",
            "נייר|שווי ₪|Δ שווי ₪|כמות בסיס|כמות|Δ כמות|משקל בסיס|משקל|Δ נ״א|אחזקה|אירוע",
            rows,
        )

    for f, sides in r["analytics"].items():
        bank = allocation_chart is not None
        html(allocation_chart if bank else composition(sides))
        for side, data in sides.items():
            if (
                not data["bonds"]
                and not data["equities"]["holdings"]
                and not data["unclassified"]
            ):
                html(
                    f'<div class="muted">{"לונג" if side == "LONG" else "שורט"} · אין אחזקות</div>'
                )
                continue
            heading = "לונג" if side == "LONG" else "שורט"
            eq = data["equities"]
            g = data["bonds"].get("all", {})
            scope = (
                "ניתוח לפי גיליונות שוק בלבד" if bank else "אחזקות מחושבות מתוך הקרן"
            )
            unmatched = "ללא התאמת שוק" if bank else "ללא סיווג"
            html(
                f'<div class="strip">{heading} · {scope} · {business(data["status"])}'
                + (
                    f"　 {unmatched}　"
                    + ", ".join(security(s, names) for s in data["unclassified"])
                    if data["unclassified"]
                    else ""
                )
                + "</div>"
            )
            metrics = (
                []
                if bank
                else [
                    ("מניות", number(eq["weight"], "%"), "משקל אחזקות", ""),
                    ("אג״ח", number(g.get("weight"), "%"), "משקל אחזקות", ""),
                ]
            )
            for k, label, unit in [
                ("duration", "מח״מ", " שנים"),
                ("yield", "תשואה לפדיון", "%"),
                ("spread", "מרווח קונצרני", " נ״ב"),
            ]:
                m = g.get(k, {})
                metrics.append(
                    (
                        label + (" · מכוסה" if bank else ""),
                        number(m.get("display"), unit),
                        business(m.get("status", "UNAVAILABLE")),
                        "warn" if m.get("status") == "PARTIAL" else "",
                    )
                )
            cards([*metrics, cover_card(*r["coverage"][f])])
            left, right = st.columns([1.25, 1])
            with left:
                bonds, breakdown, summary = [], [], {}
                for group, g in data["bonds"].items():
                    old = (
                        base["analytics"]
                        .get(f, {})
                        .get(side, {})
                        .get("bonds", {})
                        .get(group, {})
                        if base and not bank
                        else {}
                    )
                    for key, title in [
                        ("duration", "מח״מ שנים"),
                        ("yield", "תשואה %"),
                        ("spread", "מרווח נ״ב"),
                    ]:
                        if key not in g:
                            continue
                        m = g[key]
                        prior = old.get(key, {})
                        with localcontext(context()):
                            delta = (
                                ratio(
                                    m["numerator"] * prior["denominator"]
                                    - prior["numerator"] * m["denominator"],
                                    m["denominator"] * prior["denominator"],
                                )
                                if m["display"] and prior.get("display")
                                else None
                            )
                        if ":" not in group:
                            cell = summary.setdefault(
                                group, [e(business(group)), number(g["weight"], "%")]
                            )
                            cell.append(
                                ltr(m["display"])
                                + "<br>"
                                + (
                                    number(delta["display"], "", True)
                                    if delta
                                    else "חסר"
                                )
                                + "<br>"
                                + ltr(
                                    coverage(m["included"], m["candidates"]),
                                    "warn" if m["status"] != "VALID" else "muted",
                                )
                            )
                        target = breakdown if ":" in group else bonds
                        target.append(
                            [
                                e(business(group)) + "<br>" + number(g["weight"], "%"),
                                title,
                                ltr(prior.get("display")),
                                ltr(m["display"]),
                                number(delta["display"], "", True) if delta else "חסר",
                                ltr(f"{m['covered']}/{m['total']} ₪")
                                + " "
                                + ltr(
                                    m["coverage_pct"] + "%"
                                    if m["coverage_pct"]
                                    else "לא זמין"
                                )
                                + "<br>"
                                + ltr(coverage(m["included"], m["candidates"]))
                                + "<br>"
                                + e(business(m["status"]))
                                + " "
                                + e(business(m["reason"])),
                            ]
                        )
                table(
                    "אג״ח · מדד, שינוי וכיסוי ניירות",
                    "קבוצה|משקל|מח״מ שנים|תשואה %|מרווח נ״ב",
                    [
                        row if len(row) == 5 else [*row, "לא חל"]
                        for row in summary.values()
                    ],
                )
                with st.expander("בסיס ההשוואה וכיסוי כספי"):
                    table(
                        "אג״ח · משקל מהקרן וכיסוי",
                        "קבוצה|מדד|בסיס|היום|שינוי|שווי וספירה",
                        bonds,
                    )
                with st.expander("דירוג והצמדה"):
                    table("פירוט אג״ח", "קבוצה|מדד|בסיס|היום|שינוי|כיסוי", breakdown)
            with right:
                eq = data["equities"]
                if side == "LONG":
                    cards(
                        [
                            (
                                title,
                                number(eq[k]["weight"], "%"),
                                business(eq[k]["status"]),
                                "",
                            )
                            for k, title in [("top5", "Top 5"), ("top10", "Top 10")]
                        ]
                    )
                table(
                    "מניות · חלוקה גאוגרפית אינה זמינה",
                    "נייר|משקל|סקטור|P/E|P/B",
                    [
                        [
                            security(s, names),
                            number(h["weight"], "%"),
                            e(h["sector"]),
                            number(h["pe"]),
                            number(h["pb"]),
                        ]
                        for s, h in eq["holdings"].items()
                    ],
                )
                changes = b.get("sector_change", {}).get(f, {}).get(side, {})
                table(
                    "סקטורים",
                    "סקטור|סביב אפס|משקל|Δ נ״א",
                    [
                        [
                            e(k),
                            bar(v, max(z.copy_abs() for z in eq["sectors"].values())),
                            number(v, "%"),
                            number(changes.get(k), "", True),
                        ]
                        for k, v in eq["sectors"].items()
                    ],
                )
        issuer_table(issuer_groups, f)
    holdings()
    with st.expander("ערכים מדויקים · לפני עיגול"):
        import json

        st.json(
            json.dumps(
                {
                    "current": r["analytics"],
                    "issuers": {
                        fund: issuer_groups.get(fund, []) for fund in r["analytics"]
                    }
                    if issuer_groups is not None
                    else None,
                    "base": {f: base["analytics"].get(f) for f in r["analytics"]}
                    if base
                    else None,
                    "positions": r["positions"],
                    "comparison": b,
                },
                default=str,
                ensure_ascii=False,
            )
        )
