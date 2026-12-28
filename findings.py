"""Findings: what happened, how much is held, and where else it touches.

Connects figures that already exist: bank quantities and values, the approved market
events, and the spreads saved per day. Two things are new: exposures of one issuer are
added across funds (long and short separately, never netted), and a spread is also
compared with the one five sessions earlier. Decimal only. Missing is never zero and
is never filled in.
"""

import re
import sqlite3
from decimal import Decimal as D
from decimal import localcontext
from itertools import pairwise

import imports
import morning as mo
import rights
from financial import calendar as cal
from financial.issuers import identify
from financial.metrics import context, display

LIMIT = 7
SESSIONS = 5
# Approved 25.12: a change of quantity alone is a finding only from this share of a
# fund. New and sold securities always are.
TRADE_FLOOR = D("0.25")
# Composition by the bank's asset code; every other code is "other".
GROUPS = (
    ("corporate", "אג״ח קונצרניות", ("010",)),
    ("government", "אג״ח ממשלתיות ומק״מ", ("012", "013")),
    ("equity", "מניות", ("001",)),
    ("open", "אג״ח אחרות", ("009",)),
    ("etf", "קרנות סל", ("051",)),
    ("other", "ניירות אחרים", ()),
)
EXPECTED = (ValueError, KeyError, TypeError, ArithmeticError, sqlite3.Error, OSError)
NAMES_OF_COUNT = {2: "בשתי קרנות", 3: "בשלוש קרנות", 4: "בארבע קרנות"}


def back(day, n):
    """The n-th trading session before the day. None when the calendar does not say."""
    c = cal.calendar()
    for _ in range(n):
        if day is None:
            return None
        try:
            day = cal.previous(day, c)
        except ValueError:
            return None
    return day


def window(day):
    """The day and the five sessions before it, oldest first."""
    return [back(day, n) for n in range(SESSIONS, -1, -1)]


# --------------------------------------------------------------------- history


def _fund_part(snapshot, fund):
    held = {}
    for h in snapshot["holdings"].values():
        if h["Fund ID"] != fund or D(h["Quantity"]) == 0:
            continue
        sid = h["Security ID"]
        value, weight = h.get("Market Value in ILS"), h.get("Weight in Total Fund")
        held[sid] = {
            "name": h.get("Security Name") or sid,
            "code": h.get("asset_code"),
            # The bank's code is enough; a file with holdings only has no market tabs.
            "corporate": h.get("asset_code") == "010"
            or snapshot["market"].get(sid, {}).get("source") == "Bonds",
            "price": D(h["Price"]) if h.get("Price") is not None else None,
            "qty": D(h["Quantity"]),
            "value": None if value is None else D(value),
            "weight": None if weight is None else D(weight),
        }
    nav = snapshot["reconciliation"][fund].get("nav")
    fund_name = next(
        (
            h["Fund Name"]
            for h in snapshot["holdings"].values()
            if h["Fund ID"] == fund and h.get("Fund Name")
        ),
        None,
    )
    return {"held": held, "nav": None if nav is None else D(nav), "name": fund_name}


def history_start(dates, day):
    """Five sessions before the oldest fund date of the report, not before `day`."""
    oldest = min((d for d in dates if d), default=day)
    return back(oldest, SESSIONS) or oldest


