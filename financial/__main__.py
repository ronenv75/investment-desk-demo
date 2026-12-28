"""Run synthetic reports locally. Existing databases are opened read-only."""

import argparse
import json
import sqlite3
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from .engine import from_db
from .metrics import display


def demo(folder):
    from openpyxl import load_workbook

    from ingestion.demo import generate
    from ingestion.store import ingest

    cfg = json.loads(Path(__file__).with_name("demo.json").read_text(encoding="utf8"))
    first = date.fromisoformat(cfg["calendar"][0])
    calendar = [first + timedelta(days=i) for i in range(35)]
    cfg["calendar"] = [d.isoformat() for d in calendar if d.weekday() < 5][:21]
    src = folder / "input.xlsx"
    db = folder / "morning.sqlite"
    generate(src)
    book = load_workbook(src)
    for i, day in enumerate(cfg["calendar"]):
        for sheet in book:
            for c in sheet["A"][1:]:
                if c.value != "Date":
                    c.value = day
        book["Equities"]["D2"] = "80" if i < 10 else "120" if i < 20 else "200"
        book["Equities"]["E2"] = "3" if i == 20 else "0"
        book["Bonds"]["E2"] = "-1" if i == 20 else "0"
        book["Bonds"]["F2"] = "105" if i == 20 else "120"
        book["Bonds"]["H2"] = "3.30" if i == 20 else "3.10"
        book["Holdings"]["G3"] = "19.5" if i == 20 else "20"
        book.save(src)
        if ingest(src, db)["status"] not in ("saved", "partial"):
            raise ValueError("demo_ingestion")
    return db, cfg


def formatted(obj, key=None):
    if isinstance(obj, dict):
        return {k: formatted(v, k) for k, v in obj.items()}
    if isinstance(obj, list):
        return [formatted(v) for v in obj]
    if isinstance(obj, Decimal):
        return format(obj, "f") if key == "quantity" else display(obj)
    return obj


def overview(r):
    result = {
        k: r[k]
        for k in (
            "day",
            "version",
            "quality",
            "issues",
            "warning",
            "coverage",
            "movers",
        )
    }
    result["exposures"] = {
        f: {
            name: {
                k: x[k]
                for k in (
                    "value",
                    "minimum",
                    "maximum",
                    "min_distance",
                    "max_distance",
                    "breach",
                    "severity",
                    "status",
                    "reason",
                )
            }
            for name, x in fields.items()
        }
        for f, fields in r["exposures"].items()
    }
    result["market"] = {
        sid: {
            "price_pct": m["price"],
            "yield_bp": m["yield_bp"],
            "spread_bp": m["spread_bp"],
            "turnover_ratio": m["ratio"]["display"] if m["ratio"] else None,
            "turnover_reason": m["turnover_reason"],
            "turnover_status": m["turnover_status"],
            "triggers": m["triggers"],
            "fund_weights": m["funds"],
        }
        for sid, m in r["market"].items()
        if m["triggers"]
    }
    result["daily_changes"] = {
        k: v
        for k, v in r["comparisons"]["daily"]["positions"].items()
        if v["event"] or v["weight_hit"] or v["quantity"] or v["weight"]
    }
    return formatted(result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--db", type=Path)
    choice.add_argument("--demo", action="store_true")
    parser.add_argument("--config", type=Path)
    parser.add_argument("--versions", type=Path)
    parser.add_argument("--fund")
    parser.add_argument("--day")
    parser.add_argument("--selected")
    parser.add_argument(
        "--overview",
        action="store_true",
        help="Display rounded morning metrics instead of exact JSON",
    )
    args = parser.parse_args()
    if bool(args.db) != bool(args.config):
        parser.error("--db requires --config and --demo uses its own configuration")
    try:
        with TemporaryDirectory() as tmp:
            db, cfg = (
                demo(Path(tmp))
                if args.demo
                else (args.db, json.loads(args.config.read_text(encoding="utf-8-sig")))
            )
            versions = (
                json.loads(args.versions.read_text(encoding="utf-8-sig"))
                if args.versions
                else None
            )
            report = from_db(
                db,
                cfg,
                day=args.day,
                selected=args.selected,
                fund=args.fund,
                versions=versions,
            )
        print(
            json.dumps(
                overview(report) if args.overview else report,
                default=lambda d: format(d, "f"),
                indent=2,
                sort_keys=True,
            )
        )
    except (
        OSError,
        sqlite3.Error,
        ArithmeticError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
    ) as exc:
        reason = (
            str(exc)
            if type(exc) is ValueError and str(exc).isidentifier()
            else "check_snapshot_or_configuration"
        )
        parser.exit(1, f"Financial engine unavailable: {reason}\n")


if __name__ == "__main__":
    main()
