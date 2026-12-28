import re
from collections import defaultdict
from datetime import date
from decimal import Decimal

from .reader import INVALID, SCHEMA

TEXT = {
    "Date",
    "Fund ID",
    "Security ID",
    "Currency",
    "Fund Name",
    "Security Name",
    "Sector",
    "Interest Type",
    "Linkage Type",
    "Unified Rating",
}


def valid(field, value):
    if value is INVALID or value.strip() != value:
        return False
    if field == "Date":
        try:
            return date.fromisoformat(value).isoformat() == value
        except ValueError:
            return False
    if field == "Currency":
        return bool(re.fullmatch("[A-Z]{3}", value))
    if field in TEXT:
        return bool(value)
    return (
        bool(re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", value))
        and Decimal(value).is_finite()
    )


def required(snapshot, key, *fields):
    """Gate a calculation on all declared dependencies."""
    h = snapshot["holdings"][key]
    row = {
        **h,
        **snapshot["bank"].get(h["Fund ID"], {}),
        **snapshot["market"].get(h["Security ID"], {}),
    }
    if any(row.get(f) is None for f in fields):
        raise ValueError("blocked_missing_input")
    return [row[f] if f in TEXT else Decimal(row[f]) for f in fields]


def issue(report, code, sheet, row=None, field=None, error=False):
    report["issues"].append(
        {
            "code": code,
            "sheet": sheet,
            "row": row,
            "field": field,
            "severity": "error" if error else "warning",
            "action": "correct_source_and_retry"
            if error
            else "check_source_before_using_field",
        }
    )


def duplicate_rows(sheets):
    """Index only the date and identity columns before any row can be rejected."""
    locations = defaultdict(list)
    for name, headers in SCHEMA["columns"].items():
        rows = sheets.get(name, {})
        if rows.get(1) != headers + [None] * (11 - len(headers)):
            continue
        group = name if name in ("Holdings", "Bank") else "market"
        keys = headers[: 3 if name == "Holdings" else 2]
        for n, values in rows.items():
            identity = tuple(values[: len(keys)])
            if n > 1 and all(
                v is not None and valid(k, v) for k, v in zip(keys, identity)
            ):
                locations[group, identity].append((name, n))
    return {
        row for matches in locations.values() if len(matches) > 1 for row in matches
    }


def validate(sheets, report):
    funds = SCHEMA["funds"]
    holdings, market, bank = {}, {}, {}
    records = {"Holdings": holdings, "Bank": bank}
    day = None
    locations = {}
    duplicates = duplicate_rows(sheets)
    coverage = {f: [0, 0] for f in funds}
    report["coverage"] = coverage
    by_fund = report["by_fund"] = {
        f: {
            name: {"read": 0, "accepted": 0, "rejected": 0, "separated": 0}
            for name in ("Holdings", "Bank")
        }
        for f in funds
    }
    for name, headers in SCHEMA["columns"].items():
        critical = name == "Holdings"
        rows = sheets.get(name, {})
        stats = report["counts"][name] = {
            "read": max(0, len(rows) - int(1 in rows)),
            "accepted": 0,
            "rejected": 0,
            "separated": 0,
        }
        header = headers + [None] * (11 - len(headers))
        if rows.get(1) != header or len(rows) < 2:
            issue(
                report,
                "bad_header" if rows and rows.get(1) != header else "missing_source",
                name,
                1,
                error=critical,
            )
            stats["rejected"] = stats["read"]
            continue
        for n, values in sorted(rows.items()):
            if n == 1:
                continue
            if values == header or not any(values):
                stats["separated"] += 1
                continue
            stats["rejected"] += 1
            fund_stats = None
            if name in records and values[1] in by_fund:
                fund_stats = by_fund[values[1]][name]
                fund_stats["read"] += 1
                fund_stats["rejected"] += 1
            duplicate = (name, n) in duplicates
            if duplicate:
                issue(
                    report,
                    "duplicate_key",
                    name,
                    n,
                    "Fund ID" if name == "Bank" else "Security ID",
                    critical,
                )
            if any(values[len(headers) :]):
                issue(report, "extra_column", name, n, error=critical)
                continue
            row = dict(zip(headers, values))
            bad = False
            for index, field in enumerate(headers):
                value = row[field]
                mandatory = index < (7 if critical else 2)
                if value is None and field == "FX Rate" and row["Currency"] == "ILS":
                    continue
                if value is None or not valid(field, value):
                    issue(
                        report,
                        "missing" if value is None else "invalid",
                        name,
                        n,
                        field,
                        critical and mandatory,
                    )
                    row[field] = None
                    bad |= mandatory
            if bad or duplicate:
                continue
            if critical and day is None:
                day = report["day"] = row["Date"]
            if day != row["Date"] or row["Date"] < SCHEMA["effective"]:
                issue(report, "wrong_day", name, n, "Date", critical)
                continue
            fund = row.get("Fund ID")
            if fund is not None and fund not in funds:
                issue(report, "unexpected_fund", name, n, "Fund ID", critical)
                continue
            sid = row.get("Security ID")
            key = f"{fund}/{sid}" if critical else fund or sid
            target = records.get(name, market)
            group = name if name in records else "market"
            locator = (group, key)
            locations[locator] = (name, n)
            target[key] = {**row, "source": name}
            stats["accepted"] += 1
            stats["rejected"] -= 1
            if fund_stats:
                fund_stats["accepted"] += 1
                fund_stats["rejected"] -= 1
        if stats["separated"] == stats["read"]:
            issue(report, "missing_source", name, error=critical)
    for key, h in holdings.items():
        fund = h["Fund ID"]
        coverage[fund][1] += 1
        if h["Security ID"] in market:
            coverage[fund][0] += 1
        else:
            issue(
                report,
                "unmatched",
                "Holdings",
                locations["Holdings", key][1],
                "Security ID",
            )
    for fund in funds:
        if not coverage[fund][1]:
            issue(report, "missing_fund", "Holdings", field=fund, error=True)
        if fund not in bank:
            issue(report, "missing_summary", "Bank", field=fund)
    coverage["total"] = [sum(x[0] for x in coverage.values()), len(holdings)]
    return {
        "schema": SCHEMA,
        "holdings": holdings,
        "market": market,
        "bank": bank,
        "coverage": coverage,
    }
