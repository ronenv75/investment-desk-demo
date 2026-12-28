"""The first page: six answers about the selected fund, from data already verified.

The functions above `render` are pure. They add nothing to the financial rules: values
are the bank's, market changes come from morning.overview, thresholds from its events.
A missing value stays missing and is never shown as zero.
"""

from datetime import date, timedelta
from decimal import Decimal as D

import streamlit as st

import morning
from desk import e, html, ltr, table
from financial import calendar as cal
from financial.issuers import aggregate
from financial.metrics import display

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
        value = (
            None if any(v is None for v in values) else sum(map(D, values), D(0))
        )
        out[key] = {
            "count": len(part),
            "value": value,
            "percent": value * 100 / nav if value is not None and nav else None,
        }
    values = [out[k]["value"] for k in ("equity", "bond", "etf", "other")]
    out["rest"] = None if nav is None or None in values else nav - sum(values, D(0))
    return out


def movers(rows):
    """Securities that moved up and down, each sorted from the largest move."""
    moved = [(k, r) for k, r in rows.items() if r["price"] is not None and r["price"]]
    moved.sort(key=lambda x: (-abs(x[1]["price"]), x[0]))
    return (
        [x for x in moved if x[1]["price"] > 0],
        [x for x in moved if x[1]["price"] < 0],
    )


def spreads(market):
    """Corporate bonds: current spread and its change in bp, largest change first."""
    flagged = {
        ev["security"] for ev in market.get("events", []) if "spread" in ev["reasons"]
    }
    out = []
    for sid, r in market["rows"].items():
        if r["source"] != "Bonds":
            continue
        now = r["values"].get("InterpolatedCorporationDiff")
        out.append(
            {
                "security": sid,
                "name": r["name"],
                "current": None if now is None else D(now) * 100,
                "change": r["spread_bp"],
                "exception": sid in flagged,
            }
        )
    out.sort(
        key=lambda x: (
            x["change"] is None,
            -abs(x["change"] or 0),
            x["security"],
        )
    )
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
        old.append(
            f"נתוני האחזקות ישנים: שיערוך {', '.join(stale)}, מצופה {expected}"
        )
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


def _amount(x):
    return "חסר" if x is None else format(x.quantize(D("0.01")), ",f")


def _pct(x, sign=False):
    if x is None:
        return "חסר"
    return ("+" if sign and x > 0 else "") + f"{display(x)}%"


def _bp(x, sign=True):
    if x is None:
        return "חסר"
    text = format(x.normalize(), "f")
    return ("+" if sign and x > 0 else "") + text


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


def _exceptions(ctx, items):
    st.subheader("חריגים")
    name = ctx["label"]
    names = {
        h["Security ID"]: h.get("Security Name") or h["Security ID"]
        for h in ctx["s"]["holdings"].values()
    }
    rows = []
    for x in items:
        if x["category"] not in ("breach", "boundary", "holding"):
            continue
        subject, source = x["subject"], x["source"]
        if x["category"] == "holding":
            moved = D(x["actual"])
            sign = "+" if moved > 0 else ""
            what = f"שינוי משקל {sign}{display(moved)} נק׳ אחוז"
            subject = names.get(subject, subject)
            source = f"אחזקות מול {source}"
        else:
            what = f"{x['text']}: {_pct(D(x['actual']))} (גבול {_pct(D(x['limit']))})"
        rows.append(
            [
                e(name(x["fund"])),
                e(subject),
                e(what),
                e(source),
            ]
        )
    for x in market_exceptions(ctx["market"], ctx["funds"]):
        parts = []
        for key, (value, unit, limit) in x["hits"].items():
            shown = _pct(value, True) if unit == "%" else _bp(value) + " bp"
            suffix = "%" if unit == "%" else " bp"
            parts.append(f"{EXCEPTION_NAMES[key]} {shown} (סף {limit}{suffix})")
        rows.append(
            [
                e(", ".join(name(f) for f in x["funds"])),
                e(x["name"]),
                e(" · ".join(parts)),
                e(f"Terminal {ctx['market']['day']}"),
            ]
        )
    if line := stale_market(ctx):
        st.warning(line)
    skipped = unchecked(ctx)
    if skipped:
        st.warning("לא נבדק: " + " · ".join(skipped))
    if rows:
        table(f"מה עבר סף ({len(rows)})", "קרן|נושא|מה קרה|מקור", rows)
    elif not skipped:
        st.success(f"אין חריגים בקרנות שנבחרו · נתונים ליום {ctx['day']}")


def _composition(ctx):
    st.subheader("הרכב")
    rows = []
    found = {f: composition(ctx["s"], f) for f in ctx["funds"]}
    # Codes outside the three groups get their own column whenever one is held.
    groups = [(k, title) for k, title, _ in GROUPS]
    if any(c["other"]["count"] for c in found.values()):
        groups.append(("other", "ניירות אחרים"))
    for f, c in found.items():
        cells = [e(ctx["label"](f)), ltr(_amount(c["nav"]))]
        for key, _ in groups:
            g = c[key]
            cells.append(
                ltr(f"{g['count']}")
                + " · "
                + ltr(_amount(g["value"]))
                + " · "
                + ltr(_pct(g["percent"]))
            )
        rest = c["rest"]
        cells.append(
            ltr(_amount(rest))
            + " · "
            + ltr(_pct(rest * 100 / c["nav"] if rest is not None and c["nav"] else None))
        )
        rows.append(cells)
    table(
        "שווי והרכב · מספר ניירות · ₪ · אחוז מהקרן",
        "|".join(
            ["קרן", "שווי הקרן ₪"]
            + [title for _, title in groups]
            + ["מזומן וסעיפים אחרים"]
        ),
        rows,
    )


