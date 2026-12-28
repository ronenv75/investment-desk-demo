"""One fund, terminal style: a header strip, exposure and holdings.

Every figure comes from the bank's holdings file. Ratings, duration, linkage and
performance are not in it, so they are not shown.
"""

from decimal import Decimal as D
from pathlib import Path

import streamlit as st

import findings as fx
import findings_ui as fu
import fund_limits
import rights
import screens
import valuation
from desk import e, html, ltr
from ingestion.dictionary import LABELS

S = st.session_state
REST = "מזומן והתחייבויות"
TOP = 10


def missing():
    return '<span class="muted">חסר</span>'


def amount(x):
    return missing() if x is None else ltr(fx.money(x))


def percent(x):
    return missing() if x is None else ltr(fx.pct(x))


def delta(x):
    """A shekel change with its colour. Unknown stays unknown."""
    if x is None:
        return missing()
    if not x:
        return ltr("0")
    tone, sign = ("good", "+") if x > 0 else ("bad", "-")
    return f'<span class="mk {tone}">{ltr(sign + fx.money(abs(x)))}</span>'


def facts(ctx, fund):
    """This fund's holdings now and in the previous report, and both NAVs."""
    s, day = ctx["s"], ctx["dates"][fund]
    before = ctx["hist"]["snaps"].get((fund, fx.back(day, 1))) if day else None
    nav = s["reconciliation"][fund].get("nav")
    nav = None if nav is None else D(nav)
    rows = []
    for h in s["holdings"].values():
        if h["Fund ID"] != fund or D(h["Quantity"]) == 0:
            continue
        sid, value = h["Security ID"], h.get("Market Value in ILS")
        value = None if value is None else D(value)
        weight = h.get("Weight in Total Fund")
        old = before["held"].get(sid) if before else None
        if before is None:
            moved, traded = None, None
        elif old is None:
            moved, traded = value, D(h["Quantity"])
        else:
            known = value is not None and old["value"] is not None
            moved = value - old["value"] if known else None
            traded = D(h["Quantity"]) - old["qty"]
        rows.append(
            {
                "sid": sid,
                "name": h.get("Security Name") or sid,
                "code": h.get("asset_code"),
                "qty": D(h["Quantity"]),
                "value": value,
                "weight": None if weight is None else D(weight),
                "moved": moved,
                "traded": traded,
                "new": before is not None and old is None,
            }
        )
    rows.sort(key=lambda r: (r["value"] is None, -(r["value"] or 0), r["name"]))
    held = {r["sid"] for r in rows}
    sold = [
        old
        for sid, old in (before["held"] if before else {}).items()
        if sid not in held
    ]
    return {
        "day": day,
        "nav": nav,
        "before": before,
        "rows": rows,
        "sold": sold,
    }


def kind(code):
    return LABELS.get(code, rights.LABEL if code == rights.CODE else "לא מסווג")


def header(ctx, fund, data):
    previous = data["before"]["nav"] if data["before"] else None
    # In shekels only: it includes money in and out, so it is not a return.
    change = data["nav"] - previous if data["nav"] and previous else None
    heads = ["מספר קרן", "תאריך", "שווי נכסים ₪", "שינוי בשווי ₪", "ניירות"]
    cells = [
        ltr(fund),
        ltr(data["day"] or "חסר"),
        amount(data["nav"]),
        delta(change),
        ltr(str(len(data["rows"]))),
    ]
    return fu.grid(heads, [cells])


def bars(items):
    """Horizontal bars of percent. A negative share is drawn in the other colour."""
    top = max((abs(v) for _, v in items), default=D(0)) or D(1)
    return "".join(
        f'<div class="bar"><span class="name">{e(title)}</span>'
        f'<span class="track"><i class="{"neg" if v < 0 else "pos"}" '
        f'style="width:{float(abs(v) / top * 100):.1f}%"></i></span>'
        f'<span class="value">{ltr(fx.pct(v))}</span></div>'
        for title, v in items
    )


def exposure(ctx, fund, data):
    def at(n):
        date = fx.back(data["day"], n) if data["day"] else None
        part = ctx["hist"]["snaps"].get((fund, date)) if date else None
        return fx.mix({fund: part}, [fund])

    def shares(found):
        """{group: percent of NAV, long and short shown apart}, rest included."""
        if not found or not found[0]:
            return {}
        nav, groups = found
        out, used = {}, D(0)
        for key, title, _ in fx.GROUPS:
            if groups[key] is None:
                return {}
            long, short = groups[key]
            used += long + short
            out[title] = (long * 100 / nav, long)
            if short:
                out[title + " (שורט)"] = (short * 100 / nav, short)
        out[REST] = ((nav - used) * 100 / nav, nav - used)
        return out

    now, one, five = shares(at(0)), shares(at(1)), shares(at(fx.SESSIONS))
    if not now:
        return "<p>חסר שווי לקרן או לנייר, ולכן אין פילוח.</p>"

    def change(then, title, share):
        if not then:
            return missing()
        return fu.points(share - then.get(title, (D(0), D(0)))[0])

    rows, drawn = [], []
    for title, (share, value) in now.items():
        if not value and not one.get(title, (0, 0))[1]:
            continue
        rows.append(
            [
                e(title),
                amount(value),
                percent(share),
                change(one, title, share),
                change(five, title, share),
            ]
        )
        drawn.append((title, share))
    heads = ["סוג נכס", "שווי ₪", "% מהקרן", "שינוי מאתמול", "שינוי 5 ימים"]
    return fu.grid(heads, rows) + f'<div class="bars">{bars(drawn)}</div>'


