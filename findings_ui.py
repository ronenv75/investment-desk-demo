"""The morning page: a one-line fund summary and up to seven findings, three looks.

All figures and sentences come from `findings`. Tables and graphs open on click
(native <details>), except the small graph beside each finding in version C.
"""

import sqlite3
from datetime import date
from decimal import Decimal as D
from pathlib import Path

import streamlit as st

import clear_reports
import findings as fx
import first_page
import fund_limits
import imports
import screens
import snapshot_history as sh
import valuation
from alerts.engine import active_rules
from desk import e, html, ltr
from financial.metrics import display

S = st.session_state
VERSIONS = {"a": "א · טרמינל", "b": "ב · נקייה", "c": "ג · חזותית"}
MODES = {"a": "dark", "b": "light", "c": "light"}
MARKET_REASONS = ("price", "yield", "spread")


# ------------------------------------------------------------------------ data


def load(path, i, scope, fund):
    """One verified context for the page. `fund` is used when scope is "one"."""
    r, a, data, m = valuation.view(path, i)
    day = r["day"]
    s = data[day]
    names = screens.fund_names(s)
    everyone = sorted(s["coverage"])
    funds = everyone if scope == "all" else [fund]
    dates = {f: s.get("fund_dates", {}).get(f) for f in everyone}
    ctx = {
        "path": path,
        "i": i,
        "r": r,
        "a": a,
        "m": m,
        "s": s,
        "day": day,
        "names": names,
        "funds": funds,
        "mixed": len({dates[f] for f in funds}) > 1,
        "cmp": sh.compare(data, day, funds, "daily"),
        "policy": screens.policy_state(path, i),
        "market": screens.market_state(path, i, None),
    }
    ctx["items"], ctx["evaluated"] = screens.collect(ctx)
    market = ctx["market"]
    hits = {}
    # Market events of another day are not what happened on this report's day.
    if market["state"] == "ok" and market["day"] == day:
        for x in first_page.market_exceptions(market, everyone):
            hits[x["security"]] = {
                k: v for k, v in x["hits"].items() if k in MARKET_REASONS
            }
    thresholds = active_rules(m["config"], day)[1]
    limit = D(str(thresholds["spread"]))
    # Without Terminal figures for this day, price moves come from the bank file.
    price_limits = None
    if not (market["state"] == "ok" and market["day"] == day):
        price_limits = {
            code: D(str(thresholds[key]))
            for code, key in (("001", "equity"), ("010", "bond"), ("012", "bond"))
        }
    hist = fx.history(path, i, day)
    # A fund seen in recent files and not in this one is named, never just dropped.
    absent = {}
    for (f, d), part in sorted(hist["snaps"].items(), key=lambda x: x[0]):
        if f not in everyone:
            absent[f] = (part["name"] or f, d)
    ctx.update(
        price_limits=price_limits,
        absent=absent,
        everyone=everyone,
        dates=dates,
        hist=hist,
        limit=limit,
        issuers=fx.build(funds, everyone, dates, day, hist, hits, limit, price_limits),
    )
    return ctx


def found(ctx):
    return [g for g in ctx["issuers"] if fx.is_finding(g)]


def summary(ctx):
    """NAV, bonds, equities and ETFs of the funds in scope. None when any is missing."""
    parts = [first_page.composition(ctx["s"], f) for f in ctx["funds"]]

    def add(values):
        return None if any(v is None for v in values) else sum(values, D(0))

    out = {"nav": add([p["nav"] for p in parts])}
    codes = {key: codes for key, _, codes in first_page.GROUPS}
    for key in ("bond", "equity", "etf"):
        values = [
            None
            if h.get("Market Value in ILS") is None
            else D(h["Market Value in ILS"])
            for h in ctx["s"]["holdings"].values()
            if h["Fund ID"] in ctx["funds"]
            and D(h["Quantity"]) != 0
            and h.get("asset_code") in codes[key]
        ]
        # Long and short are shown apart, never netted.
        missing = any(v is None for v in values)
        out[key] = None if missing else sum((v for v in values if v > 0), D(0))
        out[key + "_short"] = (
            None if missing else sum((v for v in values if v < 0), D(0))
        )
    return out


def not_checked(ctx):
    """What could not be tested. An empty findings list needs this empty too."""
    out = [*first_page.unchecked(ctx), *absent_lines(ctx)]
    if ctx["market"]["state"] != "ok":
        out = [x for x in out if x != "ספי שוק (אין נתוני שוק)"]
        out.append("מרווח, תשואה, דירוג וענף (לא נכללים בגרסה זו)")
    if ctx["price_limits"]:
        out.append("דיבידנד, קופון ופיצול בשינוי שער לפי הבנק")
        if names := unpriced(ctx):
            out.append("שינוי שער לא נבדק: " + ", ".join(names))
    # One line per missing date, not one per fund.
    missing = {}
    for f in ctx["funds"]:
        for n, title in ((1, "מאתמול"), (fx.SESSIONS, "לחמישה ימים")):
            date_ = fx.back(ctx["dates"][f], n) if ctx["dates"][f] else None
            if (f, date_) not in ctx["hist"]["snaps"]:
                missing.setdefault((title, date_), []).append(f)
    for (title, date_), funds in missing.items():
        if len(funds) == len(ctx["funds"]) > 1:
            where = "בכל הקרנות"
        else:
            where = "ב" + ", ".join(label(ctx, f) for f in funds)
        out.append(f"שינוי אחזקה {title} {where}: {why_missing(ctx, funds, date_)}")
    gaps = [
        s["name"]
        for g in ctx["issuers"]
        for s in g["securities"].values()
        if s["spread"]
        and s["spread"]["d5"] is None
        and any(s["funds"].get(f, {}).get(0, {}).get("qty") for f in ctx["funds"])
    ]
    if gaps and ctx["hist"]["spreads"]:
        out.append("מרווח לחמישה ימים, חסר: " + ", ".join(gaps))
    if ctx["hist"]["skipped"]:
        out.append(f"{ctx['hist']['skipped']} דוחות ישנים לא אומתו ולא נכללו בהיסטוריה")
    return out


def why_missing(ctx, funds, day):
    """Why there is nothing to compare with on `day`: no file, or a file not used."""
    if not day:
        return "חסר הדוח של יום לא ידוע"
    path = ctx["path"]
    saved = [
        i
        for i, dates, _ in imports.catalog(path, valuation_labels=True)
        if day in dates.split(", ")
    ]
    if not saved:
        return f"חסר הדוח של {day}"
    out = []
    with imports.closing(imports.connect_ro(path)) as db:
        for i in sorted(saved):
            name = f"הדוח של {day} שמור (קובץ {i})"
            if code := ctx["hist"]["unread"].get(i):
                out.append(f"{name} אבל לא נקרא · קוד {code}")
                continue
            dates = imports.manifest(db, i).get("fund_dates", {})
            if not dates:
                out.append(f"{name} אבל אין בו תאריך שיערוך לקרנות")
            elif not any(f in dates for f in funds):
                out.append(f"{name} אבל הקרן לא נמצאת בו תחת אותו מספר")
            elif other := sorted({dates[f] for f in funds if f in dates} - {day}):
                out.append(f"{name} אבל תאריך הקרן בו הוא {', '.join(other)}")
            else:
                out.append(f"{name} אבל נתוני הקרן בו לא אומתו")
    return "; ".join(out)


