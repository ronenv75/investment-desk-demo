"""Deterministic daily alerts over exact Financial Engine reports."""

from copy import deepcopy
from decimal import localcontext

from financial import engine as fe
from financial.metrics import context


def active_rules(cfg, day):
    raw = dict(cfg["thresholds"])
    version = cfg["version"]
    seen = set()
    for rule in sorted(cfg.get("alert_rules", []), key=lambda r: r["from"]):
        start = fe.iso(rule["from"])
        if (
            start in seen
            or not rule["version"]
            or not rule["thresholds"]
            or rule["thresholds"].keys() - raw.keys()
        ):
            raise ValueError("invalid_alert_rules")
        seen.add(start)
        if start <= day:
            version = rule["version"]
            raw.update(rule["thresholds"])
    return version, fe.validate_config({**cfg, "thresholds": raw})


def reason(value, unit, threshold, **details):
    return dict(value=value, unit=unit, threshold=threshold, **details)


def exposure_events(report):
    for fund, fields in sorted(report["exposures"].items()):
        for name, x in sorted(fields.items()):
            if x["breach"] is not True:
                continue
            low = x["status"] == "BELOW"
            trigger = reason(
                x["value"],
                "%",
                x["minimum" if low else "maximum"],
                side=x["status"],
                distance=x["min_distance" if low else "max_distance"],
                distance_unit="pp",
                source=x["source"],
            )
            yield {
                "type": "exposure",
                "fund": fund,
                "priority": "HIGH",
                "reasons": {name: trigger},
            }


def market_events(report, limits, daily):
    for sid, m in sorted(report["market"].items()):
        reasons = {}
        for key, field, limit, unit in [
            ("price", "price", m["kind"], "%"),
            ("yield", "yield_bp", "yield", "bp"),
            ("spread", "spread_bp", "spread", "bp"),
        ]:
            if key != "price" and daily["status"] != "VALID":
                continue
            value = m[field]
            if limit and value is not None and abs(value) >= limits[limit]:
                reasons[key] = reason(value, unit, limits[limit])
        if m["turnover_status"] == "VALID":
            ratio = m["ratio"]
            if ratio["numerator"] >= limits["turnover"] * ratio["denominator"]:
                reasons["turnover"] = reason(
                    ratio,
                    "ratio",
                    limits["turnover"],
                    average20=m["average20"],
                    current=m["turnover"],
                    currency="ILS",
                )
        if reasons:
            yield {
                "type": "market",
                "security": sid,
                "source": m["source"],
                "funds": m["funds"],
                "priority": "NORMAL",
                "reasons": reasons,
            }


def holding_events(report, limits, daily):
    if daily["status"] != "VALID":
        return
    for key, change in sorted(daily["positions"].items()):
        if change.get("reason"):
            continue
        reasons = {}
        if change["event"]:
            reasons[change["event"]] = reason(
                change["quantity"], "quantity_delta", "any_verified"
            )
        if abs(change["weight"]) >= limits["weight"]:
            reasons["weight"] = reason(change["weight"], "pp", limits["weight"])
        if reasons:
            pos = report["positions"][key]
            yield {
                "type": "holding",
                "priority": "NORMAL",
                "fund": pos["fund"],
                "security": pos["security"],
                "weight": pos["weight"],
                "quantity": pos["quantity"],
                "reasons": reasons,
            }


def evaluate(report):
    """One event per unique FE key, with shared provenance for the entire day."""
    daily = report["comparisons"]["daily"]
    version, limits = active_rules(report["config"], report["day"])
    with localcontext(context()):
        events = [
            *exposure_events(report),
            *market_events(report, limits, daily),
            *holding_events(report, limits, daily),
        ]
    metadata = {
        k: report[k]
        for k in (
            "day",
            "version",
            "versions",
            "hashes",
            "mapping",
            "engine",
            "quality",
            "issues",
            "warning",
            "coverage",
            "turnover_days",
        )
        if k in report
    }
    return dict(
        **metadata,
        config=deepcopy(report["config"]),
        alerts_engine="AE-1",
        rules_version=version,
        thresholds=limits,
        daily={
            k: v
            for k, v in daily.items()
            if k in ("day", "version", "status", "reason")
        },
        missing_positions={
            k: v["reason"] for k, v in daily["positions"].items() if v.get("reason")
        },
        exposures=report["exposures"],
        market_status={
            sid: {
                k: v
                for k, v in m.items()
                if k.endswith("_reason") or k in ("turnover_status", "trading_market")
            }
            for sid, m in report["market"].items()
        },
        events=[dict(day=report["day"], **e) for e in events],
    )


def from_db(path, cfg, **kwargs):
    return evaluate(fe.from_db(path, cfg, **kwargs))