def history(path, report, day):
    """Holdings per fund and date, and spreads per security and day, up to `day`.

    A later import of the same date replaces an earlier one. A report that does not
    verify is skipped, so its figures show as missing.
    """
    with imports.closing(imports.connect_ro(path)) as db:
        own = imports.manifest(db, report).get("fund_dates", {})
    first = history_start(own.values(), day)
    snaps, spreads, skipped = {}, {}, 0
    unread = {}  # report id: a fixed code saying why it could not be read
    for i in sorted(r[0] for r in imports.catalog(path)):
        try:
            with imports.closing(imports.connect_ro(path)) as db:
                dates = imports.manifest(db, i).get("fund_dates", {})
            if i != report and not any(first <= d <= day for d in dates.values()):
                continue
            _, _, data, _ = imports.replay(path, i)
            snapshot = data[max(data)]
            for fund, date in snapshot.get("fund_dates", {}).items():
                if date > day or snapshot["reconciliation"][fund].get("blocked"):
                    continue
                rows = snapshot.get("reported", {}).get(fund, {})
                snaps[fund, date] = {
                    **_fund_part(snapshot, fund),
                    # The bank's own exposure to equities, bonds and currency.
                    "exposure": {
                        code: None if x.get("K") is None else D(x["K"])
                        for code, x in rows.items()
                        if code in ("319", "320", "326")
                    },
                }
            b = mo.base(path, i)
            if "mapping" not in b:
                continue
            for observed, obs in mo.history(path, b).items():
                if not first <= observed <= day or not mo.bound_to(b, obs):
                    continue
                for sid, role in b["ids"].items():
                    if role != "Bonds" or sid in b.get("unresolved", ()):
                        continue
                    at = mo.FIELDS[role].index("InterpolatedCorporationDiff")
                    value = obs["rows"][sid][at]
                    if value is not None:
                        spreads[sid, observed] = D(value) * 100
        except EXPECTED as exc:
            skipped += 1
            code = str(exc).split(" ", 1)[0]
            # Only our own fixed codes are shown; anything else may carry values.
            known = code.isascii() and code.replace("_", "").isalpha()
            unread[i] = code if known else type(exc).__name__
    return {"snaps": snaps, "spreads": spreads, "skipped": skipped, "unread": unread}


# ------------------------------------------------------------------- the facts


# Ways the bank writes a series besides "<company> אגח <letters>". Exact names only:
# a shortened or differently spelled company name stays a company of its own.
SERIES = (
    r"(?P<series>\d{1,3})(?P<company>\D.*?) אגח",
    r"(?P<company>.+?) 'אגח (?P<series>[א-ת]{1,2})",
    r"(?P<company>.+?) אג (?P<series>[א-ת]{1,2})",
)


def company(name):
    """(company, series) of a corporate bond name, or (None, "")."""
    name = " ".join((name or "").split())
    if issuer := identify(name):
        return issuer, name.rsplit(" ", 1)[-1]
    for pattern in SERIES:
        if match := re.fullmatch(pattern, name):
            return match["company"].strip(), match["series"]
    return None, ""


def _security(held):
    """Group key, issuer name and kind of one security."""
    name = " ".join(held["name"].split())
    if held["corporate"]:
        issuer = company(held["name"])[0]
        if issuer:
            return ("issuer", issuer), issuer, "bond"
        return ("name", name), name, "bond"
    if held["code"] == "001":
        # Linked to bonds only when the names are identical.
        return ("issuer", name), name, "equity"
    return ("name", name), name, "other"


def series_of(name, issuer):
    """The series letters of a bond name, "" when the name does not carry them."""
    found, series = company(name)
    return series if found == issuer else ""


def total(parts, funds, securities):
    """Long and short sums over funds. `parts` is {fund: snapshot part or None}.

    A fund with no report, or a held security with no value, is listed as missing and
    the sum covers only the rest. Percent: the bank's own weights for one fund, value
    over the combined NAV for several.
    """
    long = short = D(0)
    weight_long = weight_short = D(0)
    missing, holders, weights_known = [], [], True
    for f in funds:
        part = parts.get(f)
        if part is None:
            missing.append(f)
            continue
        rows = [part["held"][s] for s in securities if s in part["held"]]
        if not rows:
            continue
        holders.append(f)
        if any(r["value"] is None for r in rows):
            missing.append(f)
            continue
        for r in rows:
            if r["value"] >= 0:
                long += r["value"]
                weight_long += r["weight"] or 0
            else:
                short += r["value"]
                weight_short += r["weight"] or 0
            weights_known = weights_known and r["weight"] is not None
    navs = [parts[f]["nav"] if parts.get(f) else None for f in funds]
    if len(funds) == 1:
        pct = weight_long if weights_known and not missing else None
        pct_short = weight_short if weights_known and not missing else None
    else:
        nav = None if None in navs else sum(navs, D(0))
        pct = long * 100 / nav if nav and not missing else None
        pct_short = short * 100 / nav if nav and not missing else None
    return {
        "long": long,
        "short": short,
        "pct": pct,
        "pct_short": pct_short,
        "missing": missing,
        "holders": holders,
    }