def unpriced(ctx):
    """Held securities whose bank price move could not be read."""
    parts = ctx["hist"]["snaps"]
    out = {}
    for f in ctx["funds"]:
        day = ctx["dates"][f]
        now = parts.get((f, day))
        before = parts.get((f, fx.back(day, 1))) if day else None
        for sid, held in (now or {}).get("held", {}).items():
            old = (before or {}).get("held", {}).get(sid)
            if (
                held["code"] not in ctx["price_limits"]
                or not held["price"]
                or before
                and old
                and not old["price"]
            ):
                out[sid] = held["name"]
    return sorted(out.values())


def absent_lines(ctx):
    return [
        f"{name} לא נמצאת בקובץ הזה (דוח אחרון {d}) ואינה נכללת בסכומים"
        for name, d in ctx["absent"].values()
    ]


def label(ctx, fund):
    return ctx["names"].get(fund) or fund


# -------------------------------------------------------------------- drawing


def mark(tone, arrow):
    return f'<span class="mk {tone}">{arrow}</span>'


def grid(heads, rows, cls=""):
    """A table. `cls` adds a look, such as ruled columns."""
    head = "".join(f"<th>{h}</th>" for h in heads)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return (
        f'<div class="scroll {cls}"><table><thead><tr>{head}</tr></thead>'
        f"<tbody>{body}</tbody></table></div>"
    )


def signed(x, unit=""):
    """A change with its arrow. Zero and missing carry no arrow."""
    if x is None:
        return '<span class="muted">חסר</span>'
    if not x:
        return ltr("0" + unit)
    arrow = "▲" if x > 0 else "▼"
    return (
        arrow + " " + ltr(("+" if x > 0 else "") + format(x.normalize(), ",f") + unit)
    )


def points(x):
    return signed(None if x is None else D(display(x)), " נק׳")


def difference(a, b):
    return None if a is None or b is None else a - b


def moved_cell(x, n):
    cell = points(x["change"][n])
    if x["short"] or x["change_short"][n]:
        cell += "<br>שורט " + points(x["change_short"][n])
    return cell


def exposure_cells(x):
    value = ltr(fx.money(x["long"])) + " · " + ltr(fx.pct(x["pct"]))
    if x["short"]:
        value += (
            "<br>שורט "
            + ltr(fx.money(x["short"]))
            + " · "
            + ltr(fx.pct(x["pct_short"]))
        )
    if x["missing"]:
        value += '<br><span class="muted">חלקי: חסר נתון</span>'
    return value


def fund_table(ctx, g):
    """How much of the issuer each fund holds, and how that moved."""
    rows = []
    for f in ctx["everyone"]:
        x = g["funds"][f]
        still = x["change"][fx.SESSIONS] == 0 and x["change_short"][fx.SESSIONS] == 0
        if not x["holders"] and not x["missing"] and still:
            continue
        rows.append(
            [
                e(label(ctx, f)),
                ltr(ctx["dates"][f] or "חסר"),
                exposure_cells(x),
                moved_cell(x, 1),
                moved_cell(x, fx.SESSIONS),
            ]
        )
    x = g["everywhere"]
    rows.append(
        [
            "<b>כל הקרנות יחד</b>",
            ltr(", ".join(sorted({d for d in ctx["dates"].values() if d}))),
            exposure_cells(x),
            moved_cell(x, 1),
            moved_cell(x, fx.SESSIONS),
        ]
    )
    return grid(["קרן", "תאריך", "שווי ₪ · אחוז", "שינוי מאתמול", "שינוי 5 ימים"], rows)


def security_table(ctx, g):
    rows = []
    for s in g["securities"].values():
        for f, row in s["funds"].items():
            now, one, five = row[0], row[1], row[fx.SESSIONS]
            rows.append(
                [
                    e(s["name"]),
                    e(label(ctx, f)),
                    ltr(fx.bp(now["qty"], False)),
                    ltr(fx.money(now["value"])) + " · " + ltr(fx.pct(now["weight"])),
                    signed(difference(now["qty"], one["qty"])),
                    signed(difference(now["qty"], five["qty"])),
                ]
            )
        t = s["total"]
        rows.append(
            [
                f"<b>{e(s['name'])}</b>",
                "<b>כל הקרנות</b>",
                "",
                exposure_cells(t),
                fx.QUANTITY[s["quantity"][1]],
                fx.QUANTITY[s["quantity"][fx.SESSIONS]],
            ]
        )
    return grid(
        ["נייר", "קרן", "כמות", "שווי ₪ · אחוז", "כמות מאתמול", "כמות 5 ימים"], rows
    )


def spread_table(g):
    rows, days = [], []
    for s in g["securities"].values():
        p = s["spread"]
        if not p:
            continue
        days = p["days"]
        rows.append(
            [e(s["name"])]
            + [ltr(fx.bp(v, False)) for v in p["values"]]
            + [signed(p["d1"]), signed(p["d5"])]
        )
    if not rows:
        return ""
    heads = [ltr(d[5:] if d else "חסר") for d in days]
    return "<h5>מרווח (נ״ב) יום אחר יום</h5>" + grid(
        ["נייר", *heads, "מאתמול", "5 ימים"], rows
    )


def graph(values, days, title):
    """Six points. A missing day breaks the line; nothing is interpolated."""
    known = [v for v in values if v is not None]
    if not known:
        return (
            f'<figure class="spark"><figcaption>{e(title)}: חסר</figcaption></figure>'
        )
    low, high = min(known), max(known)
    span = float(high - low) or 1.0
    step = 200 / max(len(values) - 1, 1)

    def at(n, v):
        y = 30.0 if high == low else 52 - float(v - low) / span * 44
        return 5 + n * step, y

    runs, run = [], []
    for n, v in enumerate(values):
        if v is None:
            runs.append(run)
            run = []
        else:
            run.append(at(n, v))
    runs.append(run)
    drawn = "".join(
        '<polyline points="' + " ".join(f"{x:.1f},{y:.1f}" for x, y in r) + '"/>'
        for r in runs
        if len(r) > 1
    )
    drawn += "".join(
        f'<circle cx="{x:.1f}" cy="{y:.1f}" r="2.8"/>' for r in runs for x, y in r
    )
    ends = [
        "חסר" if v is None else fx.bp(v.quantize(D("0.01")), False)
        for v in (values[0], values[-1])
    ]
    absent = sum(v is None for v in values)
    note = {0: "", 1: " · חסר יום"}.get(absent, f" · חסרים {absent} ימים")
    return (
        f'<figure class="spark"><figcaption>{e(title)}{note}</figcaption>'
        f'<svg viewBox="0 0 210 60" role="img" aria-label="{e(title)}">{drawn}</svg>'
        f'<div class="ends" dir="ltr"><span>{ltr((days[0] or "")[5:])} · {ltr(ends[0])}</span>'
        f"<span>{ltr((days[-1] or '')[5:])} · {ltr(ends[1])}</span></div></figure>"
    )


def finding_graph(ctx, g):
    """The spread of the bond that moved most; otherwise the share held."""
    bonds = [
        s
        for s in g["securities"].values()
        if s["spread"] and any(v is not None for v in s["spread"]["values"])
    ]
    daily = {x["sid"] for x in g["events"] if x["type"] == "spread"}
    moved = {x["sid"] for x in g["events"] if x["type"] == "open"}
    if bonds:
        pick = max(
            g["securities"].items(),
            key=lambda x: (
                x[0] in daily,
                x[0] in moved,
                abs(x[1]["spread"]["d5"] or 0) if x[1]["spread"] else -1,
            ),
        )[1]
        if pick["spread"]:
            series = fx.series_of(pick["name"], g["name"])
            title = f"מרווח סדרה {series}" if series else "מרווח"
            return graph(pick["spread"]["values"], pick["spread"]["days"], title)
    where = "בכל הקרנות" if len(ctx["funds"]) > 1 else "בקרן"
    if g["scope"]["short"]:
        where += ", צד לונג"
    return graph(g["share"], fx.window(ctx["day"]), f"אחוז מוחזק {where}")


