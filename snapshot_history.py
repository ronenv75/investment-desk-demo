"""Descriptive deltas on a pinned valuation.view timeline. Never an alert input."""

from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal, localcontext

from financial.metrics import context

# Israeli working week. It starts on Sunday (Python weekday 6).
SUNDAY = 6
PERIODS = {
    "daily": "שיערוך קודם זמין",
    "verified": "יום שיערוך קודם מאומת",
    "weekly": "שבוע מתגלגל",
    "wtd": "מתחילת השבוע",
    "month": "חודש מתגלגל",
    "mtd": "מתחילת החודש · MTD",
    "ytd": "מתחילת השנה · YTD",
    "year": "שנה מתגלגלת",
    "selected": "תאריך נבחר",
}


def _target(day, period, selected, verified, week_start=SUNDAY):
    if period in ("selected", "verified"):
        value = selected if period == "selected" else verified
        return date.fromisoformat(str(value)) if value else None
    if period == "wtd":
        if type(week_start) is int and 0 <= week_start <= 6:
            return day - timedelta(days=(day.weekday() - week_start) % 7)
        return None
    if period in ("year", "month"):
        y, m = divmod(
            day.year * 12 + day.month - 1 - (12 if period == "year" else 1), 12
        )
        return date(y, m + 1, min(day.day, monthrange(y, m + 1)[1]))
    return {
        "daily": day - timedelta(days=1),
        "weekly": day - timedelta(days=7),
        "mtd": day.replace(day=1),
        "ytd": day.replace(month=1, day=1),
    }.get(period)


def _eligible(snapshot, d, funds):
    return all(
        snapshot.get("fund_dates", {}).get(f) == d
        and not snapshot.get("reconciliation", {}).get(f, {}).get("blocked")
        for f in funds
    )


def _number(x):
    return Decimal(x) if x is not None else None


def _delta(current, base):
    return current - base if current is not None and base is not None else None


def _positions(snapshot, funds):
    return {
        (h["Fund ID"], h["Security ID"]): h
        for h in snapshot.get("holdings", {}).values()
        if h["Fund ID"] in funds
    }


def _holdings(old, new, funds):
    before, after = _positions(old, funds), _positions(new, funds)
    for key in sorted(before.keys() | after.keys()):
        a, b = before.get(key), after.get(key)
        h = b or a
        row = {
            "fund": key[0],
            "id": key[1],
            "name": h.get("Security Name"),
            "code": h.get("asset_code"),
        }
        for k, field in (
            ("qty", "Quantity"),
            ("value", "Market Value in ILS"),
            ("weight", "Weight in Total Fund"),
            ("price", "Price"),
        ):
            x = (
                _number(a.get(field))
                if a
                else Decimal(0)
                if old and k != "price"
                else None
            )
            y = _number(b.get(field)) if b else Decimal(0) if k != "price" else None
            row[k + "0"] = x
            row[k] = y
            if k != "price":
                row["d" + k] = _delta(y, x)
        row["status"] = (
            "ללא בסיס"
            if not old
            else "חדשה"
            if not a
            else "נגרעה"
            if not b
            else "שינוי סיווג"
            if a.get("asset_code") != b.get("asset_code")
            else "חסר נתון"
            if row["dqty"] is None
            else "עלייה"
            if row["dqty"] > 0
            else "ירידה"
            if row["dqty"] < 0
            else "ללא שינוי בכמות"
        )
        yield row


def _metric(fund, code, x, y):
    a, b = _number(x), _number(y)
    return {"fund": fund, "code": code, "base": a, "current": b, "delta": _delta(b, a)}


def compare(data, day, funds, period, selected=None, verified=None, week_start=SUNDAY):
    """Use report valuation dates, restricting all-fund results to complete snapshots."""
    funds = sorted(set(funds))
    end = date.fromisoformat(day)
    target = _target(end, period, selected, verified, week_start)
    result = {
        "target": target.isoformat() if target else None,
        "base": None,
        "gap": None,
        "reason": None,
        "rows": [],
        "exposures": [],
        "allocation": [],
    }
    new = data[day]
    if not funds or not _eligible(new, day, funds):
        result["reason"] = "אין שיערוך אחיד ומאומת לקרנות שנבחרו"
        return result
    base = None
    if not target:
        result["reason"] = {
            "wtd": "אין הגדרה מאושרת לתחילת השבוע",
            "verified": "אין יום שיערוך קודם מאומת",
        }.get(period, "חסר תאריך יעד")
    elif target > end or period == "verified" and target == end:
        result["reason"] = "יעד מחוץ לתקופה"
    else:
        base = max(
            (
                d
                for d, s in data.items()
                if (d < result["target"] if period == "wtd" else d <= result["target"])
                and (period != "verified" or d == result["target"])
                and _eligible(s, d, funds)
            ),
            default=None,
        )
        if not base:
            result["reason"] = "אין דוח בסיס מתאים לכל הקרנות שנבחרו"
        else:
            result.update(base=base, gap=(target - date.fromisoformat(base)).days)
    old = data[base] if base else {}
    with localcontext(context()):
        result["rows"] = list(_holdings(old, new, funds))
        for f in funds:
            for c in ("319", "320", "326"):
                result["exposures"].append(
                    _metric(
                        f,
                        c,
                        *(
                            s.get("reported", {}).get(f, {}).get(c, {}).get("K")
                            for s in (old, new)
                        ),
                    )
                )
            a, b = (
                s.get("reconciliation", {}).get(f, {}).get("allocation", {})
                for s in (old, new)
            )
            for c in sorted(a.keys() | b.keys()):
                result["allocation"].append(
                    _metric(
                        f,
                        c,
                        a[c].get("control") if c in a else 0 if a else None,
                        b[c].get("control") if c in b else 0 if b else None,
                    )
                )
    return result
