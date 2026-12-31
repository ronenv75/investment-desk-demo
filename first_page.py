"""The first page: six answers about the selected fund, from data already verified.

The functions above `render` are pure. They add nothing to the financial rules: values
are the bank's, market changes come from morning.overview, thresholds from its events.
A missing value stays missing and is never shown as zero.
"""

from datetime import date, timedelta
from decimal import Decimal as D

import morning
from financial import calendar as cal

GROUPS = (
    ("equity", "מניות", ("001",)),
    ("bond", "אג״ח", ("009", "010", "012", "013")),
    ("etf", "קרנות סל", ("051",)),
)
FIELD_WORDS = {
    "Government Spread": "מרווח ממשלתי",
    "Gross Holding Yield": "תשואה",
    "Gross Duration": "מח״מ",
    "Last Price": "מחיר",
    "Basis Price": "מחיר בסיס",
}
EXCEPTION_NAMES = {"price": "מחיר", "yield": "תשואה", "spread": "מרווח"}


def composition(s, fund):
    """Count, shekels and share of NAV per asset group. Cash is what NAV leaves."""
    nav = s["reconciliation"][fund].get("nav")
    nav = None if nav is None else D(nav)
    held = [
        h
        for h in s["holdings"].values()
        if h["Fund ID"] == fund and D(h["Quantity"]) != 0
    ]
    out = {"nav": nav}
    known = set()
    for key, _, codes in (*GROUPS, ("other", "", None)):
        if codes:
            part = [h for h in held if h.get("asset_code") in codes]
            known.update(codes)
        else:
            part = [h for h in held if h.get("asset_code") not in known]
        values = [h.get("Market Value in ILS") for h in part]
        value = None if any(v is None for v in values) else sum(map(D, values), D(0))
        out[key] = {
            "count": len(part),
            "value": value,
            "percent": value * 100 / nav if value is not None and nav else None,
        }
    values = [out[k]["value"] for k in ("equity", "bond", "etf", "other")]
    out["rest"] = None if nav is None or None in values else nav - sum(values, D(0))
    return out


def market_exceptions(market, funds):
    """Market moves that crossed an approved threshold, for the funds in scope."""
    out = []
    for ev in market.get("events", []):
        row = market["rows"].get(ev["security"], {})
        owners = sorted(set(row.get("funds", {})) & set(funds))
        if not owners:
            continue
        hits = {
            k: (v["value"], v["unit"], v["threshold"])
            for k, v in ev["reasons"].items()
            if k in EXCEPTION_NAMES
        }
        if hits:
            out.append(
                {
                    "security": ev["security"],
                    "name": row.get("name", ev["security"]),
                    "funds": owners,
                    "hits": hits,
                }
            )
    return out


def expected_date(today):
    """The valuation date a file received today should carry. None when unknown."""
    d = today
    for _ in range(14):
        d -= timedelta(days=1)
        try:
            if cal.trading(d.isoformat()):
                return d.isoformat()
        except ValueError:
            return None
    return None


def _field(note):
    """A missing-field note in the page's words, not the Terminal field name."""
    for field, name in morning.NAMES.items():
        note = note.replace(field, FIELD_WORDS.get(name, name))
    return note


def reliability(ctx, today):
    """Data dates and everything that is missing or old, in plain sentences."""
    s, market, funds = ctx["s"], ctx["market"], ctx["funds"]
    expected = expected_date(today)
    dates = {f: s.get("fund_dates", {}).get(f) for f in funds}
    old, gaps = [], []
    stale = sorted({d for d in dates.values() if d and expected and d < expected})
    if not expected:
        gaps.append("היום מחוץ ללוח המסחר: אי אפשר לדעת אם הנתונים עדכניים")
    if stale:
        old.append(f"נתוני האחזקות ישנים: שיערוך {', '.join(stale)}, מצופה {expected}")
    if any(d is None for d in dates.values()):
        gaps.append("חסר תאריך שיערוך לחלק מהקרנות")
    if market["state"] != "ok":
        gaps.append("אין נתוני שוק לדוח: " + market.get("reason", "לא זמין"))
    else:
        if line := stale_market(ctx):
            old.append(line)
        if not market["prior"]:
            gaps.append("אין יום שוק קודם להשוואה")
        for r in market["rows"].values():
            if not set(r.get("funds", {})) & set(funds):
                continue
            # Every note says why something was not computed. None is filtered out.
            absent = [_field(m) for m in r["missing"]]
            if absent:
                gaps.append(f"{r['name']}: {' · '.join(absent)}")
    for f in funds:
        state = s["reconciliation"][f]
        if state.get("blocked") or state.get("nav_status") != "ok":
            gaps.append(f"התאמת NAV אינה תקינה בקרן {f}")
    base = ctx["cmp"].get("base")
    if not base:
        gaps.append("אין דוח קודם להשוואת אחזקות")
    else:
        previous = expected_date(date.fromisoformat(ctx["day"]))
        if previous and base < previous:
            old.append(f"חסר הדוח של {previous}; ההשוואה היא מול {base}")
    return {"dates": dates, "expected": expected, "old": old, "gaps": gaps}


# ---------------------------------------------------------------------- screen


def stale_market(ctx):
    """One sentence when the market figures belong to another day than the holdings."""
    market = ctx["market"]
    if market["state"] != "ok" or market["day"] == ctx["day"]:
        return None
    return f"נתוני השוק מיום {market['day']} ואינם מיום הדוח {ctx['day']}"


def unchecked(ctx):
    """Every threshold that could not be tested. "No exceptions" needs this empty."""
    out, market, funds = [], ctx["market"], ctx["funds"]
    if ctx["policy"]["status"] != "ok":
        out.append("מגבלות מדיניות")
    for key, title in (("breach", "מגבלות מדיניות"), ("holding", "שינוי משקל")):
        done, note = ctx["evaluated"].get(key, (False, None))
        if (not done or note) and title not in out:
            out.append(title + (f" ({note})" if note else ""))
    if market["state"] != "ok":
        out.append("ספי שוק (אין נתוני שוק)")
        return out
    if stale_market(ctx):
        out.append("ספי שוק ליום הדוח")
    if not market["prior"]:
        out.append("ספי שוק (אין יום שוק קודם)")
        return out
    absent = {}
    for h in ctx["s"]["holdings"].values():
        sid = h["Security ID"]
        if h["Fund ID"] not in funds or h.get("classification") != "Securities":
            continue
        row = market["rows"].get(sid)
        fields = ["price"]
        if row and row["kind"] == "bond":
            fields.append("yield_bp")
            if row["source"] == "Bonds":
                fields.append("spread_bp")
        if row is None or any(row.get(k) is None for k in fields):
            absent[sid] = h.get("Security Name") or sid
    if absent:
        out.append("ספי שוק ל־" + ", ".join(absent.values()))
    return out