def card(ctx, g, version):
    """One finding: (the short entry, everything about it for the small window)."""
    events = fx.happened(g)
    first, elsewhere = fx.holding(
        g,
        ctx["funds"],
        ctx["everyone"],
        ctx["dates"],
        lambda f: label(ctx, f),
        ctx["absent"],
    )
    what = "".join(
        f"<li>{mark(tone, arrow)} {e(text)}</li>" for tone, arrow, text in events
    )
    together = "".join(
        f"<li>{e(x)}</li>"
        for x in fx.connected(g, ctx["everyone"], ctx["dates"], lambda f: label(ctx, f))
    )
    chip = '<span class="tag">חריג</span>' if g["exception"] else ""
    head = fx.headline(g)
    tone, arrow, _ = events[0]
    name = g["securities"].get(head.get("sid"), {}).get("name")
    name = " ".join(name.split()) if name else name  # the bank pads its names
    series = f"<span>{e(name)}</span>" if name and name != g["name"] else ""
    x = g["scope"]
    held = x["long"] if x["long"] else x["short"]
    count = len(x["holders"])
    where = "קרן אחת" if count == 1 else f"{count} קרנות"
    entry = (
        f'<article class="finding small"><h3>{e(g["name"])} {chip}</h3>'
        f"<p><b>{mark(tone, arrow)} {figure(head)}</b>{series}</p>"
        f"<span>{ltr(fx.money(held))} ₪</span>"
        f"<span>{where if count else 'לא מוחזק עוד'}</span>"
        "</article>"
    )
    more = (
        f'<h3>{e(g["name"])}</h3><ul class="what">{what}</ul>'
        f'<p class="hold">{e(first)}</p>'
        + (finding_graph(ctx, g) if version == "c" else "")
        + f'<p class="else">{e(elsewhere)}</p>'
        + (f'<ul class="link">{together}</ul>' if together else "")
        + f'<p class="since">{e(fx.since(g))}</p>'
        + "<h5>כמה בכל קרן</h5>"
        + fund_table(ctx, g)
        + "<h5>לפי נייר</h5>"
        + security_table(ctx, g)
        + spread_table(g)
    )
    return entry, more


def figure(event):
    """The one number or word of an event, for the short entry."""
    kind, value = event["type"], event.get("value")
    if kind == "price":
        return ltr(("+" if value > 0 else "") + fx.pct(value))
    if kind in ("spread", "yield", "open"):
        what = "תשואה" if kind == "yield" else "מרווח"
        return f"{what} {ltr(fx.bp(value))} נ״ב"
    return {
        "new": "נייר חדש",
        "sold": "נמכר הכל",
        "up": "כמות גדלה",
        "down": "כמות קטנה",
        "mixed": "גדלה וקטנה",
    }[kind]


# The morning's findings in one table, by the tone of the event that leads.
TONES = (("bad", "ירדו"), ("good", "עלו"), ("plain", "שינוי כמות"))
SHOWN = 5  # of each tone; the rest open on request


def finding_row(ctx, g, version):
    """One row of the table; a click opens everything about the finding under it."""
    entry, more = card(ctx, g, version)
    return f'<details class="frow"><summary>{entry}</summary>{more}</details>'


def findings_table(ctx, items, version):
    head = "".join(f"<span>{x}</span>" for x in ("מנפיק", "מה קרה", "שווי ₪", "קרנות"))
    out = [f'<div class="fx ftable"><div class="fhead">{head}</div>']
    for tone, title in TONES:
        group = [g for g in items if fx.happened(g)[0][0] == tone]
        group.sort(key=largest_first)
        out += [finding_row(ctx, g, version) for g in group[:SHOWN]]
        if rest := group[SHOWN:]:
            rows = "".join(finding_row(ctx, g, version) for g in rest)
            out.append(
                f'<details class="rest"><summary>{title}: הצג עוד {len(rest)}'
                f"</summary>{rows}</details>"
            )
    html("".join(out) + "</div>")


def mix_block(ctx):
    """Composition by asset type: the scope together, its change, and each fund."""
    funds = ctx["funds"]

    def at(scope, n):
        parts = {}
        for f in scope:
            date_ = fx.back(ctx["dates"][f], n) if ctx["dates"][f] else None
            parts[f] = ctx["hist"]["snaps"].get((f, date_)) if date_ else None
        return fx.mix(parts, scope)

    def shares(found_, key):
        if not found_ or found_[1][key] is None or not found_[0]:
            return None
        return tuple(v * 100 / found_[0] for v in found_[1][key])

    def cell(found_, key):
        share = shares(found_, key)
        if share is None:
            return '<span class="muted">חסר</span>'
        text = ltr(fx.money(found_[1][key][0])) + " · " + ltr(fx.pct(share[0]))
        if found_[1][key][1]:
            text += (
                "<br>שורט "
                + ltr(fx.money(found_[1][key][1]))
                + " · "
                + ltr(fx.pct(share[1]))
            )
        return text

    def change(now, then, key):
        a, b = shares(now, key), shares(then, key)
        if a is None or b is None:
            return signed(None)
        text = points(a[0] - b[0])
        if a[1] or b[1]:
            text += "<br>שורט " + points(a[1] - b[1])
        return text

    now, one, five = at(funds, 0), at(funds, 1), at(funds, fx.SESSIONS)
    single = {f: at([f], 0) for f in funds} if len(funds) > 1 else {}
    rows, head = [], []
    for key, title, _ in fx.GROUPS:
        share = shares(now, key)
        if share is not None and not any(share) and not any(shares(five, key) or ()):
            continue
        rows.append(
            [title, cell(now, key), change(now, one, key), change(now, five, key)]
            + [cell(single[f], key) for f in single]
        )
        if key in ("corporate", "government", "equity"):
            text = f"{title} {ltr(fx.pct(share[0] if share else None))}"
            if share and share[1]:
                text += f" (שורט {ltr(fx.pct(share[1]))})"
            head.append(text)
    heads = ["סוג", "שווי ₪ · אחוז", "שינוי מאתמול", "שינוי 5 ימים"]
    heads += [e(label(ctx, f)) for f in single]
    mixed = (
        " התאריכים שונים בין הקרנות; כל קרן מושווית ליום הקודם שלה."
        if len({ctx["dates"][f] for f in funds}) > 1
        else ""
    )
    return (
        f"<details class='block'><summary>הרכב התיק: {' · '.join(head)}</summary>"
        "<p class='muted'>לפי קוד הנכס בקובץ הבנק. שינוי בנקודות אחוז מהשווי. "
        f"דירוג וענף אינם נכללים עדיין.{mixed}</p>"
        f"{grid(heads, rows)}</details>"
    )


# The cards above the findings: what the funds hold, before what moved.
CARDS = (
    ("מניות", ("equity",)),
    ("אג״ח ממשלתי", ("government",)),
    ("אג״ח קונצרני", ("corporate",)),
    ("קרנות סל", ("etf",)),
    ("אחר", ("open", "other")),
)
KINDS = {"all": "הכל", "equity": "מניות", "bond": "אג״ח"}


def _parts(ctx, scope, n):
    """Each fund's snapshot n sessions before its own date (0: its own date)."""
    out = {}
    for f in scope:
        d = ctx["dates"][f]
        d = fx.back(d, n) if d and n else d
        out[f] = ctx["hist"]["snaps"].get((f, d)) if d else None
    return out