def direction(pairs):
    """up, down, flat, mixed or None, from (quantity now, quantity before) pairs."""
    up = down = False
    for now, before in pairs:
        if before is None:
            return None
        if now * before < 0:
            return "mixed"
        up = up or abs(now) > abs(before)
        down = down or abs(now) < abs(before)
    return "mixed" if up and down else "up" if up else "down" if down else "flat"


def _quantity(part, sid):
    """Quantity in one report: None without a report, zero when not held in it."""
    if part is None:
        return None
    return part["held"][sid]["qty"] if sid in part["held"] else D(0)


def traded(parts, funds, sid):
    """Value bought or sold since the previous report, and whether it reaches the floor.

    A change whose value or NAV is unknown counts as reaching it: nothing is hidden
    for lack of data.
    """
    total_value, major = D(0), False
    for f in funds:
        now, before = parts[0][f], parts[1][f]
        if not now or not before:
            continue
        a, b = now["held"].get(sid), before["held"].get(sid)
        moved = (a["qty"] if a else 0) - (b["qty"] if b else 0)
        if not moved:
            continue
        side = a or b
        if side["value"] is None or not now["nav"]:
            major = True
            continue
        value = abs(moved * side["value"] / side["qty"])
        total_value += value
        major = major or value * 100 / now["nav"] >= TRADE_FLOOR
    return total_value, major


def mix(parts, funds):
    """(combined NAV, {group: (long, short) or None}). None when a fund is missing.

    Long and short are never netted. A security with no value voids its group.
    """
    if any(parts.get(f) is None or parts[f]["nav"] is None for f in funds):
        return None
    named = {c for _, _, codes in GROUPS for c in codes}
    out = {}
    for key, _, codes in GROUPS:
        values = [
            h["value"]
            for f in funds
            for h in parts[f]["held"].values()
            if (h["code"] in codes if codes else h["code"] not in named)
        ]
        out[key] = (
            None
            if any(v is None for v in values)
            else (
                sum((v for v in values if v >= 0), D(0)),
                sum((v for v in values if v < 0), D(0)),
            )
        )
    return sum((parts[f]["nav"] for f in funds), D(0)), out


def bank_move(parts, funds, dates, sid, limits):
    """A price move read from two bank reports, when it reaches the daily threshold.

    Only for equities and bonds. Dividends, coupons and splits are not adjusted.
    The newest reports that hold the security decide, so an older fund neither hides
    a move nor brings back an old one.
    """
    holders = [f for f in funds if parts[0][f] and sid in parts[0][f]["held"]]
    newest = max((dates[f] for f in holders), default=None)
    for f in (f for f in holders if dates[f] == newest):
        now, before = parts[0][f], parts[1][f]
        a = now["held"].get(sid) if now else None
        b = before["held"].get(sid) if before else None
        if not a or not b:
            continue
        limit = limits.get(a["code"])
        if limit is None or not a.get("price") or not b.get("price"):
            continue
        value = (a["price"] / b["price"] - 1) * 100
        return (value, "%", limit) if abs(value) >= limit else None
    return None


def spread_path(spreads, sid, days):
    """Spread per day of the window, and the daily changes. Holes stay holes."""
    values = [spreads.get((sid, d)) if d else None for d in days]
    daily = [None if a is None or b is None else b - a for a, b in pairwise(values)]
    first, last = values[0], values[-1]
    return {
        "days": days,
        "values": values,
        "daily": daily,
        "d1": daily[-1],
        "d5": None if first is None or last is None else last - first,
    }


def build(funds, everyone, dates, day, hist, hits, spread_limit, price_limits=None):
    """Issuers of the funds in scope, each with its events, exposure and history.

    funds: scope. everyone: every fund of the report. dates: valuation date per fund.
    day: the report's market day. hits: {security: {reason: (value, unit, limit)}}
    from the approved thresholds, empty when the market day is not the report's day.
    """
    with localcontext(context()):
        return _build(
            funds, everyone, dates, day, hist, hits, spread_limit, price_limits
        )


