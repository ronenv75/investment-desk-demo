"""Issuer holdings by exact bank name, without netting or imputing missing data."""

import re
from decimal import Decimal, localcontext

from financial.metrics import context, number

_SUFFIX = re.compile(r"""(.+) אג(?:["״“”„]|['׳‘’]{2})?ח [א-ת]{1,2}""")


def identify(name):
    if not isinstance(name, str):
        return None
    match = _SUFFIX.fullmatch(" ".join(name.split()))
    return match[1] if match else None


def _sum(rows, key):
    if any(row[key] is None for row in rows):
        return None
    return sum((row[key] for row in rows), Decimal(0))


def _sort_key(group):
    weight = group["weight"]
    return (
        weight is None,
        -weight if weight is not None else None,
        group["name"] or "",
        group["holdings"][0]["security"],
    )


def aggregate(snapshot):
    """Input is a validated snapshot with one row per fund/security pair."""
    result = {}
    groups = {}
    with localcontext(context()):
        for row in snapshot["holdings"].values():
            sid = row["Security ID"]
            if snapshot["market"].get(sid, {}).get("source") != "Bonds":
                continue
            qty = number(row, "Quantity")
            if qty == 0:
                continue
            fund = row["Fund ID"]
            side = "UNKNOWN" if qty is None else "LONG" if qty > 0 else "SHORT"
            name = row.get("Security Name")
            issuer = identify(name)
            key = (fund, side, issuer, sid if issuer is None or qty is None else None)
            holdings = groups.setdefault(key, {})
            if sid in holdings:
                raise ValueError("duplicate_fund_security")
            holdings[sid] = {
                "security": sid,
                "name": name,
                "quantity": qty,
                "weight": number(row, "Weight in Total Fund"),
                "value": number(row, "Market Value in ILS"),
            }
        for (fund, side, issuer, _), by_id in groups.items():
            rows = [by_id[s] for s in sorted(by_id)]
            held = side != "UNKNOWN"
            result.setdefault(fund, []).append(
                {
                    "name": issuer,
                    "side": side,
                    "count": len(rows) if held else None,
                    "value": _sum(rows, "value") if held else None,
                    "weight": _sum(rows, "weight") if held else None,
                    "holdings": rows,
                }
            )
        for entries in result.values():
            entries.sort(key=_sort_key)
            scale = max(
                (g["weight"].copy_abs() for g in entries if g["weight"] is not None),
                default=None,
            )
            for g in entries:
                g["scale"] = scale
    return result
