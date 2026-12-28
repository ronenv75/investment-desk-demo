"""Calculate a repeatable morning view from approved ingestion snapshots."""

import json
import re
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from decimal import Decimal as D
from decimal import localcontext
from hashlib import sha256
from pathlib import Path

from .analytics import analytics, sector_change
from .metrics import (
    change,
    context,
    difference,
    exposures,
    number,
    position,
    ratio,
)


def iso(day):
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError("invalid_day")
    return day


def validate_config(cfg):
    days = [iso(d) for d in cfg["calendar"]]
    if not cfg["version"] or days != sorted(set(days)) or not days:
        raise ValueError("calendar")
    if (
        type(cfg["count"]) is not int
        or cfg["count"] < 1
        or cfg.get("week_start", 0) not in range(7)
    ):
        raise ValueError("display_or_week")

    def decimal(x):
        if (
            not isinstance(x, (str, int))
            or len(str(x)) > 256
            or not re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", str(x))
        ):
            raise ValueError("config_decimal")
        return D(x)

    thresholds = {
        k: decimal(cfg["thresholds"][k])
        for k in ("equity", "bond", "yield", "spread", "weight", "turnover")
    }
    if min(thresholds.values()) < 0:
        raise ValueError("negative_threshold")
    for p in cfg["policies"]:
        if iso(p["from"]) > iso(p["until"]):
            raise ValueError("policy_dates")
        for pair in p["limits"].values():
            if not isinstance(pair, list) or len(pair) != 2:
                raise ValueError("invalid_policy_pair")
            low, high = pair
            decimal(low)
            decimal(high)
    return thresholds


def periods(day, cfg, selected):
    today = date.fromisoformat(day)
    week = today - timedelta(days=(today.weekday() - cfg.get("week_start", 0)) % 7)
    month = today.replace(day=1)
    year = month.replace(month=1)
    starts = {
        "weekly": (week - timedelta(days=7), week),
        "mtd": ((month - timedelta(days=1)).replace(day=1), month),
        "ytd": (year.replace(year=year.year - 1), year),
    }
    days = [d for d in cfg["calendar"] if d < day]
    dates = {"daily": days[-1] if days and day in cfg["calendar"] else None}
    for name, (a, b) in starts.items():
        dates[name] = max(
            (d for d in days if a.isoformat() <= d < b.isoformat()), default=None
        )
    if selected:
        if iso(selected) > day:
            raise ValueError("future_selection")
        dates["selected"] = selected
    return dates, days[-20:] if day in cfg["calendar"] else []


def unit_block(mapping, day, source):
    """Require one verified, effective Israeli monetary-value rule per observation."""
    if not source:
        return "missing_units"
    rules = [
        rule
        for rule in mapping.get("units") or []
        if rule.get("market") == "IL"
        and rule.get("source") == source
        and rule.get("from")
        and rule.get("until")
        and iso(rule["from"]) <= day <= iso(rule["until"])
    ]
    if not rules:
        return "missing_units"
    if len(rules) != 1:
        return "ambiguous_units"
    rule = rules[0]
    if not rule.get("unit") or not rule.get("currency"):
        return "missing_units"
    if rule.get("verified") is not True:
        return "unverified_units"
    if (rule["unit"], rule["currency"]) != ("monetary_value", "ILS"):
        return "inconsistent_units"
    return None