def allocation(ctx, scope, n=0):
    """{card: (long %, short %)} of the NAV of `scope`, and FX exposure.

    None where something is missing. Long and short are never netted.
    """
    parts = _parts(ctx, scope, n)
    found_ = fx.mix(parts, scope)
    out = {}
    for title, keys in CARDS:
        if not found_ or not found_[0] or any(found_[1][k] is None for k in keys):
            out[title] = None
            continue
        out[title] = tuple(
            sum((found_[1][k][side] for k in keys), D(0)) * 100 / found_[0]
            for side in (0, 1)
        )
    out["fx"] = exposure(ctx, scope, n)["320"]
    return out


def exposure(ctx, scope, n=0):
    """The bank's exposure per kind, weighted by NAV. None when a fund is missing."""
    parts = _parts(ctx, scope, n)
    out = {}
    for code, _ in fund_limits.KINDS:
        rows = [
            (parts[f]["nav"], parts[f]["exposure"].get(code))
            if parts[f]
            else (None, None)
            for f in scope
        ]
        total = None
        if all(nav is not None and x is not None for nav, x in rows):
            whole = sum((nav for nav, _ in rows), D(0))
            total = sum((nav * x for nav, x in rows), D(0)) / whole if whole else None
        out[code] = total
    return out


def breaches(ctx, limits):
    """[(fund, kind title, actual, (low, high), points outside)] for the funds shown."""
    out = []
    for f in ctx["funds"]:
        actual = exposure(ctx, [f])
        for code, title in fund_limits.KINDS:
            state, off = fund_limits.check(actual[code], limits.get((f, code)))
            if state == "breach":
                out.append((f, title, actual[code], limits[f, code], off))
    return out


def breach_line(ctx, row):
    f, title, actual, (low, high), off = row
    side = f"מעל המקסימום {fx.pct(high)}" if off > 0 else f"מתחת למינימום {fx.pct(low)}"
    return (
        f"חריגה · {label(ctx, f)} · חשיפה ל{title} {fx.pct(actual)} · {side} "
        f"ב־{display(abs(off))} נק׳"
    )


def span(limit):
    """'מינימום 0% · מקסימום 47%' for the sides that were typed."""
    low, high = limit
    words = (("מינימום", low), ("מקסימום", high))
    return " · ".join(f"{w} {ltr(fx.pct(v))}" for w, v in words if v is not None)


def distance(actual, limit):
    """How far from each limit, always shown; there is no 'getting close' mark."""
    low, high = limit
    parts = []
    if low is not None:
        parts.append(f"מהמינימום {ltr(display(actual - low))}")
    if high is not None:
        parts.append(f"למקסימום {ltr(display(high - actual))}")
    return "מרחק בנק׳: " + " · ".join(parts)


def exposure_block(ctx, limits):
    """Three cards: the bank's exposure, against the fund's limits when typed."""
    funds = ctx["funds"]
    now, one, five = (exposure(ctx, funds, n) for n in (0, 1, fx.SESSIONS))
    out = []
    for code, title in fund_limits.KINDS:
        value = now[code]
        big = '<span class="muted">חסר</span>' if value is None else ltr(fx.pct(value))
        notes, tone = [], ""
        if len(funds) == 1:
            limit = limits.get((funds[0], code))
            state, _ = fund_limits.check(value, limit)
            if state == "none":
                notes.append("לא הוזנה מגבלה")
            else:
                notes.append(span(limit))
                if state == "unknown":
                    notes.append("אין נתון חשיפה, לא נבדק")
                else:
                    notes.append(distance(value, limit))
                if state == "breach":
                    tone = " breach"
                    notes.append("חריגה")
        else:
            states = [
                fund_limits.check(exposure(ctx, [f])[code], limits.get((f, code)))[0]
                for f in funds
            ]
            if bad := states.count("breach"):
                tone = " breach"
                notes.append(f"חריגה ב־{bad} קרנות")
            checked = states.count("ok") + states.count("breach")
            notes.append(f"נבדקו מול מגבלה: {checked} מתוך {len(funds)} קרנות")
        for then, words in ((one, "יום"), (five, "5 ימים")):
            change = None if value is None or then[code] is None else value - then[code]
            notes.append(f"{words}: {points(change)}")
        lines = "".join(f"<em>{x}</em>" for x in notes)
        out.append(
            f'<div class="alloc exposure{tone}"><span>חשיפה ל{title}</span>'
            f"<b>{big}</b>{lines}</div>"
        )
    return f'<div class="alloc-row">{"".join(out)}</div>'


def save_limits(path, fund):
    typed = {
        code: tuple(S.get(f"limit_{fund}_{code}_{side}", "") for side in (0, 1))
        for code, _ in fund_limits.KINDS
    }
    try:
        fund_limits.save(path, fund, typed)
    except ValueError as exc:
        S.limit_message = (
            "error",
            "מינימום גדול ממקסימום. לא נשמר."
            if str(exc) == "order"
            else "יש להקליד מספר באחוזים, למשל 47. לא נשמר.",
        )
    else:
        S.limit_message = ("success", "המגבלות נשמרו.")


def limits_form(path, fund):
    limits = fund_limits.load(path)
    with st.expander("מגבלות הקרן · הזנה"):
        st.caption("באחוזים. שדה ריק = אין מגבלה בצד הזה.")
        with st.form(f"limits_{fund}", border=False):
            for code, title in fund_limits.KINDS:
                sides = st.columns(2)
                saved = limits.get((fund, code), (None, None))
                for side, (column, word) in enumerate(
                    zip(sides, ("מינימום", "מקסימום"))
                ):
                    column.text_input(
                        f"{title} · {word} %",
                        value="" if saved[side] is None else str(saved[side]),
                        key=f"limit_{fund}_{code}_{side}",
                    )
            st.form_submit_button(
                "שמירת מגבלות", on_click=save_limits, args=(path, fund)
            )
        if message := S.pop("limit_message", None):
            getattr(st, message[0])(message[1])


def cards_block(ctx):
    now, one, five = (allocation(ctx, ctx["funds"], n) for n in (0, 1, fx.SESSIONS))

    def moved(then, title):
        a, b = now[title], then[title]
        if a is None or b is None:
            return signed(None)
        if title == "fx":
            return points(a - b)
        long, short = a[0] - b[0], a[1] - b[1]
        text = points(long)
        if D(display(short)):  # an unchanged short adds nothing to read
            text += " · שורט " + points(short)
        return text

    nav = summary(ctx)["nav"]
    out = []
    for title, key in [(t, t) for t, _ in CARDS]:
        value = now[key]
        if key == "אחר" and value is not None and not any(value):
            continue
        if value is None:
            big = '<span class="muted">חסר</span>'
        elif key == "fx":
            big = ltr(fx.pct(value))
        else:
            big = ltr(fx.pct(value[0]))
            if value[1]:
                tiny = value[1] > D("-0.005")  # would print as 0.00%
                short = "פחות מ־0.01%" if tiny else ltr(fx.pct(value[1]))
                big += f"<small>שורט {short}</small>"
        sheqels = ""
        if value is not None and nav is not None:
            share = value if key == "fx" else value[0]
            sheqels = f"<span>{ltr(fx.money(share * nav / 100))} ₪</span>"
        out.append(
            f'<div class="alloc{" currency" if key == "fx" else ""}">'
            f"<span>{title}</span><b>{big}</b>{sheqels}"
            f"<em>יום: {moved(one, key)}</em><em>5 ימים: {moved(five, key)}</em></div>"
        )
    return f'<div class="alloc-row">{"".join(out)}</div>'


