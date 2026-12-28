"""Separate long and short analytics using full-fund weights."""

from collections import defaultdict
from decimal import Decimal as D

from .metrics import number, ratio


def weighted(rows, field, unit):
    total = covered = numerator = D(0)
    excluded = []
    for sid, h, m in rows:
        value = abs(h["value"])
        total += value
        x = number(m, field)
        if x is None:
            excluded.append(sid)
        else:
            numerator += x * value
            covered += value
    return dict(
        status="UNAVAILABLE" if not covered else "PARTIAL" if excluded else "VALID",
        reason="zero_denominator"
        if not total
        else "missing_input"
        if excluded
        else None,
        source=field,
        unit=unit,
        total=total,
        covered=covered,
        coverage_pct=ratio(100 * covered, total)["display"] if total else None,
        included=len(rows) - len(excluded),
        candidates=len(rows),
        excluded=excluded,
        **(
            ratio(numerator, covered)
            or {"numerator": numerator, "denominator": covered, "display": None}
        ),
    )


def group(rows):
    result = dict(
        ids=[s for s, _, _ in rows],
        weight=sum(h["weight"] for _, h, _ in rows),
        duration=weighted(rows, "Gross Duration", "years"),
        **{"yield": weighted(rows, "Gross Holding Yield", "%")},
    )
    corporate = [r for r in rows if r[2]["source"] == "Bonds"]
    if corporate:
        result["spread"] = weighted(corporate, "Government Spread", "bp")
    return result


def side_summary(rows, long):
    bonds = defaultdict(list)
    sectors = defaultdict(lambda: D(0))
    equities = {}
    missing = []
    for sid, h, m in rows:
        source = m.get("source")
        if source == "Equities":
            sector = m.get("Sector")
            if sector:
                sectors[sector] += h["weight"]
            equities[sid] = {
                "weight": h["weight"],
                "sector": sector,
                "pe": number(m, "P/E"),
                "pb": number(m, "P/B"),
            }
        elif source in ("Bonds", "Government"):
            keys = ["all", source, "link:" + (m.get("Linkage Type") or "missing")]
            if source == "Bonds":
                keys.append("rating:" + (m.get("Unified Rating") or "missing"))
            for k in keys:
                bonds[k].append((sid, h, m))
        else:
            missing.append(sid)
    eq = {
        "sectors": dict(sectors),
        "country": None,
        "holdings": equities,
        "missing_sector": [s for s, v in equities.items() if not v["sector"]],
        "weight": sum((v["weight"] for v in equities.values()), D(0))
        if equities
        else None,
    }
    if long:
        ordered = sorted(equities, key=lambda s: (-equities[s]["weight"], s))
        for n in (5, 10):
            ids = ordered[:n]
            eq[f"top{n}"] = {
                "ids": ids,
                "weight": sum(equities[s]["weight"] for s in ids) if ids else None,
                "status": "UNAVAILABLE"
                if not ids
                else "PARTIAL"
                if missing
                else "VALID",
            }
    return {
        "equities": eq,
        "bonds": {k: group(v) for k, v in bonds.items()},
        "unclassified": missing,
        "status": "PARTIAL" if missing else "VALID",
    }


def analytics(positions, market, funds):
    buckets = {f: {"LONG": [], "SHORT": []} for f in funds}
    for h in positions.values():
        if h["quantity"]:
            sid = h["security"]
            side = "LONG" if h["quantity"] > 0 else "SHORT"
            buckets[h["fund"]][side].append((sid, h, market.get(sid, {})))
    return {
        f: {s: side_summary(rows, s == "LONG") for s, rows in sides.items()}
        for f, sides in buckets.items()
    }


def sector_change(now, prior):
    changes = {}
    for f, sides in now.items():
        changes[f] = {}
        for side, current in sides.items():
            previous = prior[f][side]
            a, b = current["equities"], previous["equities"]
            incomplete = any(
                (
                    current["unclassified"],
                    previous["unclassified"],
                    a["missing_sector"],
                    b["missing_sector"],
                )
            )
            changes[f][side] = {
                s: a["sectors"][s] - b["sectors"][s]
                if not incomplete and s in a["sectors"] and s in b["sectors"]
                else None
                for s in sorted(a["sectors"].keys() | b["sectors"].keys())
            }
    return changes