def turnover(data, day, days, sid, row, threshold, mapping):
    market = (mapping.get("markets") or {}).get(sid)
    result = {
        "turnover": None,
        "average20": None,
        "ratio": None,
        "history_count": 0,
        "turnover_status": "BLOCKED",
        "trading_market": market,
    }

    def block(reason):
        return dict(result, turnover_reason=reason), False

    if market == "FOREIGN":
        result["turnover_status"] = "NOT_APPLICABLE"
        return block("foreign_market")
    if market != "IL":
        return block("unknown_market")
    current = number(row, "Daily Monetary Turnover")
    if current is None:
        return block("missing_current")
    if current < 0:
        return block("negative_current")
    reason = unit_block(mapping, day, row.get("source"))
    if reason:
        return block(reason)
    result["turnover"] = current
    history = [data.get(d, {}).get("market", {}).get(sid, {}) for d in days]
    volumes = [
        number(previous, "Daily Monetary Turnover")
        if previous.get("source") == row.get("source")
        else None
        for previous in history
    ]
    result["history_count"] = sum(v is not None for v in volumes)
    if any(v is not None and v < 0 for v in volumes):
        return block("negative_history")
    if result["history_count"] != 20:
        return block("missing_history")
    for d, previous in zip(days, history):
        reason = unit_block(mapping, d, previous.get("source"))
        if reason:
            return block(reason)
    avg = sum(volumes, D(0)) / 20
    result["average20"] = avg
    if not avg:
        return block("zero_baseline")
    result.update(
        turnover_status="VALID", turnover_reason=None, ratio=ratio(current, avg)
    )
    return result, current >= avg * threshold


def market_data(data, day, days, daily, positions, thresholds, cfg):
    funds = {}
    for h in positions.values():
        if h["quantity"]:
            funds.setdefault(h["security"], {})[h["fund"]] = h["weight"]
    market = {}
    for sid, owners in sorted(funds.items()):
        row = data[day]["market"].get(sid, {})
        old = data.get(daily, {}).get("market", {}).get(sid, {})
        kind = {"Equities": "equity", "Government": "bond", "Bonds": "bond"}.get(
            row.get("source")
        )
        if old.get("source") != row.get("source"):
            old = {}
        price = number(row, "Daily Price Change")
        dy = difference(row, old, "Gross Holding Yield") if kind == "bond" else None
        if dy is not None:
            dy *= 100
        ds = (
            difference(row, old, "Government Spread")
            if row.get("source") == "Bonds"
            else None
        )
        stats, hit = turnover(
            data, day, days, sid, row, thresholds["turnover"], cfg.get("turnover") or {}
        )
        triggers = [
            name
            for name, value, limit in [
                ("price", price, kind),
                ("yield", dy, "yield"),
                ("spread", ds, "spread"),
            ]
            if value is not None and limit and abs(value) >= thresholds[limit]
        ]
        if hit:
            triggers.append("turnover")
        market[sid] = dict(
            funds=owners,
            kind=kind,
            price=price,
            yield_bp=dy,
            spread_bp=ds,
            source=row.get("source"),
            price_reason="unmatched"
            if not row
            else "missing_price"
            if price is None
            else None,
            yield_reason=("missing_comparable_yield" if dy is None else None)
            if kind == "bond"
            else "not_applicable",
            spread_reason=("missing_comparable_spread" if ds is None else None)
            if row.get("source") == "Bonds"
            else "not_applicable",
            triggers=triggers,
            **stats,
        )
    count = cfg["count"]
    movers = {}
    for kind in ("equity", "bond"):
        prices = {
            s: m["price"]
            for s, m in market.items()
            if m["kind"] == kind and m["price"] is not None
        }
        movers[kind] = {
            label: sorted(
                (s for s, p in prices.items() if p * sign > 0),
                key=lambda s: (-sign * prices[s], s),
            )[:count]
            for label, sign in [("gainers", 1), ("losers", -1)]
        }
    return market, movers


def holdings(snapshot, fund):
    return {
        k: position(h)
        for k, h in sorted(snapshot["holdings"].items())
        if not fund or h["Fund ID"] == fund
    }


