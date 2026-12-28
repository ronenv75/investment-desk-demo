"""Immutable pairs of bank and market observations. No inferred market dates."""

import inspect
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from decimal import localcontext
from hashlib import sha256
from pathlib import Path

from alerts import evaluate
from desk_history import digest, issuer_rules, rules
from financial.engine import calculate
from financial.metrics import context, difference, number
from ingestion.reader import check
from ingestion.workbook import SOURCE, parse

CONFIG = Path(__file__).parent / "financial/demo.json"


def connect(path):
    db = sqlite3.connect(path)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS sources(
      kind TEXT, point TEXT, version INTEGER, hash TEXT, body TEXT,
      PRIMARY KEY(kind,point,version));
    CREATE TABLE IF NOT EXISTS reports(
      id INTEGER PRIMARY KEY, day TEXT, stamp TEXT, manifest TEXT, hash TEXT,
      created TEXT DEFAULT CURRENT_TIMESTAMP);
    """)
    return db


def connect_ro(path):
    """Read-only archive connection. Never creates the file, tables or journals."""
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)


def catalog(path, *, valuation_labels=False):
    with closing(connect(path)) as db:
        records = db.execute(
            "SELECT id,day,stamp FROM reports ORDER BY id DESC"
        ).fetchall()
        if not valuation_labels:
            return records
        labels = []
        for i, d, t in records:
            dates = sorted(set(manifest(db, i).get("fund_dates", {}).values()))
            labels.append((i, ", ".join(dates) if dates else d, t))
        return labels


def load(db, kind, ref):
    point, v, h = ref
    row = db.execute(
        "SELECT body FROM sources WHERE kind=? AND point=? AND version=?",
        (kind, point, v),
    ).fetchone()
    check(row, "missing_version")
    body = json.loads(row[0])
    check(digest(body) == h, "source_integrity")
    return body


def manifest(db, i):
    row = db.execute("SELECT manifest,hash FROM reports WHERE id=?", (i,)).fetchone()
    check(row, "missing_report")
    m = json.loads(row[0])
    check(digest(m) == row[1], "archive_integrity")
    return m


FUND_ROWS = ("holdings", "summaries", "accounting", "information", "pending")


def bank_point(bank):
    dates = bank.get("fund_dates", {})
    if len(set(dates.values())) > 1:
        return bank["day"] + "@" + digest(dates)
    return bank["day"]


def plan(db, bank, market, stamp):
    changes = {}
    refs = {}
    writes = {}
    for kind, point, data, groups in [
        (
            "bank",
            bank_point(bank),
            bank,
            FUND_ROWS,
        ),
        ("market", stamp, market, ["market", "unidentified"]),
    ]:
        old = db.execute(
            "SELECT point,version,hash FROM sources WHERE kind=? AND point=? ORDER BY version DESC LIMIT 1",
            (kind, point),
        ).fetchone()
        # Report diagnostics belong to the submitted workbook, not to a
        # reusable bank or market version. Older sources still contain them.
        semantic = {**data, "issues": []}
        h = digest(semantic)
        v = old[1] if old else 0
        before = load(db, kind, old) if old else {}
        # Diagnostic row numbers move when Excel rows are sorted.
        if old and {**before, "issues": []} == semantic:
            h = old[2]
        if not old or h != old[2]:
            v += 1
            writes[kind] = semantic
            if old:
                diff = changes[kind] = []
                for group in groups:
                    a, b = before.get(group, {}), data.get(group, {})
                    for key in sorted(a.keys() | b.keys()):
                        if a.get(key) != b.get(key):
                            diff.append([group, key, a.get(key), b.get(key)])
        refs[kind] = [point, v, h]
    return refs, writes, changes


def joined(bank, market):
    cov = {}
    for h in bank["holdings"].values():
        pair = cov.setdefault(h["Fund ID"], [0, 0])
        pair[0] += int(h["Security ID"] in market["market"])
        pair[1] += 1
    return {
        **bank,
        "market": market["market"],
        "coverage": cov,
        "issues": bank["issues"]
        + market["issues"]
        + [
            h["Security ID"] + " unmatched"
            for h in bank["holdings"].values()
            if h["Security ID"] not in market["market"]
        ],
    }


MAPPING = Path(__file__).parent / "ingestion/source.json"


LOCAL_PROFILE = "import-profile.json"
APPROVED_BANK_PROFILE = (
    "4aa9325812fda6d12ccf2301d2645bab97ff99b30d4912b9cc9dc33a9ed584e8"
)


def approved_bank_profile(mapping):
    return digest(mapping) == APPROVED_BANK_PROFILE


def profile_bytes(path, bank_format):
    if bank_format:
        local = Path(path).parent / LOCAL_PROFILE
        try:
            return local.read_bytes()
        except FileNotFoundError:
            pass
    return MAPPING.read_bytes()


def decode_profile(data):
    def unique(pairs):
        fields = dict(pairs)
        check(len(fields) == len(pairs), "duplicate_profile_key")
        return fields

    try:
        mapping = json.loads(data, object_pairs_hook=unique)
        check(isinstance(mapping, dict), "invalid_profile")
        return mapping
    except (json.JSONDecodeError, UnicodeError) as exc:
        raise ValueError("invalid_profile") from exc


DEV_DB = "dev-bank-imports.sqlite"


def create_development_map(path, names):
    path = Path(path)
    check(
        path.name == DEV_DB
        and names
        and len(names) <= 5000
        and all(name and name.isprintable() and name.strip() == name for name in names),
        "invalid_funds",
    )
    data = json.dumps(
        {
            "environment": "development",
            "verified": True,
            "pairs": [
                [name, f"DEV-{i:05d}"] for i, name in enumerate(sorted(names), 1)
            ],
        },
        ensure_ascii=False,
    ).encode("utf8")
    check(len(data) <= 1048576, "invalid_funds")
    with (path.parent / "fund-map.json").open("xb") as output:
        output.write(data)


def local_funds(path, bank_format):
    if not bank_format:
        return {}
    try:
        with (Path(path).parent / "fund-map.json").open("rb") as stream:
            data = stream.read(1048577)
    except FileNotFoundError:
        return {}
    check(len(data) <= 1048576, "invalid_funds")
    config = decode_profile(data)
    development = Path(path).name == DEV_DB
    check(
        config.pop("environment", "business")
        == ("development" if development else "business"),
        "invalid_funds",
    )
    pairs = config.get("pairs")
    check(
        set(config) == {"verified", "pairs"}
        and config["verified"] is True
        and isinstance(pairs, list)
        and pairs,
        "invalid_funds",
    )
    mapping, ids = {}, set()
    for pair in pairs:
        check(
            isinstance(pair, list)
            and len(pair) == 2
            and all(
                isinstance(v, str) and v.isprintable() and v.strip() and v == v.strip()
                for v in pair
            ),
            "invalid_funds",
        )
        name, fund = pair
        check(
            (fund.startswith("DEV-") == development)
            and (not development or len(fund) > 4)
            and name not in mapping
            and fund not in ids
            and "/" not in fund
            and fund != "all",
            "invalid_funds",
        )
        mapping[name] = fund
        ids.add(fund)
    return mapping


def dependencies(path, bank_format):
    config = CONFIG.read_bytes()
    mapping = profile_bytes(path, bank_format)
    return {
        "mapping": decode_profile(mapping),
        "local_funds": local_funds(path, bank_format),
        "development": Path(path).name == DEV_DB,
        "config": json.loads(config),
        "config_hash": sha256(config).hexdigest(),
        "mapping_hash": sha256(mapping).hexdigest(),
        "loaded_mapping": digest(SOURCE),
        "parser": {
            name: sha256(
                (Path(__file__).parent / "ingestion" / name).read_bytes()
            ).hexdigest()
            for name in ("workbook.py", "reader.py", "validation.py", "dictionary.py")
        },
        "rules": versions(),
    }


def history(db, bank, stamp, refs):
    pairs = {}
    for i, d in db.execute(
        "SELECT id,day FROM reports WHERE day<? AND stamp<=? ORDER BY stamp,id",
        (bank["day"], stamp),
    ):
        candidate = manifest(db, i)["refs"]
        # Ordered by observation. A later bank correction may carry an
        # earlier observation, so resolve bank revisions independently.
        if d in pairs and pairs[d]["bank"][1] > candidate["bank"][1]:
            candidate["bank"] = pairs[d]["bank"]
        pairs[d] = candidate
    pairs[bank["day"]] = refs
    return pairs, previous_market(db, stamp)


def previous_market(db, stamp):
    return db.execute(
        "SELECT point,version,hash FROM sources WHERE kind='market' AND point<? ORDER BY point DESC,version DESC LIMIT 1",
        (stamp,),
    ).fetchone()


def valuation_history(db, bank, stamp, refs, changes):
    """Freeze each fund's own earlier observations and detect same-day revisions."""
    dates = bank["fund_dates"]
    timelines = {f: {d: refs} for f, d in dates.items()}
    common = {bank["day"]: refs}
    uniform = len(set(dates.values())) == 1
    checked = set()
    diffs = []
    for i, d, t in db.execute("SELECT id,day,stamp FROM reports ORDER BY id DESC"):
        prior = manifest(db, i)
        prior_dates = prior.get("fund_dates")
        if prior_dates is None:
            prior_dates = dict.fromkeys(prior["mapping"]["funds"], d)
        prior_refs = prior["refs"]
        eligible = (
            stamp.startswith("unknown-") or t.startswith("unknown-") or t <= stamp
        )
        if (
            eligible
            and uniform
            and d < bank["day"]
            and prior_dates == dict.fromkeys(dates, d)
        ):
            common.setdefault(d, prior_refs)
        previous = None
        for f in dates.keys() & prior_dates.keys():
            old_day = prior_dates[f]
            if old_day < dates[f] and eligible:
                timelines[f].setdefault(old_day, prior_refs)
            if old_day != dates[f] or f in checked:
                continue
            checked.add(f)
            if prior_refs["bank"] == refs["bank"]:
                continue
            if previous is None:
                previous = load(db, "bank", prior_refs["bank"])
            for group in FUND_ROWS:
                old, new = previous.get(group, {}), bank.get(group, {})
                for key in sorted(old.keys() | new.keys()):
                    if key.startswith(f + "/") and old.get(key) != new.get(key):
                        diffs.append([group, key, old.get(key), new.get(key)])
    if diffs:
        changes["bank"] = sorted(diffs, key=lambda diff: diff[:2])
    # A later mixed-date correction may supersede just one fund of an
    # otherwise uniform base. Never compare against that stale workbook.
    common = {
        d: candidate
        for d, candidate in common.items()
        if d == bank["day"]
        or all(series.get(d) == candidate for series in timelines.values())
    }
    return common, timelines