def funds_table(ctx, limits=None):
    """One row per fund: value, its change, and the bank's exposure with its limits."""
    limits = limits or {}
    rows = []
    mixed = len({ctx["dates"][f] for f in ctx["funds"]}) > 1
    now, before = _parts(ctx, ctx["funds"], 0), _parts(ctx, ctx["funds"], 1)
    for f in ctx["funds"]:
        cells = [e(label(ctx, f))]
        if mixed:
            cells.append(ltr(ctx["dates"][f] or "חסר"))
        value, old = (now[f] or {}).get("nav"), (before[f] or {}).get("nav")
        if value is None:
            cells.append('<span class="muted">חסר</span>')
        else:
            cells.append(ltr(fx.money(value)))
        # In shekels only: money in and out is included, so it is not a return.
        if value is None or old is None:
            cells.append('<span class="muted">חסר</span>')
        else:
            diff = value - old
            arrow = "▲ " if diff > 0 else "▼ " if diff < 0 else ""
            cells.append(arrow + ltr(fx.money(diff)))
        actual, prior = exposure(ctx, [f]), exposure(ctx, [f], 1)
        for code, _ in fund_limits.KINDS:
            x, limit = actual[code], limits.get((f, code))
            text = '<span class="muted">חסר</span>' if x is None else ltr(fx.pct(x))
            state, _off = fund_limits.check(x, limit)
            if state == "breach":
                text = f'<span class="mk bad">{text} חריגה</span>'
            if state != "none":
                text += f'<br><span class="muted">{span(limit)}</span>'
            if x is not None and prior[code] is not None and x != prior[code]:
                day = f' <span class="muted">יום {points(x - prior[code])}</span>'
                head_, found_limit, tail = text.partition("<br>")
                text = head_ + day + found_limit + tail
            cells.append(text)
        rows.append(cells)
    if len(ctx["funds"]) > 1:
        rows.append(all_funds_row(ctx, now, before, mixed))
    heads = ["קרן", *(["תאריך"] if mixed else []), "שווי ₪", "שינוי בשווי ₪"]
    heads += [f"חשיפה ל{t}" for _, t in fund_limits.KINDS]
    return grid(heads, rows, "lined")


def all_funds_row(ctx, now, before, mixed):
    """All the funds together. A fund with no figure leaves the figure missing."""
    missing = '<span class="muted">חסר</span>'

    def whole(parts):
        values = [(parts[f] or {}).get("nav") for f in ctx["funds"]]
        return None if None in values else sum(values, D(0))

    value, old = whole(now), whole(before)
    cells = ["כל הקרנות", *([""] if mixed else [])]
    cells.append(missing if value is None else ltr(fx.money(value)))
    if value is None or old is None:
        cells.append(missing)
    else:
        diff = value - old
        arrow = "▲ " if diff > 0 else "▼ " if diff < 0 else ""
        cells.append(arrow + ltr(fx.money(diff)))
    actual, one, five = (exposure(ctx, ctx["funds"], n) for n in (0, 1, fx.SESSIONS))
    for code, _ in fund_limits.KINDS:
        x = actual[code]
        text = missing if x is None else ltr(fx.pct(x))
        for then, words in ((one, "יום"), (five, "5 ימים")):
            if x is not None and then[code] is not None and x != then[code]:
                moved = points(x - then[code])
                text += f'<br><span class="muted">{words} {moved}</span>'
        cells.append(text)
    return [f"<b>{c}</b>" for c in cells]


def limits_state(ctx, limits):
    """(found a limit, line). Silence never means that something was checked."""
    total = len(ctx["funds"]) * len(fund_limits.KINDS)
    states = [
        fund_limits.check(exposure(ctx, [f])[code], limits.get((f, code)))[0]
        for f in ctx["funds"]
        for code, _ in fund_limits.KINDS
    ]
    checked = states.count("ok") + states.count("breach")
    if not checked:
        return False, "לא הוזנו מגבלות, ולכן חריגות לא נבדקות. מזינים ב״תיק הקרן״."
    if states.count("breach"):
        return True, f"נבדקו {checked} מתוך {total} מגבלות אפשריות."
    return True, f"אין חריגות · נבדקו {checked} מתוך {total} מגבלות אפשריות."


def of_kind(g, kind):
    """Does this finding speak about a security of the chosen kind?"""
    return kind == "all" or any(
        g["securities"].get(x.get("sid"), {}).get("kind") == kind for x in g["events"]
    )


def nav_line(ctx):
    used = sorted({ctx["dates"][f] or "חסר" for f in ctx["funds"]})
    note = " · תאריכים שונים בין הקרנות" if len(used) > 1 else ""
    funds = ctx["funds"]
    whose = (
        f"כל הקרנות יחד ({len(funds)})" if len(funds) > 1 else e(label(ctx, funds[0]))
    )
    return (
        f'<div class="fx-line"><span><b>הרכב התיק · {whose}</b></span><span>שווי <b>{ltr(fx.money(summary(ctx)["nav"]))}</b> '
        f"₪</span><span>נתונים ליום <b>{ltr(', '.join(used))}</b>{note}</span></div>"
    )


def openings_block(ctx):
    """Every five-day widening, widest first. No approved threshold: nothing is flagged."""
    rows = []
    for g, _, s in fx.openings(ctx["issuers"]):
        p = s["spread"]
        rows.append(
            [
                e(s["name"]),
                signed(p["d5"], " נ״ב"),
                " ".join(ltr(fx.bp(x)) for x in p["daily"]),
                exposure_cells(s["total"])
                + "".join(
                    f'<br><span class="muted">{e(x)}</span>'
                    for x in fx.notes(
                        s["total"],
                        ctx["everyone"],
                        ctx["dates"],
                        lambda f: label(ctx, f),
                    )
                ),
                fx.QUANTITY[s["quantity"][fx.SESSIONS]],
            ]
        )
    table = (
        grid(
            [
                "אג״ח",
                "פתיחה ב־5 ימים",
                "שינוי בכל יום (מהישן לחדש)",
                "בכל הקרנות",
                "כמות באותו זמן",
            ],
            rows,
        )
        if rows
        else "<p>אין פתיחה שניתן לחשב.</p>"
    )
    return (
        f"<details class='block'><summary>פתיחת מרווחים בחמישה ימי מסחר "
        f"({len(rows)}), מהגדולה לקטנה</summary><p class='muted'>אין עדיין סף מאושר "
        f"לשינוי מצטבר, ולכן דבר כאן אינו מסומן. נכנסת לממצאים פתיחה בגובה הסף "
        f"היומי ({ctx['limit']} נ״ב) ומעלה.</p>{table}</details>"
    )


# Government and share issuers are listed only at or above this share of what is
# shown. Companies are all listed: the question there is the debt of each one.
ISSUER_FLOOR = D(8)
ISSUER_TABS = (
    ("ממשלתי", {"012", "013"}),
    ("קונצרני", {"010", "009"}),
    ("מניות", {"001"}),
)


def held_now(ctx, sid):
    """The holding of one security in the funds in scope, not in all the funds."""
    return fx.total(_parts(ctx, ctx["funds"], 0), ctx["funds"], [sid])


def series_cell(ctx, g):
    """Each series of a company that the funds in scope hold, with its share."""
    lines = []
    for sid, s in g["securities"].items():
        if s["kind"] != "bond":
            continue
        t = held_now(ctx, sid)
        if not (t["long"] or t["short"]):
            continue
        series = fx.series_of(s["name"], g["name"]) or s["name"]
        share = t["pct"] if t["long"] else t["pct_short"]
        lines.append(f"{e(series)} · {ltr(fx.pct(share))}")
    return "<br>".join(lines)