def calculate(data, cfg, *, fund=None, selected=None):
    with localcontext(context()):
        thresholds = validate_config(cfg)
        day = iso(max(data))
        snapshot = data[day]
        positions = holdings(snapshot, fund)
        if not positions:
            raise ValueError("unknown_fund")
        funds = sorted({h["fund"] for h in positions.values()})
        bases, days = periods(day, cfg, selected)
        summary = analytics(positions, snapshot["market"], funds)
        comparisons = {}
        if bases["daily"] not in data:
            prior = max(
                (d for d in data if d < day and d in cfg["calendar"]), default=None
            )
            if prior:
                bases["last_available"] = prior
        for name, d in bases.items():
            entry = comparisons[name] = {
                "day": d,
                "status": "UNAVAILABLE",
                "reason": "missing_calendar_base" if d is None else "missing_snapshot",
                "positions": {},
            }
            if d not in data:
                continue
            prior = holdings(data[d], fund)
            entry["sector_change"] = sector_change(
                summary, analytics(prior, data[d]["market"], funds)
            )
            limit = thresholds["weight"] if name == "daily" else None
            entry.update(
                status="WARNING" if name == "last_available" else "VALID",
                reason="history_gap" if name == "last_available" else None,
                positions={
                    k: change(positions.get(k), prior.get(k), limit)
                    for k in sorted(positions.keys() | prior.keys())
                },
            )
        market, movers = market_data(
            data, day, days, bases["daily"], positions, thresholds, cfg
        )
        return {
            "day": day,
            "engine": "FE-1",
            "config": cfg,
            "turnover_days": days,
            "analytics": summary,
            "exposures": {f: exposures(snapshot, f, day, cfg) for f in funds},
            "coverage": {f: snapshot["coverage"][f] for f in funds},
            "positions": positions,
            "comparisons": comparisons,
            "market": market,
            "movers": movers,
        }


def from_db(path, cfg, *, day=None, versions=None, **kwargs):
    validate_config(cfg)
    versions = versions or {}
    with closing(
        sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    ) as con:
        con.execute("BEGIN")
        day = (
            iso(day)
            if day
            else con.execute("SELECT max(day) FROM snapshots").fetchone()[0]
        )
        if not day:
            raise ValueError("no_snapshot")
        bases, window = periods(day, cfg, kwargs.get("selected"))
        latest = dict(
            con.execute(
                "SELECT day,max(version) FROM snapshots WHERE day<=? GROUP BY day",
                (day,),
            )
        )
        # A null version pins a gap so later backfills cannot alter a replay.
        for d, v in versions.items():
            if iso(d) > day:
                raise ValueError("future_version")
            if v is None:
                latest.pop(d, None)
            elif type(v) is not int or v < 1 or d not in latest:
                raise ValueError("missing_version")
            else:
                latest[d] = v
        if day not in latest:
            raise ValueError("missing_snapshot")
        needed = {day, *window, *bases.values(), *versions}
        if bases["daily"] not in latest:
            for prior in reversed(cfg["calendar"]):
                if prior >= day:
                    continue
                needed.add(prior)
                if prior in latest:
                    break
        needed.discard(None)
        data = {}
        hashes = {}
        for d in sorted(needed & latest.keys()):
            row = con.execute(
                "SELECT body,hash FROM snapshots WHERE day=? AND version=?",
                (d, latest[d]),
            ).fetchone()
            if not row or sha256(row[0].encode()).hexdigest() != row[1]:
                raise ValueError("missing_or_invalid_version")
            data[d] = json.loads(row[0])
            if data[d]["schema"]["version"] != "synthetic-v1":
                raise ValueError("unsupported_mapping")
            hashes[d] = row[1]
        attempt = con.execute(
            "SELECT status FROM attempts ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        audit = con.execute(
            "SELECT codes FROM attempts WHERE day=? AND version=? "
            "AND status IN ('saved','partial') ORDER BY rowid DESC LIMIT 1",
            (day, latest[day]),
        ).fetchone()
    report = calculate(data, cfg, **kwargs)
    issues = json.loads(audit[0]) if audit else ["missing_ingestion_audit"]
    failed = bool(attempt and attempt[0] == "failed")
    policy_errors = {
        x["reason"]
        for fields in report["exposures"].values()
        for x in fields.values()
        if x["reason"] in ("overlap", "invalid_limits")
    }
    if day not in cfg["calendar"]:
        issues.append("outside_calendar")
    for entry in report["comparisons"].values():
        entry["version"] = latest.get(entry["day"])
    return dict(
        report,
        version=latest[day],
        quality="ERROR"
        if policy_errors
        else "WARNING"
        if failed or issues
        else "VALID",
        issues=sorted(set(issues) | policy_errors),
        versions={d: latest.get(d) for d in sorted(needed)},
        hashes=hashes,
        mapping="synthetic-v1",
        warning="previous_snapshot_retained" if failed else None,
    )