def canonical_values(bank, market, trace, source_hash):
    """Freeze validated, mapped records as data only. No XML, floats or formulas."""
    for group, locations in trace["rows"].items():
        records = (market if group in ("market", "unidentified") else bank)[group]
        check(records.keys() == locations.keys(), "incomplete_provenance")
    payload = json.dumps(
        [bank, market], ensure_ascii=False, sort_keys=True, allow_nan=False
    ).encode("utf8")

    def invalid_number(_):
        raise ValueError("canonical_float")

    clean_bank, clean_market = json.loads(payload, parse_float=invalid_number)
    check((clean_bank, clean_market) == (bank, market), "canonical_mismatch")
    return (
        clean_bank,
        clean_market,
        {
            **trace,
            "version": "bank-values-1",
            "source": source_hash,
            "values_sha256": sha256(payload).hexdigest(),
        },
    )


def archive_types(db, development):
    last = db.execute("SELECT max(id) FROM reports").fetchone()[0]
    if last is None:
        return []
    m = manifest(db, last)
    entries = m.get("item_types", [])
    if entries:
        check(
            (m.get("environment") == "development") == development
            and m.get("type_profile") == APPROVED_BANK_PROFILE
            and isinstance(entries, list),
            "invalid_item_type",
        )
    return entries


