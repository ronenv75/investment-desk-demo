"""Presentation for verified dashboard reports."""

from decimal import Decimal as D
from html import escape

import streamlit as st

from financial.metrics import display, ratio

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