def share_cell(x):
    """The share of one fund, or of all of them. A dash where nothing is held."""
    lines = []
    if x["long"]:
        lines.append(ltr(fx.pct(x["pct"])))
    if x["short"]:
        lines.append("שורט " + ltr(fx.pct(x["pct_short"])))
    if x["missing"]:
        lines.append('<span class="muted">חסר</span>')
    return "<br>".join(lines) or "—"


def by_fund(ctx, g, bonds):
    """One issuer: each security the funds hold, against each fund."""
    funds = ctx["funds"]
    parts = _parts(ctx, funds, 0)
    held = {}
    for sid, s in g["securities"].items():
        t = held_now(ctx, sid)
        if (s["kind"] == "bond" or not bonds) and (t["long"] or t["short"]):
            series = bonds and fx.series_of(s["name"], g["name"])
            held[sid] = series or s["name"]

    def row(title, sids):
        cells = [share_cell(fx.total(parts, [f], sids)) for f in funds]
        return [title, *cells, share_cell(fx.total(parts, funds, sids))]

    rows = [row(e(name), [sid]) for sid, name in held.items()]
    if len(rows) > 1:
        rows.append([f"<b>{c}</b>" for c in row("סה״כ", list(held))])
    heads = ["סדרה" if bonds else "נייר", *(e(label(ctx, f)) for f in funds)]
    return grid([*heads, "כל הקרנות"], rows, "lined")


def open_rows(heads, rows, shown=8):
    """A table whose every row opens. `rows` is [(cells, what opens under it)].

    The rows after the first `shown` wait behind one more click.
    """
    cols = f"cols{len(heads)}"
    head = "".join(f"<span>{h}</span>" for h in heads)
    body = [
        '<details class="irow"><summary>'
        + "".join(f"<span>{c}</span>" for c in cells)
        + f"</summary>{inside}</details>"
        for cells, inside in rows
    ]
    first, rest = "".join(body[:shown]), "".join(body[shown:])
    if rest:
        more = len(body) - shown
        first += f'<details class="imore"><summary>עוד {more}</summary>{rest}</details>'
    return f'<div class="itable {cols}"><div class="ihead">{head}</div>{first}</div>'


def largest_first(g):
    """By the size of the holding in the funds in scope, long or short."""
    x = g["scope"]
    return -(x["long"] - x["short"]), g["name"]


def issuer_tabs(ctx):
    """(tab title, table) by the kind of paper. A row opens to the funds."""
    codes = {
        sid: held["code"]
        for part in ctx["hist"]["snaps"].values()
        for sid, held in part["held"].items()
    }
    rows = {title: [] for title, _ in ISSUER_TABS}
    for g in sorted(ctx["issuers"], key=largest_first):
        x = g["scope"]
        held = {
            codes.get(sid)
            for sid, s in g["securities"].items()
            if (t := s.get("total")) and (t["long"] or t["short"])
        }
        # An issuer with bonds and shares is shown once, with its bonds.
        title = next((t for t, wanted in ISSUER_TABS if held & wanted), None)
        debt = title == "קונצרני"
        if not title or not (debt and x["holders"] or (x["pct"] or 0) >= ISSUER_FLOOR):
            continue
        row = [
            f"<b>{e(g['name'])}</b>",
            str(len(x["holders"])),
            exposure_cells(x),
            moved_cell(x, 1),
            moved_cell(x, fx.SESSIONS),
        ]
        if debt:
            row.insert(2, series_cell(ctx, g))
        rows[title].append((row, by_fund(ctx, g, debt)))
    changes = ["שינוי מאתמול", "שינוי 5 ימים"]
    heads = ["מנפיק", "מספר קרנות", "שווי ₪ · אחוז", *changes]
    wide = ["חברה", "מספר קרנות", "סדרות · אחוז", "סה״כ חוב · אחוז", *changes]
    empty = f"<p>אין מנפיק עם {ISSUER_FLOOR}% ומעלה.</p>"
    none = "<p>אין אג״ח קונצרני.</p>"
    return [
        (
            f"{title} ({len(found_)})",
            open_rows(wide if title == "קונצרני" else heads, found_)
            if found_
            else (none if title == "קונצרני" else empty),
        )
        for title, found_ in rows.items()
        # Shares appear only when one of them is large enough.
        if found_ or title != "מניות"
    ]


def holdings_section(ctx):
    html('<span id="sec-holdings"></span>' + bar("החזקות לפי מנפיק"))
    tables = issuer_tabs(ctx)
    for tab, (_, table_) in zip(st.tabs([t for t, _ in tables]), tables):
        with tab:
            html(f'<div class="fx">{table_}</div>')
    html(
        '<div class="fx"><p class="muted">קונצרני: כל החברות, מהחשיפה הגדולה לקטנה, '
        f"אחוז מהתיק. ממשלתי ומניות: מנפיקים מ־{ISSUER_FLOOR}% ומעלה. "
        "לחיצה על שורה פותחת את הפירוט לפי קרן.</p></div>"
    )


OTHER = ("breach", "boundary", "holding", "quality")


def others(ctx):
    """Approved exceptions that are not a finding: limits, weight changes, quality."""
    return [
        x
        for x in ctx["items"]
        if x["category"] in OTHER
        and x["priority"] != "INFO"
        and (x.get("detail") or {}).get("reason") != "missing_calendar"
    ]


def other_exceptions(ctx):
    """Limits, weight changes and data quality, listed apart from the findings."""
    names = {
        h["Security ID"]: h.get("Security Name") or h["Security ID"]
        for h in ctx["s"]["holdings"].values()
    }
    rows = []
    for x in others(ctx):
        if x["category"] == "holding":
            what = f"שינוי משקל {display(D(x['actual']))} נק׳ אחוז"
        elif x["category"] == "quality":
            what = x["text"]
        else:
            what = (
                f"{x['text']}: {display(D(x['actual']))}% "
                f"(גבול {display(D(x['limit']))}%)"
            )
        rows.append(
            [
                e(label(ctx, x["fund"]) if x["fund"] != "—" else "—"),
                e(names.get(x["subject"], x["subject"])),
                e(what),
            ]
        )
    if not rows:
        return ""
    breaches = sum(1 for x in ctx["items"] if x["category"] == "breach")
    head = f"חריגים נוספים: {len(rows)}"
    if breaches:
        head += f", מהם חריגות מגבלה: {breaches}"
    mk = mark("bad", "▲") + " " if breaches else ""
    return (
        f"<details class='block'><summary>{mk}{head} "
        f"</summary>{grid(['קרן', 'נושא', 'מה'], rows)}</details>"
    )


def summary_line(ctx):
    x = summary(ctx)

    def share(value):
        return value * 100 / x["nav"] if value is not None and x["nav"] else None

    def part(title, key):
        value, short = x[key], x[key + "_short"]
        text = f"{title} <b>{ltr(fx.money(value))}</b> ₪ · {ltr(fx.pct(share(value)))}"
        if short:
            text += (
                f" · שורט <b>{ltr(fx.money(short))}</b> ₪ · {ltr(fx.pct(share(short)))}"
            )
        return f"<span>{text}</span>"

    used = sorted({ctx["dates"][f] or "חסר" for f in ctx["funds"]})
    note = " · תאריכים שונים בין הקרנות" if len(used) > 1 else ""
    etf = part("קרנות סל", "etf") if x["etf"] != 0 or x["etf_short"] else ""
    return (
        f'<div class="fx-line"><span>שווי <b>{ltr(fx.money(x["nav"]))}</b> ₪</span>'
        f"{part('אג״ח', 'bond')}{part('מניות', 'equity')}{etf}"
        f"<span>נתונים ליום <b>{ltr(', '.join(used))}</b>{note}</span></div>"
    )