def saved_types(path):
    path = Path(path)
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return archive_types(db, path.name == DEV_DB)


def reviewed_profile(profile, review):
    if not review:
        return profile
    check(
        set(review) - {"types"} == {"funds", "summary", "currency"}
        and isinstance(review.get("types", []), list)
        and all(isinstance(review[k], dict) for k in ("funds", "summary", "currency")),
        "invalid_profile",
    )
    funds = review["funds"]
    existing = profile.get("_verified", {})
    check(
        len(set(funds.values())) == len(funds)
        and all(
            name.strip() == name
            and name
            and fund.strip() == fund
            and fund
            and fund.isprintable()
            and "/" not in fund
            and fund != "all"
            and existing.get(name, fund) == fund
            for name, fund in funds.items()
        ),
        "invalid_funds",
    )
    return {**profile, "_verified": {**existing, **funds}, "_review": review}


def prepare(db, raw, confirmed, deps, bank_format, unrated, review=None):
    source_hash = sha256(raw).hexdigest()
    if confirmed is None and bank_format:
        instant = datetime.now(UTC)
        stamp = "unknown-" + source_hash
    else:
        instant = datetime.fromisoformat(confirmed)
        check(instant.tzinfo and "T" in confirmed, "timezone")
        stamp = instant.astimezone(UTC).isoformat()
    trace = {} if bank_format else None
    deps = deps.copy()
    verified = deps.pop("local_funds", {})
    development = deps.pop("development", False)
    if development:
        check(
            bank_format
            and verified
            and approved_bank_profile(deps["mapping"])
            and not (review or {}).get("funds"),
            "invalid_funds",
        )
        deps["environment"] = "development"
        identities = sorted(digest([name, fund]) for name, fund in verified.items())
        last_id = db.execute("SELECT max(id) FROM reports").fetchone()[0]
        if last_id is not None:
            previous_map = manifest(db, last_id)
            check(
                previous_map.get("environment") == "development"
                and isinstance(previous_map.get("development_pairs"), list)
                and previous_map["development_pairs"]
                and set(previous_map["development_pairs"]).issubset(identities),
                "identity_changed",
            )
        deps["development_pairs"] = identities
    if verified:
        deps["fund_map_hash"] = digest(verified)
    check(
        not review or (bank_format and approved_bank_profile(deps["mapping"])),
        "invalid_profile",
    )
    saved = archive_types(db, development) if bank_format else []
    proposed = (review or {}).get("types", [])
    if saved:
        check(approved_bank_profile(deps["mapping"]), "invalid_profile")
    if review:
        single = {k: v for k, v in review.items() if k != "types"}
        if any(single.values()):
            deps["review_hash"] = digest(single)
    bank, market = parse(
        raw,
        reviewed_profile(
            {
                **deps["mapping"],
                "_verified": verified,
                "_review": {},
                "_development": development,
                "_saved_types": saved,
            },
            review,
        ),
        bank_format=bank_format,
        unrated=unrated,
        trace=trace,
    )
    if bank_format:
        if saved or proposed:
            deps["item_types"] = sorted(saved + proposed)
            deps["type_profile"] = APPROVED_BANK_PROFILE
        bank, market, trace = canonical_values(bank, market, trace, source_hash)
        # The demo policies and security market map have no authority in bank files.
        deps = {
            **deps,
            "mapping": {
                **deps["mapping"],
                "funds": sorted({h["Fund ID"] for h in bank["holdings"].values()}),
                "confirmed_unrated": unrated,
            },
            "config": {
                **deps["config"],
                "policies": [],
                "turnover": {},
                "version": "bank-no-limits-1",
            },
        }
    check(bank["day"] <= instant.date().isoformat(), "future_holdings")
    refs, writes, changes = plan(db, bank, market, stamp)
    if bank_format:
        prev = previous_market(db, stamp) if confirmed is not None else None
        pairs, timelines = valuation_history(db, bank, stamp, refs, changes)
        deps["fund_dates"] = bank["fund_dates"]
        deps["fund_pairs"] = timelines
    else:
        pairs, prev = history(db, bank, stamp, refs)
    snapshot = joined(bank, market)
    diagnostics = snapshot["issues"]
    duplicate = None
    if not writes and not changes:
        for (i,) in db.execute(
            "SELECT id FROM reports WHERE day=? AND stamp=? ORDER BY id DESC",
            (bank["day"], stamp),
        ):
            old = manifest(db, i)
            if (
                old["refs"] == refs
                and (not bank_format or old.get("canonical") == trace)
                and old.get("diagnostics") == diagnostics
                and old["config"] == deps["config"]
                and old["mapping"] == deps["mapping"]
                and old.get("item_types") == deps.get("item_types")
                and old.get("review_hash") == deps.get("review_hash")
                and old.get("fund_map_hash") == deps.get("fund_map_hash")
                and old["rules"] == deps["rules"]
            ):
                duplicate = i
                break
    m = {
        **deps,
        "refs": refs,
        "pairs": pairs,
        "previous": prev,
        "confirmed": confirmed,
        "source": source_hash,
        **({"canonical": trace} if bank_format else {}),
        "diagnostics": diagnostics,
        "approved": list(changes),
    }
    last = db.execute("SELECT max(id) FROM reports").fetchone()[0]
    fields = {
        **({"review": review} if review else {}),
        "bank_format": bank_format,
        **({"canonical": trace} if bank_format else {}),
        "unrated": unrated,
        "snapshot": snapshot,
        "stamp": stamp,
        "changes": changes,
        "duplicate": duplicate,
        "confirmed": confirmed,
        "config": deps["config"],
        "mapping_version": deps["mapping"]["version"],
    }
    return {**fields, "token": digest([last, m, fields]), "raw": raw}, m, writes