def _build(funds, everyone, dates, day, hist, hits, spread_limit, price_limits):
    snaps = hist["snaps"]

    def at(f, n):
        date = back(dates[f], n) if dates.get(f) else None
        return snaps.get((f, date)) if date else None

    parts = {n: {f: at(f, n) for f in everyone} for n in range(SESSIONS + 1)}
    days = window(day)
    groups = {}
    compared = (0, 1, SESSIONS)
    for n in compared:
        for part in parts[n].values():
            for sid, held in (part or {}).get("held", {}).items():
                if held["code"] == rights.CODE:
                    continue  # counted in the fund's value, never a finding
                key, issuer, kind = _security(held)
                g = groups.setdefault(key, {"name": issuer, "securities": {}})
                g["securities"].setdefault(sid, {"name": held["name"], "kind": kind})
    out = []
    for key, g in groups.items():
        sids = sorted(g["securities"])
        bonds = [s for s in sids if g["securities"][s]["kind"] == "bond"]
        equities = [s for s in sids if g["securities"][s]["kind"] == "equity"]
        held_now = {
            s: [f for f in funds if parts[0][f] and s in parts[0][f]["held"]]
            for s in sids
        }
        held_before = {
            s: [f for f in funds if parts[1][f] and s in parts[1][f]["held"]]
            for s in sids
        }
        if not any(held_now.values()) and not any(held_before.values()):
            continue
        # Bonds lead only where the funds in scope hold or just held one.
        own_bonds = any(held_now[s] or held_before[s] for s in bonds)
        main = bonds if own_bonds else [s for s in sids if s not in bonds]
        linked = equities if own_bonds else []
        events = []
        swapped = D(0)  # value of securities bought new or sold out
        paths = {s: spread_path(hist["spreads"], s, days) for s in bonds}
        for s in sids:
            name = g["securities"][s]["name"]
            if held_now[s]:
                for reason, (value, unit, limit) in hits.get(s, {}).items():
                    events.append(
                        {
                            "type": reason,
                            "sid": s,
                            "name": name,
                            "value": value,
                            "unit": unit,
                            "limit": limit,
                        }
                    )
            if (
                held_now[s]
                and price_limits
                and "price" not in hits.get(s, {})
                and (move := bank_move(parts, everyone, dates, s, price_limits))
            ):
                value, unit, limit = move
                events.append(
                    {
                        "type": "price",
                        "sid": s,
                        "name": name,
                        "value": value,
                        "unit": unit,
                        "limit": limit,
                        "bank": True,
                    }
                )
            if held_now[s] and s in paths:
                p = paths[s]
                if p["d5"] is not None and p["d5"] >= spread_limit:
                    known = all(x is not None for x in p["daily"])
                    events.append(
                        {
                            "type": "open",
                            "sid": s,
                            "name": name,
                            "value": p["d5"],
                            "limit": spread_limit,
                            "slow": known
                            and all(abs(x) < spread_limit for x in p["daily"]),
                            "holes": not known,
                        }
                    )
            # Quantity against the previous report, only where both reports exist.
            pairs = [
                (_quantity(parts[0][f], s), _quantity(parts[1][f], s))
                for f in funds
                if parts[0][f] and parts[1][f]
                if f in held_now[s] or f in held_before[s]
            ]
            if not pairs:
                continue
            before = bool(held_before[s])
            now = bool(held_now[s])
            unknown = any(parts[1][f] is None for f in funds)
            change = (
                "sold"
                if before and not now
                else "new"
                if now and not before and not unknown
                else direction(pairs)
            )
            if change == "flat":
                continue
            value, major = traded(parts, funds, s)
            event = {"type": change, "sid": s, "name": name}
            if change in ("new", "sold"):
                swapped += value
            elif not major:
                event["minor"] = True  # shown beside other news, never on its own
            events.append(event)
        securities = {}
        for s in sids:
            rows = {}
            for f in everyone:
                if not any(parts[n][f] and s in parts[n][f]["held"] for n in compared):
                    continue
                row = {}
                for n in compared:
                    part = parts[n][f]
                    held = None if part is None else part["held"].get(s)
                    row[n] = {
                        "report": part is not None,
                        "qty": _quantity(part, s),
                        "value": held["value"]
                        if held
                        else None
                        if part is None
                        else D(0),
                        "weight": held["weight"]
                        if held
                        else None
                        if part is None
                        else D(0),
                    }
                rows[f] = row
            securities[s] = {
                **g["securities"][s],
                "funds": rows,
                "spread": paths.get(s),
                "total": total(parts[0], everyone, [s]),
                "quantity": {
                    n: direction(
                        [
                            (_quantity(parts[0][f], s), _quantity(parts[n][f], s))
                            for f in everyone
                            if parts[0][f] and f in rows
                        ]
                    )
                    for n in (1, SESSIONS)
                },
            }

        def moves(n, scope, ids):
            pairs = [
                (_quantity(parts[0][f], s), _quantity(parts[n][f], s))
                for f in scope
                if parts[0][f]
                for s in ids
                if s in parts[0][f]["held"]
                or (parts[n][f] and s in parts[n][f]["held"])
                or not parts[n][f]
            ]
            return direction(pairs) if pairs else None

        def exposure(scope, ids):
            now = total(parts[0], scope, ids)
            out = {**now, "change": {}, "change_short": {}, "quantity": {}}
            for n in (1, SESSIONS):
                then = total(parts[n], scope, ids)
                for key, side in (("change", "pct"), ("change_short", "pct_short")):
                    a, b = now[side], then[side]
                    out[key][n] = None if None in (a, b) else a - b
                out["quantity"][n] = moves(n, scope, ids)
            return out

        in_scope = exposure(funds, main)
        gross = in_scope["long"] - in_scope["short"]
        if linked:
            extra = total(parts[0], funds, linked)
            gross += extra["long"] - extra["short"]
        out.append(
            {
                "key": key,
                "name": g["name"],
                "kind": "bond" if own_bonds else g["securities"][main[0]]["kind"],
                "bonds_elsewhere": None
                if own_bonds or not bonds
                else total(parts[0], everyone, bonds),
                "exception": any(
                    e["type"] in ("spread", "price", "yield") for e in events
                ),
                "events": events,
                "main": main,
                "linked": linked,
                "securities": securities,
                "scope": in_scope,
                "everywhere": exposure(everyone, main),
                "equity_scope": total(parts[0], funds, linked) if linked else None,
                "gross": gross,
                "rank": rank(events, gross, swapped),
                "funds": {f: exposure([f], main) for f in everyone},
                "share": [
                    x["pct"]
                    for x in (
                        total(parts[n], funds, main) for n in range(SESSIONS, -1, -1)
                    )
                ],
            }
        )
    out.sort(key=lambda x: (*x["rank"], x["name"]))
    return out