# --------------------------------------------------------- search of one security


def lookup_options(ctx):
    """{security: name} of everything held today, yesterday or five sessions ago."""
    names = {}
    for n in (0, 1, fx.SESSIONS):
        for part in _parts(ctx, ctx["funds"], n).values():
            for sid, held in (part or {}).get("held", {}).items():
                names.setdefault(sid, " ".join(held["name"].split()))
    return dict(sorted(names.items(), key=lambda x: (x[1], x[0])))


def amount(q):
    """A quantity with thousands separators, fractions kept."""
    return "חסר" if q is None else format(q.normalize() if q else D(0), ",f")


def price_move(ctx, sid):
    """Bank price since the previous report, in percent. None when it cannot be read."""
    now, before = _parts(ctx, ctx["funds"], 0), _parts(ctx, ctx["funds"], 1)
    holders = [f for f in ctx["funds"] if now[f] and sid in now[f]["held"]]
    for f in sorted(holders, key=lambda f: ctx["dates"][f], reverse=True):
        a = now[f]["held"][sid]["price"]
        b = before[f]["held"].get(sid, {}).get("price") if before[f] else None
        if a and b:
            return (a / b - 1) * 100
    return None


def lookup_card(ctx, sid, name):
    """One security in all the funds: how much, in which fund, and what moved."""
    parts = {n: _parts(ctx, ctx["funds"], n) for n in (0, 1, fx.SESSIONS)}

    def quantity(f, n):
        part = parts[n][f]
        if part is None:
            return None
        return part["held"][sid]["qty"] if sid in part["held"] else D(0)

    def sides(values):
        """Long and short quantities apart, never netted."""
        long = sum((v for v in values if v > 0), D(0))
        short = sum((v for v in values if v < 0), D(0))
        text = ltr(amount(long))
        return text + (f"<br>שורט {ltr(amount(short))}" if short else "")

    def together(n):
        now = [quantity(f, 0) for f in ctx["funds"]]
        old = [quantity(f, n) for f in ctx["funds"]]
        pairs = [(a, b) for a, b in zip(now, old) if a is None or a or b]
        if any(a is None for a, _ in pairs):
            return fx.QUANTITY[None]
        return fx.QUANTITY[fx.direction(pairs)]

    rows, unknown = [], []
    for f in ctx["funds"]:
        now, one, five = (quantity(f, n) for n in (0, 1, fx.SESSIONS))
        if now is None:
            unknown.append(label(ctx, f))
        if not (now or one or five):
            continue
        x = fx.total({f: parts[0][f]}, [f], [sid])
        rows.append(
            [
                e(label(ctx, f)),
                ltr(amount(now)),
                '<span class="muted">חסר</span>' if now is None else exposure_cells(x),
                signed(difference(now, one)),
                signed(difference(now, five)),
            ]
        )
    total = fx.total(parts[0], ctx["funds"], [sid])
    held = [q for f in ctx["funds"] if (q := quantity(f, 0)) is not None]
    rows.append(
        [
            "<b>כל הקרנות</b>",
            sides(held),
            exposure_cells(total),
            together(1),
            together(fx.SESSIONS),
        ]
    )
    count = len(total["holders"])
    where = {0: "לא מוחזק היום", 1: "בקרן אחת"}.get(count, f"ב־{count} קרנות")
    facts = [f"מוחזק {where}"]
    move = price_move(ctx, sid)
    if move is not None:
        arrow = "▲ " if move > 0 else "▼ " if move < 0 else ""
        sign = "+" if move > 0 else ""
        facts.append(
            f"שער לפי הבנק מאתמול (לא מתואם לחלוקה): {arrow}{ltr(sign + fx.pct(move))}"
        )
    else:
        facts.append("שינוי שער מאתמול: חסר")
    spread = fx.spread_path(ctx["hist"]["spreads"], sid, fx.window(ctx["day"]))
    if (last := spread["values"][-1]) is not None:
        facts.append(
            f"מרווח {ltr(fx.bp(last, False))} נ״ב · מאתמול {signed(spread['d1'])}"
            f" · 5 ימים {signed(spread['d5'])}"
        )
    note = ""
    if unknown:
        note = f'<p class="muted">חסר דוח: {e(", ".join(unknown))}</p>'
    heads = ["קרן", "כמות", "שווי ₪ · אחוז", "כמות מאתמול", "כמות 5 ימים"]
    return (
        f"<h5>{e(name)} · {ltr(e(sid))}</h5><p>{' · '.join(facts)}</p>"
        + grid(heads, rows)
        + note
    )


def lookup_block(ctx):
    """Find any security, whether or not it is among the findings."""
    names = lookup_options(ctx)
    if S.get("find_security") not in names:
        S.pop("find_security", None)
    sid = st.selectbox(
        "חיפוש נייר בכל הקרנות · שם או מספר",
        list(names),
        index=None,
        key="find_security",
        format_func=lambda s: f"{names[s]} · {s}",
        placeholder="הקלד שם או מספר נייר",
    )
    if sid:
        html(f'<div class="fx">{lookup_card(ctx, sid, names[sid])}</div>')


# ---------------------------------------------------------------------- screen


def pick_version():
    if "look" in st.session_state:
        st.session_state["look"] = False
    S.mode = MODES[S.find_version]
    st.query_params["v"] = S.find_version


def controls(path, records):
    ids = [r[0] for r in records]
    if S.get("file_id") not in ids:
        S.file_id = screens.default_report(records)
    if "find_version" not in S:
        asked = st.query_params.get("v")
        # The terminal look is the default.
        S.find_version = asked if asked in VERSIONS else "a"
        if S.get("mode") != MODES[S.find_version]:
            S.mode = MODES[S.find_version]
            st.rerun()
    dated = imports.catalog(path, valuation_labels=True)
    shown = {i: d for i, d, _ in dated}
    order = sorted(shown, key=lambda i: (max(shown[i].split(", ")), i), reverse=True)
    repeated = [d for d in shown.values() if list(shown.values()).count(d) > 1]
    S.find_date = S.file_id
    st.selectbox(
        "תאריך",
        order,
        key="find_date",
        format_func=lambda i: (
            shown[i] + (f" (קובץ {i})" if shown[i] in repeated else "")
        ),
        on_change=lambda: S.__setitem__("file_id", S.find_date),
    )
    return S.file_id


def window_(title, body):
    """A small window that opens on click, already unfolded inside."""
    with st.popover(title, width="stretch"):
        opened = body.replace("<details class='block'>", "<details class='block' open>")
        html(f'<div class="fx">{opened}</div>')


def render(path, records, today=None):
    css = Path(__file__).with_name("findings.css").read_text(encoding="utf-8")
    html(f"<style>{css.replace(chr(10), ' ')}</style>")
    with st.container(key="morning_card"):
        card_screen(path, records, today or date.today())


def compared(ctx, path):
    """(found, text): what the changes are measured against, or what is missing."""
    now = {ctx["dates"][f] for f in ctx["funds"] if ctx["dates"][f]}
    before = {
        fx.back(ctx["dates"][f], 1)
        for f in ctx["funds"]
        if ctx["dates"][f] and (f, fx.back(ctx["dates"][f], 1)) in ctx["hist"]["snaps"]
    }
    if before:
        return (
            True,
            f"השינויים: {', '.join(sorted(now))} מול {', '.join(sorted(before))}",
        )
    saved = {
        d
        for _, dates, _ in imports.catalog(path, valuation_labels=True)
        for d in dates.split(", ")
    }
    missing = ", ".join(sorted({fx.back(d, 1) or "" for d in now}))
    return False, (
        f"אין השוואה: חסר קובץ עם תאריך שיערוך {missing}. "
        f"תאריכי השיערוך השמורים: {', '.join(sorted(saved))}. "
        "התאריך נקרא מתוך הקובץ, לא מהיום שבו התקבל."
    )