def preview(
    path,
    raw,
    confirmed,
    *,
    bank_format=False,
    unrated=False,
    require_approved=False,
    review=None,
):
    deps = dependencies(path, bank_format)
    if require_approved:
        check(bank_format and approved_bank_profile(deps["mapping"]), "invalid_profile")
    with closing(connect(path)) as db:
        db.execute("BEGIN")
        return prepare(db, raw, confirmed, deps, bank_format, unrated, review)[0]


def versions():
    return dict(
        rules(),
        issuer=issuer_rules(),
        adapter=sha256(Path(__file__).read_text(encoding="utf8").encode()).hexdigest(),
    )


def reconciliation_blocked(snapshot):
    return any(c.get("blocked") for c in snapshot.get("reconciliation", {}).values())


def commit(path, p, *, approve=False):
    with closing(connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        deps = dependencies(path, p["bank_format"])
        fresh, m, writes = prepare(
            db,
            p["raw"],
            p["confirmed"],
            deps,
            p["bank_format"],
            p["unrated"],
            p.get("review"),
        )
        check(fresh == p, "stale_preview")
        check(not reconciliation_blocked(fresh["snapshot"]), "fund_reconciliation")
        check(not fresh["changes"] or approve is True, "approval_required")
        if fresh["duplicate"]:
            return fresh["duplicate"]
        for kind, data in writes.items():
            db.execute(
                "INSERT INTO sources VALUES (?,?,?,?,?)",
                (kind, *m["refs"][kind], json.dumps(data)),
            )
        m["imported_at"] = datetime.now(UTC).isoformat()
        m["result"] = digest(valuation_build(db, m)[:2])
        check(dependencies(path, p["bank_format"]) == deps, "stale_preview")
        return db.execute(
            "INSERT INTO reports(day,stamp,manifest,hash) VALUES (?,?,?,?)",
            (fresh["snapshot"]["day"], fresh["stamp"], json.dumps(m), digest(m)),
        ).lastrowid


def build(db, m, fund=None, selected=None):
    data = {}
    for d, refs in m["pairs"].items():
        data[d] = joined(
            load(db, "bank", refs["bank"]), load(db, "market", refs["market"])
        )
    prev = m["previous"]
    previous = load(db, "market", prev)["market"] if prev else {}
    day = max(data)
    snapshot = data[day]
    if "diagnostics" in m:
        snapshot["issues"] = m["diagnostics"]
    # Do not feed unverified historical market fields into daily deltas or the 20-day window.
    inputs = {}
    for d, s in data.items():
        inputs[d] = {
            **s,
            "market": {
                sid: {
                    **row,
                    "Daily Monetary Turnover": None,
                    **(
                        {}
                        if d == day
                        else {"Gross Holding Yield": None, "Government Spread": None}
                    ),
                }
                for sid, row in s["market"].items()
            },
        }
    r = calculate(inputs, m["config"], fund=fund, selected=selected)
    vs = {d: x["bank"][1] for d, x in m["pairs"].items()}
    r.update(
        version=vs[day],
        versions=vs,
        hashes=m["pairs"],
        mapping=m["mapping"]["version"],
        quality="WARNING",
        issues=snapshot["issues"] + ["unverified_effective_date"],
        warning=None,
        previous=prev[0] if prev else None,
        stamp=m["refs"]["market"][0],
        deltas={},
        turnover_days=[],
    )
    for b in r["comparisons"].values():
        b["version"] = vs.get(b["day"])
    with localcontext(context()):
        for sid, x in r["market"].items():
            row = snapshot["market"].get(sid, {})
            old = previous.get(sid, {})
            x["triggers"] = []
            if x["trading_market"] == "IL":
                x["turnover_reason"] = "unverified_effective_date"
            x["reported_turnover"] = number(row, "Daily Monetary Turnover")
            dy = ds = None
            if x["kind"] == "bond" and row["source"] == old.get("source"):
                dy = difference(row, old, "Gross Holding Yield")
                if dy is not None:
                    dy *= 100
                if row["source"] == "Bonds":
                    ds = difference(row, old, "Government Spread")
            r["deltas"][sid] = [dy, ds]
    screened = {
        sid: dict(
            x,
            price=None,
            price_reason="unverified_effective_date"
            if x["price"] is not None
            else x["price_reason"],
        )
        for sid, x in r["market"].items()
    }
    a = evaluate({**r, "market": screened})
    return r, a, data, m


def valuation_build(db, m, fund=None, selected=None):
    """Keep the existing single-date engine and old immutable reports intact."""
    if "fund_pairs" not in m:
        return build(db, m, fund, selected) if fund or selected else build(db, m)
    dates = m["fund_dates"]
    mixed = len(set(dates.values())) > 1
    if not fund:
        check(not (mixed and selected), "select_fund_first")
        r, a, data, _ = build(db, m, None, selected)
        if mixed:
            for comparison in r["comparisons"].values():
                comparison.update(
                    day=None,
                    version=None,
                    status="UNAVAILABLE",
                    reason="mixed_fund_dates",
                    positions={},
                )
            a["daily"].update(
                day=None, version=None, status="UNAVAILABLE", reason="mixed_fund_dates"
            )
    else:
        check(fund in dates, "unknown_fund")
        pairs = m["fund_pairs"][fund]
        check(
            max(pairs) == dates[fund] and pairs[dates[fund]] == m["refs"],
            "archive_integrity",
        )
        fallback = max((d for d in pairs if d < dates[fund]), default=None)
        r, a, data, _ = build(db, {**m, "pairs": pairs}, fund, selected or fallback)
        if not selected and fallback:
            prior = r["comparisons"].pop("selected")
            if r["comparisons"]["daily"]["status"] != "VALID":
                r["comparisons"]["last_available"] = {
                    **prior,
                    "status": "WARNING",
                    "reason": "history_gap",
                }
        for d, s in data.items():
            check(s.get("fund_dates", {}).get(fund, s["day"]) == d, "archive_integrity")
            s.update(day=d, fund_dates={fund: d})
            for group in FUND_ROWS:
                if group in s:
                    s[group] = {
                        k: v for k, v in s[group].items() if k.startswith(fund + "/")
                    }
            for group in ("coverage", "bank", "reported", "reconciliation"):
                if group in s:
                    s[group] = {f: v for f, v in s[group].items() if f == fund}
    r["fund_dates"] = data[r["day"]]["fund_dates"]
    a["fund_dates"] = r["fund_dates"]
    return r, a, data, m


def compatible_rules(m):
    active = versions()
    if m["rules"] == active:
        return True
    # The adapter fingerprint includes non-calculation code. Permit only
    # known earlier adapters with the pinned calculation path,
    # unchanged engine hashes and the original result check below.
    predecessor = (
        "6295101ec235e5fa7920b18f7ee869d216606320657d399150f5d85a74463d8b"
        if "diagnostics" in m
        else "e81d71bdd1962fc720c648dbcf1027e0703b28917487bf573649ea6c017bc184"
    )
    return (
        "adapter" in active
        and (
            (
                m["mapping"]["version"] != "bank-physical-1"
                and m["rules"] == {**active, "adapter": predecessor}
            )
            or m["rules"]
            == {
                **active,
                "adapter": "202b6ed67ee2eec16d24d2c826ee69423b3211a896dc113cb23b324f0629a40a",
            }
            or m["rules"]
            == {
                **active,
                "adapter": "53bc4f222f850c95d488c616526c34c3abbe48d11294865e3cf0a60d24b24c54",
            }
            or m["rules"]
            == {
                **active,
                "adapter": "d25aac46e35f53d1c10d569ef2020c540059f0c5356e1d4584c02ac43611aa28",
            }
            or m["rules"]
            == {
                **active,
                "adapter": "1de74bf5069cdf54bd84db9efb8ec430165fe29eb7c24ba65e70a94811833b78",
            }
            or m["rules"]
            == {
                **active,
                "adapter": "d66cbe95baa06ece455b673e58ff6aa4e6cb5bb698e54d3104e469b7eea1e1f9",
            }
            or m["rules"]
            == {
                **active,
                "adapter": "1d49087557c2a093ddc0ec0a4e0321342eb7f5df30ea247b4fcaf8c921f79d46",
            }
            or m["rules"]
            == {
                **active,
                "adapter": "e105fa534001dc97e18e53accf206e4509e84572f39826f0bd0a384ce53aa254",
            }
            or (
                "diagnostics" in m
                and m["rules"]
                == {
                    **active,
                    "adapter": "afb663cebd2e90ba4ade375953c3ddd8b1077567b0dc5149615d84489eeceacf",
                }
            )
        )
        and digest([inspect.getsource(f) for f in (joined, build)])
        == "6d5f6d2b1f825243066880c9fe102be64a878c22f33abcf636a2d831821e2839"
    )


def replay(path, i, fund=None, selected=None):
    with closing(connect(path)) as db:
        db.execute("BEGIN")
        m = manifest(db, i)
        check(compatible_rules(m), "rules_changed")
        result = valuation_build(db, m)
        check(digest(result[:2]) == m["result"], "result_mismatch")
        return valuation_build(db, m, fund, selected) if fund or selected else result