def rank(events, gross, swapped):
    """Exceptions, then spread openings, then the rest. Larger first in each."""
    kinds = {e["type"] for e in events}
    if kinds & {"spread", "price", "yield"}:
        return 0, -gross
    if "open" in kinds:
        return 1, -gross
    return 2, -max(gross, swapped)


def is_finding(issuer):
    return any(not e.get("minor") for e in issuer["events"])


def openings(issuers):
    """Every bond whose spread widened over five sessions, widest first."""
    out = [
        (g, sid, s)
        for g in issuers
        for sid, s in g["securities"].items()
        if s["spread"] and s["spread"]["d5"] is not None and s["spread"]["d5"] > 0
    ]
    out.sort(key=lambda x: (-x[2]["spread"]["d5"], x[1]))
    return out


# ------------------------------------------------------------------- sentences


def money(x):
    return "חסר" if x is None else format(x.quantize(D(1)), ",f")


def pct(x):
    return "חסר" if x is None else f"{display(x)}%"


def bp(x, sign=True):
    if x is None:
        return "חסר"
    text = format(x.normalize() if x else D(0), "f")
    return ("+" if sign and x > 0 else "") + text


def _join(names):
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " ו־" + names[-1]


def _of(g, sid, prefix):
    """ "אורן (סדרה יג)" for a bond series, the security name otherwise."""
    name = g["securities"][sid]["name"]
    series = series_of(name, g["name"])
    if series:
        return f"{prefix}{g['name']} (סדרה {series})"
    return prefix + name


# Which event speaks for an issuer: the first of these that it has.
ORDER = ("spread", "price", "yield", "open", "new", "sold", "up", "down", "mixed")


def headline(g):
    return min(g["events"], key=lambda e: (ORDER.index(e["type"]), e["sid"]))


