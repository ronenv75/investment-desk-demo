"""Explicit, immutable local policy binding per archived bank report."""

import json
import os
import sqlite3
from contextlib import closing
from decimal import Decimal, localcontext
from itertools import pairwise
from pathlib import Path

import desk_errors
import desk_storage
import imports
import uat_paths
from desk_history import digest
from financial.engine import validate_config
from financial.metrics import BANK, context, exposures
from ingestion.reader import check

CODES = {"319": "equity", "320": "fx", "326": "bond"}
KIND = "bank-policy-v1"
FILE = "bank-policy.json"
# UAT means synthetic limits. Only PROD limits are real policy.
ENVIRONMENTS = ("UAT", "PROD")


def validate(cfg):
    check(
        isinstance(cfg, dict)
        and set(cfg) - {"environment"} == {"version", "verified", "policies"},
        "policy",
    )
    # Absent stays readable for reconstruction, and permitted() rejects it.
    check(cfg.get("environment", "UAT") in ENVIRONMENTS, "classification")
    version = cfg["version"]
    check(
        isinstance(version, str)
        and version.strip()
        and version.isprintable()
        and len(version) <= 80,
        "version",
    )
    units = cfg["verified"]
    check(
        isinstance(units, dict)
        and units
        and all(k in CODES and v == "K_percent" for k, v in units.items()),
        "units",
    )
    check(isinstance(cfg["policies"], list) and cfg["policies"], "policy")
    for p in cfg["policies"]:
        check(
            isinstance(p, dict)
            and set(p) == {"fund", "from", "until", "limits"}
            and isinstance(p["fund"], str)
            and p["fund"].strip() == p["fund"]
            and p["fund"],
            "fund",
        )
        check(
            isinstance(p["limits"], dict)
            and p["limits"]
            and p["limits"].keys() <= BANK.keys(),
            "limits",
        )
    body = {k: v for k, v in cfg.items() if k != "environment"}
    validate_config({**json.loads(imports.CONFIG.read_bytes()), **body})
    for p in cfg["policies"]:
        for pair in p["limits"].values():
            check(Decimal(pair[0]) <= Decimal(pair[1]), "range")


def permitted(cfg):
    """Fail closed. The runtime and the policy must declare the same environment."""
    runtime = os.getenv("DESK_ENV", "").strip().upper()
    check(runtime in ENVIRONMENTS, "environment")
    check(cfg.get("environment") == runtime, "classification")
    check(runtime == "UAT" or "UAT" not in cfg["version"].upper(), "classification")
    return runtime


def isolated(cfg, path):
    """The workspace must match too. UAT never touches a PROD folder."""
    uat_paths.location(path.parent)
    if permitted(cfg) == "PROD":
        desk_storage.prod_home(path.parent)
    else:
        desk_storage.guard_uat(path.parent)


def measure(bank, fund, cfg):
    applicable(bank, cfg)
    check(bank.get("dictionary") == "0.2", "dictionary")
    day = bank["fund_dates"][fund]
    reported = bank.get("reported", {}).get(fund, {})
    source = {BANK[CODES[c]]: reported.get(c, {}).get("K") for c in cfg["verified"]}
    with localcontext(context()):
        return exposures({"bank": {fund: source}}, fund, day, cfg)


def local(path):
    return imports.decode_profile((path.parent / FILE).read_bytes())


def applicable(bank, cfg):
    validate(cfg)
    permitted(cfg)
    dates = bank["fund_dates"]
    windows = {}
    for p in cfg["policies"]:
        fund = p["fund"]
        check(fund in dates, "fund")
        for field in p["limits"]:
            check(field in {CODES[c] for c in cfg["verified"]}, "units")
            windows.setdefault((fund, field), []).append((p["from"], p["until"]))
    check(
        set(cfg["verified"]) == set(CODES)
        and dates
        and set(windows) == {(f, k) for f in dates for k in CODES.values()},
        "incomplete_policy",
    )
    for (fund, _), ranges in windows.items():
        ranges.sort()
        check(
            all(prev[1] < nxt[0] for prev, nxt in pairwise(ranges)),
            "overlap",
        )
        check(any(start <= dates[fund] <= end for start, end in ranges), "effective")


def bind(path, i, cfg):
    validate(cfg)
    isolated(cfg, path)
    with closing(imports.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        manifest = imports.manifest(db, i)
        check(cfg == local(path), "changed")
        bank = imports.load(db, "bank", manifest["refs"]["bank"])
        applicable(bank, cfg)
        for f in bank["fund_dates"]:
            values = measure(bank, f, cfg)
            check(
                all(values[k]["value"] is not None for k in CODES.values()),
                "missing_exposure",
            )
        for point, v, h in db.execute(
            "SELECT point,version,hash FROM sources WHERE kind=?", (KIND,)
        ):
            check(point != str(i), "locked")
            prior = imports.load(db, KIND, (point, v, h))
            check(prior["version"] != cfg["version"] or prior == cfg, "version")
        db.execute(
            "INSERT INTO sources VALUES(?,?,?,?,?)",
            (KIND, str(i), 1, digest(cfg), json.dumps(cfg)),
        )


def bound(path, i):
    """The policy locked to a report, or None. Read-only: viewing never writes the archive."""
    if not Path(path).is_file():
        return None
    with closing(imports.connect_ro(path)) as db:
        try:
            row = db.execute(
                "SELECT hash FROM sources WHERE kind=? AND point=? AND version=1",
                (KIND, str(i)),
            ).fetchone()
        except sqlite3.OperationalError as x:
            if "no such table" in str(x):
                return None
            raise
        if row:
            cfg = imports.load(db, KIND, (str(i), 1, row[0]))
            validate(cfg)
            return cfg
    return None


def inspect(path):
    """Structure, classification and location only. Values are never returned."""
    path = Path(path)
    uat_paths.location(path.parent)
    check(path.is_file() and not path.is_symlink(), "file")
    check(path.stat().st_size <= 65536, "size")
    try:
        cfg = json.loads(path.read_text("utf8"))
    except ValueError as exc:  # JSONDecodeError and UnicodeDecodeError
        raise ValueError("json") from exc
    validate(cfg)
    check(cfg.get("environment") == "UAT", "classification")
    isolated(cfg, path)
    return {
        "policies": len(cfg["policies"]),
        "funds": len({p["fund"] for p in cfg["policies"]}),
    }


def main(argv):
    """python -B bank_policy.py check <bank-policy.json>. Prints PASS or one fixed code."""
    if len(argv) != 2 or argv[0] != "check":
        print("usage: bank_policy.py check <bank-policy.json>")
        return 2
    try:
        counts = inspect(argv[1])
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(
            "REJECTED",
            desk_errors.code(exc) if isinstance(exc, ValueError) else "error",
        )
        return 1
    print("PASS", f"policies={counts['policies']} funds={counts['funds']} classification=UAT")
    return 0


if __name__ == "__main__":
    import sys

    sys.exit(main(sys.argv[1:]))
