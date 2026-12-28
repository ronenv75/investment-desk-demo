"""Exact decimal operations for the bounded synthetic-v1 input."""

from decimal import ROUND_HALF_EVEN, Context, localcontext
from decimal import Decimal as D


def context():
    # 256 characters per input, products and sums of up to 5000 holdings.
    return Context(prec=2048, rounding=ROUND_HALF_EVEN)


def number(row, field):
    value = row.get(field)
    return None if value is None else D(value)


def display(value):
    if value is None:
        return None
    with localcontext(context()):
        return format(value.quantize(D("0.01"), rounding=ROUND_HALF_EVEN), "z.2f")


def ratio(n, d):
    if not d:
        return None
    # Integer quotient and exact remainder avoid rounding twice on division.
    cents, rem = divmod(abs(n) * 100, d)
    if 2 * rem > d or (2 * rem == d and cents % 2):
        cents += 1
    return {
        "numerator": n,
        "denominator": d,
        "display": display(cents.copy_sign(n).scaleb(-2)),
    }


def exposure(value, limits):
    result = {
        "value": value,
        "minimum": None,
        "maximum": None,
        "min_distance": None,
        "max_distance": None,
        "status": "UNAVAILABLE",
        "breach": None,
        "severity": None,
        "reason": None,
    }
    if len(limits) != 1:
        return dict(result, reason="missing_policy" if not limits else "overlap")
    lo, hi = map(D, limits[0])
    if not lo.is_finite() or not hi.is_finite() or lo > hi:
        return dict(result, reason="invalid_limits")
    result.update(minimum=lo, maximum=hi)
    if value is None:
        return dict(result, reason="missing_exposure")
    low, high = value - lo, hi - value
    breach = min(low, high) < 0
    status = (
        "BELOW"
        if low < 0
        else "ABOVE"
        if high < 0
        else "AT_LIMIT"
        if min(low, high) == 0
        else "INSIDE"
    )
    return dict(
        result,
        min_distance=low,
        max_distance=high,
        status=status,
        breach=breach,
        severity="RED" if status != "INSIDE" else None,
    )


BANK = {
    "equity": "Equity Exposure",
    "fx": "FX Exposure",
    "bond": "Positive Bond Exposure",
}


def exposures(snapshot, fund, day, config):
    bank = snapshot["bank"].get(fund, {})
    policies = [
        p["limits"]
        for p in config["policies"]
        if p["fund"] == fund and p["from"] <= day <= p["until"]
    ]
    output = {}
    for key, field in BANK.items():
        result = exposure(number(bank, field), [p[key] for p in policies if key in p])
        output[key] = dict(
            result,
            source=field,
            unit="%",
            distance_unit="pp",
            formatted={
                k: display(result[k])
                for k in ("value", "minimum", "maximum", "min_distance", "max_distance")
            },
        )
    output["high_risk"] = dict(
        exposure(None, []), reason="unverified_source_and_definition"
    )
    return output


def position(row):
    return {
        "fund": row["Fund ID"],
        "security": row["Security ID"],
        "quantity": D(row["Quantity"]),
        "weight": D(row["Weight in Total Fund"]),
        "value": D(row["Market Value in ILS"]),
        "currency": row["Currency"],
        "fx_rate": number(row, "FX Rate"),
    }


def difference(now, old, field):
    a, b = number(now, field), number(old, field)
    return None if a is None or b is None else a - b


def change(current, old, threshold):
    if not current or not old:
        return {
            "quantity": None,
            "weight": None,
            "event": None,
            "weight_hit": None,
            "reason": "missing_position",
        }
    a, b = old["quantity"], current["quantity"]
    event = None
    if not a and b:
        event = "ENTRY"
    elif a and not b:
        event = "EXIT"
    elif a * b < 0:
        event = "REVERSAL"
    w = current["weight"] - old["weight"]
    return {
        "quantity": b - a,
        "weight": w,
        "event": event,
        "weight_hit": threshold is not None and abs(w) >= threshold,
    }