def happened(g):
    """The events of one issuer as (tone, arrow, sentence). Tone: bad, good or plain."""
    out = []
    kinds = {sid: s["kind"] for sid, s in g["securities"].items()}
    daily_spread = {e["sid"] for e in g["events"] if e["type"] == "spread"}
    for e in sorted(g["events"], key=lambda e: (ORDER.index(e["type"]), e["sid"])):
        sid, kind, value = e["sid"], e["type"], e.get("value")
        if kind == "spread":
            up = value > 0
            text = (
                f"המרווח של {_of(g, sid, '')} {'עלה' if up else 'ירד'} חריג: "
                f"{bp(value)} נ״ב ביום"
            )
            out.append(("bad" if up else "good", "▲" if up else "▼", text))
        elif kind == "price":
            up = value > 0
            subject = (
                f"מחיר המניה של {g['name']}"
                if kinds[sid] == "equity"
                else f"מחיר {_of(g, sid, '')}"
            )
            text = f"{subject} {'עלה' if up else 'ירד'} {pct(abs(value))}"
            out.append(("good" if up else "bad", "▲" if up else "▼", text))
        elif kind == "yield":
            up = value > 0
            text = (
                f"התשואה של {_of(g, sid, '')} {'עלתה' if up else 'ירדה'} "
                f"ב־{bp(abs(value), False)} נ״ב ביום"
            )
            out.append(("bad" if up else "good", "▲" if up else "▼", text))
        elif kind == "open":
            # A bond with a daily event has its five days on the connecting line.
            if sid in daily_spread:
                continue
            text = (
                f"המרווח של {_of(g, sid, '')} נפתח ב־{bp(value, False)} נ״ב "
                f"בחמישה ימי מסחר"
            )
            if e["holes"]:
                text += " (חסר יום בדרך)"
            elif e["slow"]:
                text += f", בלי להגיע לסף היומי ({e['limit']}) באף יום"
            out.append(("bad", "▲", text))
        else:
            share = kinds[sid] == "equity"
            label = f"המניה של {g['name']}" if share else _of(g, sid, "")
            amount = "כמות" if share else "הכמות של"
            words = {
                "new": ("＋", f"נייר חדש: {label}"),
                "sold": ("－", f"נמכר: {label}"),
                "up": ("↑", f"{amount} {label} גדלה"),
                "down": ("↓", f"{amount} {label} קטנה"),
                "mixed": ("↕", f"{amount} {label} גדלה בקרן אחת וקטנה באחרת"),
            }
            arrow, text = words[kind]
            out.append(("plain", arrow, text))
    return out


def _sum_text(x, of):
    """One exposure: long, and short beside it when there is one. Never netted."""
    parts = []
    if x["long"] or not x["short"]:
        parts.append(f"{pct(x['pct'])} {of} ({money(x['long'])} ₪)")
    if x["short"]:
        parts.append(f"שורט {pct(x['pct_short'])} {of} ({money(x['short'])} ₪)")
    return " ועוד ".join(parts)


def notes(x, funds, dates, label):
    """What stands next to a sum: missing data and different dates."""
    out = []
    if x["missing"]:
        out.append("הסכום חלקי, חסר נתון ב" + _join([label(f) for f in x["missing"]]))
    used = {dates.get(f) for f in x["holders"]}
    if len(funds) > 1 and len(used) > 1:
        out.append(
            "תאריכים שונים: "
            + ", ".join(f"{label(f)} {dates.get(f) or 'חסר'}" for f in x["holders"])
        )
    return out