def top_holdings(data):
    """The largest long positions of the fund."""
    rows = [
        [e(r["name"]), e(kind(r["code"])), amount(r["value"]), percent(r["weight"])]
        for r in data["rows"]
        if r["value"] is not None and r["value"] > 0
    ][:TOP]
    if not rows:
        return "<p>אין אחזקה עם שווי.</p>"
    return fu.grid(["נייר", "סוג", "שווי ₪", "% מהקרן"], rows)


def top_companies(ctx):
    """The companies whose corporate debt the fund holds most of, all series.

    "" when the fund holds none. A share of a company is not its debt, even when
    another fund holds the company's bonds.
    """
    rows = []
    for g in sorted(ctx["issuers"], key=fu.largest_first):
        if series := fu.series_cell(ctx, g):
            rows.append(
                [f"<b>{e(g['name'])}</b>", series, fu.exposure_cells(g["scope"])]
            )
    if not rows:
        return ""
    return fu.grid(["חברה", "סדרות · אחוז", "סה״כ חוב · אחוז"], rows[:TOP])


def holdings(data, search=""):
    groups = {}
    for r in data["rows"]:
        # Long and short are listed apart, never netted.
        short = r["value"] is not None and r["value"] < 0
        groups.setdefault(kind(r["code"]) + (" (שורט)" if short else ""), []).append(r)
    summary = []
    for title, rows in groups.items():
        values = [r["value"] for r in rows]
        total = None if any(v is None for v in values) else sum(values, D(0))
        share = total * 100 / data["nav"] if total is not None and data["nav"] else None
        summary.append((total or D(0), [e(title), str(len(rows)), percent(share),
                                        amount(total)]))  # fmt: skip
    summary.sort(key=lambda x: -x[0])
    lines = []
    wanted = " ".join(search.split())
    for r in data["rows"]:
        if wanted and wanted not in r["name"] and wanted not in r["sid"]:
            continue
        traded = r["traded"]
        note = ""
        if r["new"]:
            note = '<span class="tag">חדש</span>'
        elif traded:
            note = fu.signed(traded)
        lines.append(
            [
                ltr(r["sid"]),
                e(r["name"]),
                percent(r["weight"]),
                amount(r["value"]),
                delta(r["moved"]),
                ltr(fx.bp(r["qty"], False)),
                note,
                e(kind(r["code"])),
            ]
        )
    out = "<h5>ריכוז אחזקות</h5>" + fu.grid(
        ["סוג נכס", "ני״ע", "% מהקרן", "שווי ₪"], [x[1] for x in summary]
    )
    heads = ["מספר נייר", "שם", "% מהקרן", "שווי ₪", "שינוי בשווי", "כמות",
             "שינוי כמות", "סוג"]  # fmt: skip
    out += f"<h5>אחזקות ({len(lines)})</h5><div class='tall'>{fu.grid(heads, lines)}"
    out += "</div>"
    if data["sold"]:
        out += "<h5>נמכרו מאז הדוח הקודם</h5>" + fu.grid(
            ["שם", "שווי בדוח הקודם ₪"],
            [[e(o["name"]), amount(o["value"])] for o in data["sold"]],
        )
    return out


def choose(path, records):
    """The styles, the report chosen in the morning, and one fund."""
    css = Path(__file__).with_name("findings.css").read_text(encoding="utf-8")
    html(f"<style>{css.replace(chr(10), ' ')}</style>")
    fu.controls(path, records)  # the same date list as the morning screen
    if S.file_id != screens.default_report(records):
        st.warning("מוצג דוח ישן מהאחרון")
    r, _, days, _ = valuation.view(path, S.file_id)
    names = screens.fund_names(days[r["day"]])
    funds = sorted(days[r["day"]]["coverage"])
    if S.get("card_fund") not in funds:
        S.card_fund = funds[0]
    # Kept while another screen is shown, so both fund screens open the same fund.
    S.card_fund = S.card_fund
    fund = st.selectbox(
        "שם הקרן",
        funds,
        key="card_fund",
        format_func=lambda f: f"{names.get(f) or f} · {f}",
    )
    return fu.load(path, S.file_id, "one", fund), fund


def section(title, body):
    html(f'<div class="fx"><h5>{e(title)}</h5>{body}</div>')


def render(path, records):
    ctx, fund = choose(path, records)
    data = facts(ctx, fund)
    html('<i class="fx-a"></i>')
    html(f'<div class="fx card-head">{header(ctx, fund, data)}</div>')
    if data["before"] is None:
        st.caption("אין דוח של יום המסחר הקודם לקרן, ולכן שינויים מוצגים כחסר.")
    limits = fund_limits.load(path)
    for row in fu.breaches(ctx, limits):
        st.error(fu.breach_line(ctx, row))
    html(fu.exposure_block(ctx, limits))
    fu.limits_form(path, fund)
    section("חלוקת נכסים", exposure(ctx, fund, data))
    section(f"{TOP} האחזקות הגדולות", top_holdings(data))
    if companies := top_companies(ctx):
        section("החברות שהקרן הכי חשופה לחוב שלהן", companies)
    search = st.text_input("חיפוש באחזקות · שם או מספר נייר", key="card_search")
    html(f'<div class="fx">{holdings(data, search)}</div>')