def _move_rows(ctx, part):
    kinds = {"equity": "מניה", "bond": "אג״ח", None: "קרן סל"}
    return [
        [e(r["name"]), kinds[r["kind"]], ltr(_pct(r["price"], True))] for _, r in part
    ]


def _holding_changes(ctx):
    """New, sold and re-sized securities: the existing daily comparison."""
    cmp = ctx["cmp"]
    words = {"חדשה": "חדש", "נגרעה": "נמכר", "עלייה": "כמות עלתה", "ירידה": "כמות ירדה"}
    changed = [r for r in cmp["rows"] if r["status"] in words]
    if changed:
        # One security held by several funds is named once.
        unique = dict.fromkeys(f"{r['name']} ({words[r['status']]})" for r in changed)
        st.caption("שינויים בהרכב: " + " · ".join(unique))


def _movers(ctx):
    market = ctx["market"]
    st.subheader("אתמול: מה עלה ומה ירד")
    # The heading says "yesterday"; the line below corrects it when it is not.
    _holding_changes(ctx)
    if market["state"] != "ok":
        st.warning("לא זמין · " + market.get("reason", ""))
        return
    if line := stale_market(ctx):
        st.warning(line)
    st.caption(
        f"שינוי מחיר · {market['day']} מול {market['prior'] or 'ללא בסיס'} · מהגדול לקטן"
    )
    up, down = movers(market["rows"])
    left, right = st.columns(2)
    for column, title, part in ((left, "עלו", up), (right, "ירדו", down)):
        with column:
            table(
                f"{title} ({len(part)})",
                "נייר|סוג|שינוי",
                _move_rows(ctx, part),
                empty="אין",
            )
    flat = sum(1 for r in market["rows"].values() if r["price"] == 0)
    absent = [r["name"] for r in market["rows"].values() if r["price"] is None]
    st.caption(
        f"ללא שינוי {flat} · ללא נתון {len(absent)}"
        + (f": {', '.join(absent)}" if absent else "")
    )


def _spreads(ctx):
    market = ctx["market"]
    st.subheader("מרווחי אג״ח קונצרני")
    if market["state"] != "ok":
        st.warning("לא זמין · " + market.get("reason", ""))
        return
    if line := stale_market(ctx):
        st.warning(line)
    st.caption(
        f"{market['day']} מול {market['prior'] or 'ללא בסיס'} · נקודות בסיס · חריג לפי הסף המאושר"
    )
    table(
        "מרווח ממשלתי",
        "נייר|מרווח (bp)|שינוי (bp)|מצב",
        [
            [
                e(x["name"]),
                ltr(_bp(x["current"], sign=False)),
                ltr(_bp(x["change"])),
                '<span class="chip RED">חריג</span>' if x["exception"] else "",
            ]
            for x in spreads(market)
        ],
        empty="אין אג״ח קונצרני בקרנות שנבחרו",
    )


def _series(n):
    return "סדרה אחת" if n == 1 else f"{n} סדרות"


def _issuers(ctx):
    st.subheader("חשיפה למנפיק · אג״ח קונצרני")
    groups = aggregate(ctx["s"])
    any_group = False
    for f in ctx["funds"]:
        for g in groups.get(f, []):
            any_group = True
            issuer = g["name"] or "מנפיק לא מזוהה"
            short = " · שורט" if g["side"] == "SHORT" else ""
            fund = f" · {ctx['label'](f)}" if len(ctx["funds"]) > 1 else ""
            with st.expander(
                f"{issuer}{fund}{short} · {_amount(g['value'])} ₪ · "
                f"{_pct(g['weight'])} · {_series(len(g['holdings']))}"
            ):
                table(
                    f"הסדרות של {e(issuer)}",
                    "נייר|כמות|שווי ₪|אחוז מהקרן",
                    [
                        [
                            e(h["name"] or h["security"]),
                            ltr(_amount(h["quantity"])),
                            ltr(_amount(h["value"])),
                            ltr(_pct(h["weight"])),
                        ]
                        for h in g["holdings"]
                    ],
                )
    if not any_group:
        st.caption(
            "אין אג״ח קונצרני מזוהה (נדרשים גיליונות האג״ח בקובץ הבנק כדי לזהות)"
        )


def _reliability(ctx, today):
    st.subheader("אמינות הנתונים")
    r = reliability(ctx, today)
    dates = sorted({d for d in r["dates"].values() if d})
    market = ctx["market"]
    html(
        f'<div class="note">שיערוך אחזקות {ltr(", ".join(dates) or "חסר")} · '
        f"נתוני שוק {ltr(market.get('day') or 'חסר')} · "
        f"מצופה היום {ltr(r['expected'] or 'לא ידוע')}</div>"
    )
    # Old data is a warning about the input, not a failure of the screen.
    for line in r["old"]:
        st.warning(line)
    if r["gaps"]:
        st.warning("\n".join(f"- {line}" for line in r["gaps"]))
    if not r["old"] and not r["gaps"]:
        st.success("הנתונים עדכניים ולא חסר דבר בקרנות שנבחרו")
    return r


def render(ctx, items, label, today=None):
    ctx = {**ctx, "label": label}
    today = today or date.today()
    r = reliability(ctx, today)
    dates = sorted({d for d in r["dates"].values() if d})
    html(
        f'<div class="note">נתונים ליום {ltr(", ".join(dates) or "חסר")}'
        + (' · <b class="down">ישנים או חסרים, ראו בתחתית הדף</b>' if r["old"] else "")
        + "</div>"
    )
    _exceptions(ctx, items)
    _composition(ctx)
    _movers(ctx)
    _spreads(ctx)
    _issuers(ctx)
    _reliability(ctx, today)