def holding(g, funds, everyone, dates, label, absent=()):
    """How much is held, and where else: two sentences."""
    one = len(funds) == 1
    x = g["scope"]
    series = [
        series_of(g["securities"][s]["name"], g["name"])
        for s in g["main"]
        if any(
            g["securities"][s]["funds"].get(f, {}).get(0, {}).get("qty") for f in funds
        )
    ]
    series = [s for s in series if s]
    of = "מהקרן" if one else "מכל הקרנות יחד"
    if not x["holders"]:
        first = "לא מוחזקת עוד " + ("בקרן הזו." if one else "באף קרן.")
    else:
        if g["kind"] == "equity":
            what = "כמניה,"
        elif len(series) > 1:
            what = "בסדרות " + _join(series) + ", יחד"
        elif series:
            what = f"בסדרה {series[0]},"
        else:
            what = ""
        where = ""
        if not one:
            where = ", " + (
                NAMES_OF_COUNT.get(len(x["holders"]), f"ב־{len(x['holders'])} קרנות")
                if len(x["holders"]) > 1
                else "רק ב" + label(x["holders"][0])
            )
        first = f"מוחזקת {what} {_sum_text(x, of)}{where}.".replace("  ", " ")
        extra = notes(x, funds, dates, label)
        if extra:
            first += " (" + " · ".join(extra) + ")"
    elsewhere = []
    if g["linked"] and g["equity_scope"]["holders"]:
        elsewhere.append(f"גם מניה: {_sum_text(g['equity_scope'], of)}")
    elif g["kind"] == "bond":
        elsewhere.append("מניה של המנפיק: לא זוהתה")
    elif g["kind"] == "equity":
        other = g["bonds_elsewhere"]
        if other and other["holders"]:
            elsewhere.append(
                "אג״ח של המנפיק, בכל הקרנות יחד: " + _sum_text(other, "מסך הקרנות")
            )
        else:
            elsewhere.append("אג״ח של המנפיק: לא זוהה")
    if one:
        others = [f for f in g["everywhere"]["holders"] if f != funds[0]]
        if others:
            count = {1: "בעוד קרן אחת", 2: "בעוד שתי קרנות", 3: "בעוד שלוש קרנות"}
            where = count.get(len(others), f"בעוד {len(others)} קרנות")
            text = (
                f"וגם {where}: בכל הקרנות יחד "
                f"{_sum_text(g['everywhere'], 'מסך הקרנות')}"
            )
            extra = notes(g["everywhere"], everyone, dates, label)
            if extra:
                text += " (" + " · ".join(extra) + ")"
            elsewhere.append(text)
        elif x["holders"]:
            where = "בקרנות אחרות שבקובץ" if absent else "בקרנות אחרות"
            elsewhere.append("לא מוחזקת " + where)
    return first, ". ".join(elsewhere) + "."


QUANTITY = {
    "up": "הכמות גדלה",
    "down": "הכמות קטנה",
    "flat": "הכמות לא השתנתה",
    "mixed": "הכמות גדלה בחלק וקטנה בחלק",
    None: "שינוי הכמות: חסר דוח",
}


def since(g):
    """One line: how the share held and the quantity moved, one day and five."""
    change = [g["scope"]["change"][n] for n in (1, SESSIONS)]
    day, week = (
        "חסר" if x is None else f"{'+' if x > 0 else ''}{display(x)} נק׳ אחוז"
        for x in change
    )
    one, five = (QUANTITY[g["scope"]["quantity"][n]] for n in (1, SESSIONS))
    quantity = one if one == five else f"מאתמול {one}, בחמישה ימים {five}"
    part = " באג״ח" if g["linked"] else ""
    short = ""
    moved = g["scope"]["change_short"]
    if g["scope"]["short"] or any(moved.values()):
        a, b = (
            "חסר" if x is None else f"{display(x)} נק׳ אחוז"
            for x in (moved[1], moved[SESSIONS])
        )
        short = f" · בשורט: {a} מאתמול, {b} בחמישה ימים"
    return f"שיעור האחזקה{part}: {day} מאתמול, {week} בחמישה ימים{short} · {quantity}"


def connected(g, everyone, dates, label):
    """Spread widening, the exposure in all funds, and the quantity at the same time."""
    out = []
    for e in g["events"]:
        if e["type"] not in ("open", "spread") or e["value"] <= 0:
            continue
        s = g["securities"][e["sid"]]
        path = s["spread"]
        if e["type"] == "spread" and any(
            o["type"] == "open" and o["sid"] == e["sid"] for o in g["events"]
        ):
            continue
        n = SESSIONS if e["type"] == "open" else 1
        span = "בחמשת הימים" if n == SESSIONS else "מאתמול"
        t = s["total"]
        grown = path["d5"] if n == SESSIONS else path["d1"]
        out.append(
            f"{_of(g, e['sid'], '')}: מרווח {bp(grown)} נ״ב {span}, "
            f"{_sum_text(t, 'מכל הקרנות')}, {QUANTITY[s['quantity'][n]]}"
            + "".join(f" ({x})" for x in notes(t, everyone, dates, label))
        )
    return out