# Everything the screen remembers about the reports that are about to be cleared.
FORGET = (
    "file_id",
    "file_fund",
    "find_date",
    "card_fund",
    "card_search",
    "find_security",
)


def clear_all(path):
    if not S.get("clear_sure"):
        S.clear_message = "סמן את תיבת האישור ואז לחץ שוב."
        return
    try:
        clear_reports.clear(path)
    except (ValueError, OSError, sqlite3.Error):
        S.clear_message = "הניקוי נכשל. לא נמחק כלום."
        return
    st.cache_data.clear()
    for key in (*FORGET, "clear_sure"):
        S.pop(key, None)


def clear_box(path):
    with st.expander("ניקוי כל הקבצים"):
        st.caption(
            "מסיר את כל הדוחות מהמסך ואת ההיסטוריה. המגבלות נשארות. "
            "עותק של מה שנוקה נשמר בתיקיית הנתונים, בתיקייה cleared."
        )
        st.checkbox("כן, לנקות את כל הקבצים", key="clear_sure")
        st.button("ניקוי", key="clear_files", on_click=clear_all, args=(path,))
        if message := S.pop("clear_message", None):
            st.warning(message)


def frame(name):
    """One of the three framed sections of the page."""
    return st.container(border=True, key=f"frame_{name}")


def bar(text):
    return f'<div class="fx-line"><span><b>{text}</b></span></div>'


def card_screen(path, records, today):
    """Framed sections, one shape each: a title, a table, a click for detail."""
    with frame("top"):
        head = st.empty()  # filled once the chosen report is read
        ctx = top_section(path, records, today, head)
    with frame("funds"):
        funds_section(ctx)
    with frame("findings"):
        skipped = findings_section(ctx)
    with frame("holdings"):
        holdings_section(ctx)
    with frame("tools"):
        tools_section(ctx, path, skipped)


def top_section(path, records, today, head):
    picker, compared_to = st.columns([1, 3], vertical_alignment="bottom")
    with picker:
        i = controls(path, records)
    newest = screens.default_report(records)
    if i != newest:
        st.warning("מוצג דוח ישן מהאחרון")
        st.button("חזרה לדוח האחרון", on_click=S.__setitem__, args=("file_id", newest))
    version = S.find_version
    html(f'<i class="fx-{version}"></i>')
    ctx = load(path, i, "all", None)
    known, line = compared(ctx, path)
    older = sorted(
        {
            d
            for f in ctx["funds"]
            if (d := fx.back(ctx["dates"][f], fx.SESSIONS) if ctx["dates"][f] else None)
            and (f, d) in ctx["hist"]["snaps"]
        }
    )
    if known and older:
        line += f" · לחמישה ימים מול {', '.join(older)}"
    (compared_to.caption if known else compared_to.warning)(line)
    with head:
        html(nav_line(ctx))
    links = (
        ("sec-funds", "קרנות"),
        ("sec-findings", f"ממצאים ({len(found(ctx))})"),
        ("sec-holdings", "החזקות"),
    )
    anchors = "".join(f'<a href="#{i}" target="_self">{t}</a>' for i, t in links)
    html(f'<div class="fx jump">{anchors}</div>')
    lookup_block(ctx)
    notes_ = []
    if line := first_page.stale_market(ctx):
        notes_.append(line + " · אירועי שוק ומרווחים של יום הדוח לא מוצגים")
    for line in first_page.reliability(ctx, today)["old"]:
        if "האחזקות" in line or "חסר הדוח" in line:
            notes_.append(line)
    notes_ += absent_lines(ctx)
    if notes_:
        with st.popover(f"⚠ הערות על הנתונים ({len(notes_)})"):
            for line in notes_:
                st.warning(line)
    return ctx


def funds_section(ctx):
    """Breaches first, then one row per fund."""
    limits = fund_limits.load(ctx["path"])
    html('<span id="sec-funds"></span>' + bar("הקרנות"))
    for row in breaches(ctx, limits):
        st.error(breach_line(ctx, row))
    checked, state = limits_state(ctx, limits)
    (st.caption if checked else st.info)(state)
    html(f'<div class="fx">{funds_table(ctx, limits)}</div>')
    source = "" if ctx["market"]["state"] == "ok" else "לפי קובץ הבנק בלבד · "
    st.caption(
        source
        + "חשיפה לפי דיווח הבנק בקובץ. המגבלות הן שלך; זו בדיקה פנימית ולא אישור ציות."
    )


def findings_section(ctx):
    """Returns what could not be checked, for its window among the tools."""
    version, limits = S.find_version, fund_limits.load(ctx["path"])
    items = found(ctx)
    html('<span id="sec-findings"></span>' + bar(f"ממצאים ({len(items)})"))
    skipped = not_checked(ctx)
    if all(any((f, c) in limits for c, _ in fund_limits.KINDS) for f in ctx["funds"]):
        skipped = [x for x in skipped if x != "מגבלות מדיניות"]
    if not items:
        extra = len(others(ctx))
        text = "אין ממצאים."
        if extra:
            text += f" יש {extra} חריגים אחרים, בחלון למטה."
        if skipped:
            text += f" לא נבדק: {len(skipped)} דברים, בחלון למטה."
            if any("חסר הדוח" in x for x in skipped):
                text += " בהם: חסר הדוח הקודם."
        else:
            text += " הכול נבדק."
        st.info(text)
    if items:
        kind = st.radio(
            "ממצאים",
            list(KINDS),
            format_func=KINDS.get,
            key="find_kind",
            horizontal=True,
            label_visibility="collapsed",
        )
        items = [g for g in items if of_kind(g, kind)]
        if not items:
            st.info(f"אין ממצאים בסוג {KINDS[kind]}.")
    if items:
        findings_table(ctx, items, version)
    if any(x.get("bank") for g in items for x in g["events"]):
        html(
            '<div class="fx"><p class="muted">שינויי מחיר לפי שער הבנק, '
            "לא מתואמים לפיצול או חלוקה.</p></div>"
        )
    return skipped


def tools_section(ctx, path, skipped):
    html(bar("כלים"))
    windows = []
    if other := other_exceptions(ctx):
        windows.append((f"חריגים ({len(others(ctx))})", other))
    if ctx["hist"]["spreads"]:
        windows.append(("מרווחים", openings_block(ctx)))
    if skipped:
        lines = "".join(f"<li>{e(x)}</li>" for x in skipped)
        windows.append(
            (
                f"לא נבדק ({len(skipped)})",
                (
                    f"<details class='block'><summary>מה לא נבדק ({len(skipped)})"
                    f"</summary><ul>{lines}</ul></details>"
                ),
            )
        )
    # One look: the design picker is hidden.
    html("<style>.st-key-look{display:none}</style>")
    columns = st.columns(len(windows) + 1)
    for column, (title, body) in zip(columns, windows):
        with column:
            window_(title, body)
    with (
        columns[-1],
        st.popover("⚙ עיצוב", width="stretch", key="look", on_change="rerun"),
    ):
        st.radio(
            "גרסת עיצוב",
            list(VERSIONS),
            format_func=VERSIONS.get,
            key="find_version",
            on_change=pick_version,
        )
    clear_box(path)
