"""Business view helpers. Pure Decimal functions, no storage and no Streamlit.

Thresholds are applied to exact values. Display rounding never decides a status.
"""

from decimal import Decimal as D
from decimal import localcontext
from functools import wraps

from financial.metrics import context


def financial_context(fn):
    @wraps(fn)
    def calculate(*args, **kwargs):
        with localcontext(context()):
            return fn(*args, **kwargs)

    return calculate


ORDER = ("equity", "fx", "bond")
TITLES = {"equity": "חשיפה למניות", "fx": "חשיפה למט״ח", "bond": "חשיפה לאג״ח חיובי"}
# Red · actual breach. Amber · exactly at a limit. Green · verified inside.
# Neutral · not evaluated. Never green for a missing value.
LEVEL = {
    "ABOVE": "RED",
    "BELOW": "RED",
    "AT_LIMIT": "AMBER",
    "INSIDE": "GREEN",
}
LABEL = {
    "ABOVE": "חריגה מעל המקסימום",
    "BELOW": "חריגה מתחת למינימום",
    "AT_LIMIT": "בדיוק בגבול",
    "INSIDE": "בתוך המדיניות",
}
EQUITY_CODE = "001"


@financial_context
def concentration(holdings, nav):
    """Top 5 and Top 10 direct equity positions, in percent of the fund NAV.

    Only long equity rows count (asset code 001, positive quantity). Rows of one
    security are summed. The denominator is the fund NAV and is never the equity
    total. A missing or non-positive NAV gives no figure rather than zero.
    """
    nav = D(nav)
    if not nav.is_finite() or nav <= 0:
        return None, None
    value = {}
    for h in holdings:
        if h.get("asset_code") != EQUITY_CODE or D(h["Quantity"]) <= 0:
            continue
        key = h["Security ID"]
        value[key] = value.get(key, D(0)) + D(h["Market Value in ILS"])
    ranked = sorted(value.values(), reverse=True)
    return tuple(sum(ranked[:n], D(0)) * 100 / nav for n in (5, 10))


@financial_context
def gap(row):
    """Positive breach magnitude in percentage points. Zero when not in breach."""
    value, status = row.get("value"), row.get("status")
    if status == "ABOVE":
        return value - row["maximum"]
    if status == "BELOW":
        return row["minimum"] - value
    return D(0) if status in ("AT_LIMIT", "INSIDE") else None


def policy_rows(funds):
    """Flat policy rows for {fund: {equity|fx|bond: exposure}} in a stable order."""
    rows = []
    for fund in sorted(funds):
        for key in ORDER:
            row = funds[fund].get(key)
            if row is None:
                continue
            status = row.get("status", "UNAVAILABLE")
            rows.append(
                {
                    "fund": fund,
                    "key": key,
                    "title": TITLES[key],
                    "value": row.get("value"),
                    "minimum": row.get("minimum"),
                    "maximum": row.get("maximum"),
                    "status": status,
                    "level": LEVEL.get(status, "NEUTRAL"),
                    "label": LABEL.get(status, "לא נבדק"),
                    "gap": gap(row),
                }
            )
    return rows


def summary(rows):
    """KPI counts. Not-evaluated rows are counted apart and are never compliant."""
    out = {"breaches": 0, "boundaries": 0, "compliant": 0, "unavailable": 0}
    for r in rows:
        out[
            {"RED": "breaches", "AMBER": "boundaries", "GREEN": "compliant"}.get(
                r["level"], "unavailable"
            )
        ] += 1
    return out
