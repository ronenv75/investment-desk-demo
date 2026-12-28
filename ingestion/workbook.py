"""Read bounded static Excel values without evaluating workbook expressions."""

import json
import re
from copy import copy
from datetime import date, timedelta
from decimal import Decimal, localcontext
from pathlib import Path

from openpyxl.cell.text import Text
from openpyxl.styles.numbers import BUILTIN_FORMATS
from openpyxl.utils.cell import (
    column_index_from_string,
    get_column_letter,
    range_boundaries,
)
from openpyxl.worksheet._reader import WorkSheetParser

from . import dictionary as dd
from .reader import (
    BASE,
    NS,
    OPTIONAL_PARTS,
    PANE_PARTS,
    RID,
    SCHEMA,
    auxiliary,
    check,
    discard_metadata,
    static_parts,
    validate_package,
)
from .validation import valid

SOURCE = json.loads(Path(__file__).with_name("source.json").read_text(encoding="utf8"))
# Bounded Excel column vocabulary shared with the structural diagnostic.
COLS = [get_column_letter(index) for index in range(1, 29)]
# Semantic engine contract. Workbook positions and aliases belong to the profile.
TEXT = {
    "Fund ID",
    "Fund Name",
    "Security Name",
    "Asset ID",
    "Security ID",
    "Venue",
    "Trading Market",
    "Currency",
    "Ticker",
    "Sector",
    "Linkage Type",
    "Interest Type",
    "Unified Rating",
}
REQUIRED = {
    "Fund ID",
    "Security ID",
    "Quantity",
    "Market Value in ILS",
    "Weight in Total Fund",
    "Currency",
}
POINT_FIELDS = {
    "Weight in Total Fund",
    "Daily Price Change",
    "Gross Holding Yield",
    "Government Spread",
}


def validate_profile(source):
    check(
        isinstance(source["version"], str)
        and source["version"].strip()
        and type(source["header"]) is int
        and 1 <= source["header"] <= 5000,
        "invalid_profile",
    )
    for layout, fields in source["fields"].items():
        columns = set(fields)
        aliases = source["column_aliases"][layout]
        check(
            all(
                isinstance(options, list)
                and options
                and all(isinstance(v, str) and v.strip() for v in options)
                for options in aliases.values()
            ),
            "invalid_column_mapping",
        )
        check(
            columns == set(source["column_aliases"][layout])
            and columns <= set(COLS[: len(source["headers"][layout])])
            and 0 < len(source["headers"][layout]) <= len(COLS)
            and set(source["flexible_headers"][layout]) <= columns
            and len(set(fields.values())) == len(fields)
            and set(fields.values()) == set(SOURCE["fields"][layout].values()),
            "invalid_column_mapping",
        )
    check(source["fields"].keys() == SOURCE["fields"].keys(), "invalid_column_mapping")
    check(
        source["units"]
        == {
            **dict.fromkeys(POINT_FIELDS, "percentage_points"),
            "Market Value in ILS": "ILS",
            "Daily Monetary Turnover": "ILS_for_verified_IL",
        },
        "unsupported_units",
    )
    slots = source["sheets"].keys()
    check(
        set(source["optional_slots"]) <= slots
        and all(
            slot not in source["optional_slots"]
            for slot, kind in source["sheets"].items()
            if kind == "bank"
        )
        and set(source["multiple_slots"]) <= slots
        and set(source["bank_tabs"].values()) <= slots | {"auxiliary"}
        and set(source["sheet_aliases"]) <= slots
        and set(source["manual_unrated"]) <= slots
        and set(source["summaries"].values()) == set(SOURCE["summaries"].values()),
        "sheet_config",
    )
    ids = source["fund_ids"]
    check(
        ids is None
        or (
            isinstance(ids, list)
            and ids
            and all(isinstance(f, str) and f.strip() == f and f for f in ids)
            and len(set(ids)) == len(ids)
        ),
        "invalid_funds",
    )
    aliases = {}
    for slot in slots:
        check(isinstance(source["sheet_aliases"].get(slot, []), list), "invalid_alias")
        for label in [slot, *source["sheet_aliases"].get(slot, [])]:
            key = label_key(label)
            check(key and aliases.setdefault(key, slot) == slot, "ambiguous_alias")
    for label, slot in source["bank_tabs"].items():
        key = label_key(label)
        check(key and aliases.setdefault(key, slot) == slot, "ambiguous_alias")


def percentage_columns(source, layout):
    return tuple(
        col
        for col, field in source["fields"][layout].items()
        if source["units"].get(field) == "percentage_points"
    )


def label_key(value):
    """Normalize typography only. No substring or inferred role matching."""
    return " ".join(re.sub("[״\"“”׳’‘'\u200e\u200f]", "", value or "").split())


def sheet_slot(title, source, *, bank_format=False):
    if bank_format and title in source["bank_tabs"]:
        return source["bank_tabs"][title]
    aliases = source.get("sheet_aliases", {})
    key = label_key(title)
    matches = [
        slot
        for slot in source["sheets"]
        if title == slot
        or any(key == label_key(alias) for alias in aliases.get(slot, []))
    ]
    return matches[0] if len(matches) == 1 else None


def header_mismatches(raw, source, layout):
    expected = source["headers"][layout]
    if list(raw.values()) == expected:
        return []
    labels = source.get("column_aliases", {}).get(layout, {})
    if not labels:
        check(len(expected) == len(raw), "bad_header")
        return [k for k, v in zip(COLS, expected) if raw.get(k) != v]
    return [
        col for col, options in labels.items() if label_key(raw.get(col)) not in options
    ]


def physical_header(raw, source, layout):
    # Flexible wording is limited to profile positions. Reject known swaps.
    variable = source["flexible_headers"][layout]
    labels = source["column_aliases"][layout]
    if all(
        raw.get(col) == source["headers"][layout][COLS.index(col)] for col in labels
    ):
        return True
    if len({label_key(raw.get(col)) for col in labels}) != len(labels):
        return False
    for col in header_mismatches(raw, source, layout):
        key = label_key(raw.get(col))
        if col not in variable or not key or not any(c.isalpha() for c in key):
            return False
        if any(key in options for other, options in labels.items() if other != col):
            return False
    return True


def cell_column(cell, n, used):
    ref = cell.get("r", "")
    match = re.fullmatch(r"([A-Z]{1,3})([1-9][0-9]{0,6})", ref)
    if not match or cell.tag != NS + "c" or match[2] != str(n):
        return None
    col = match[1]
    if col in used or column_index_from_string(col) > 16384:
        return None
    used.add(col)
    return col


def numeric(value):
    check(
        value
        and re.fullmatch(
            r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?", value
        ),
        "invalid_number",
    )
    check(len(value) <= 256, "number_range")
    d = Decimal(value)
    check(
        abs(d.as_tuple().exponent) <= 256 and abs(d.adjusted()) <= 256, "number_range"
    )
    v = format(d, "f")
    check(len(v) <= 256, "number_range")
    return v


def day(value, epoch):
    check(value, "missing_date")
    if re.fullmatch(r"\d+(?:\.0+)?", value):
        n = int(Decimal(value))
        check(60 < n < 2900000, "invalid_date")
        return (epoch + timedelta(days=n)).isoformat()
    return date.fromisoformat(value.removesuffix("T00:00:00")).isoformat()


def read_value(parser, cell):
    """OpenPyXL 3.1.5 cell decoder over already validated SpreadsheetML.

    Keep original numeric/date tokens for Decimal and the bank epoch rules.
    Never give OpenPyXL an archive or let it follow workbook relationships.
    """
    kind = cell.get("t", "n")
    if kind in {"n", "d"}:
        cell = copy(cell)
        cell.attrib = {**cell.attrib, "t": "str"}
    elif kind == "s":
        check(
            0 <= index_id(cell[0].text) < len(parser.shared_strings),
            "invalid_shared_string_reference",
        )
    parsed = parser.parse_cell(cell)
    check(parsed["data_type"] != "f", "formula_or_link")
    return parsed["value"]


# Unit checks apply to numeric point fields only. Never use a rule's predicate
# or priority to exclude another possible number format.
PERCENT = "percentage_format"
UNKNOWN = "unresolved_format"


def index_id(raw):
    return int(raw) if raw and re.fullmatch(r"[0-9]{1,10}", raw) else -1


def scaling(code):
    if not code or not code.strip():
        return UNKNOWN
    # Quoted strings and escaped characters are literal display text.
    operators = re.sub(r'"[^"]*"|\\.|_.|\*.', "", code)
    if "%" in operators:
        return PERCENT
    if (
        '"' in operators
        or operators.endswith("\\")
        or re.search(r"_x[0-9a-f]{4}_", code, re.IGNORECASE)
    ):
        return UNKNOWN
    return None


class UnitStyles:
    def __init__(self, root):
        self.formats = {}
        for fmt in root.findall(NS + "numFmts/" + NS + "numFmt"):
            key = index_id(fmt.get("numFmtId"))
            self.formats[key] = (
                UNKNOWN if key in self.formats else scaling(fmt.get("formatCode"))
            )
        bases = [self.number(x) for x in root.findall(NS + "cellStyleXfs/" + NS + "xf")]
        self.cells = []
        for cell in root.find(NS + "cellXfs"):
            reason = self.number(cell)
            if "xfId" in cell.attrib and cell.get("applyNumberFormat") not in (
                "1",
                "true",
            ):
                base = index_id(cell.get("xfId"))
                reason = reason or (bases[base] if 0 <= base < len(bases) else UNKNOWN)
            self.cells.append(reason)
        groups = root.findall(NS + "dxfs")
        self.differential = []
        if len(groups) == 1:
            group = groups[0]
            if index_id(group.get("count", str(len(group)))) == len(group):
                self.differential = [self.dxf(x) for x in group]

    def number(self, fmt):
        key = index_id(fmt.get("numFmtId", "0"))
        if key in (9, 10):
            return PERCENT
        if key < 0:
            return UNKNOWN
        if "formatCode" in fmt.attrib:
            reason = scaling(fmt.get("formatCode"))
            if reason:
                return reason
            # A differential style may define its own custom format inline.
            return self.formats.get(key)
        if key in self.formats:
            return self.formats[key]
        return None if key in BUILTIN_FORMATS else UNKNOWN

    def dxf(self, node):
        if node.tag != NS + "dxf" or node.attrib:
            return UNKNOWN
        allowed = {
            NS + x
            for x in ("font", "fill", "border", "alignment", "protection", "numFmt")
        }
        if any(child.tag not in allowed for child in node):
            return UNKNOWN
        formats = list(node.iter(NS + "numFmt"))
        if not formats:
            return None
        if len(formats) != 1 or formats[0] not in node:
            return UNKNOWN
        fmt = formats[0]
        if len(fmt) or not fmt.attrib or fmt.attrib.keys() - {"numFmtId", "formatCode"}:
            return UNKNOWN
        return self.number(fmt)

    def rule(self, rule):
        if rule.tag != NS + "cfRule":
            return UNKNOWN
        if any(
            child.tag not in {NS + "colorScale", NS + "dataBar", NS + "iconSet"}
            for child in rule
        ):
            return UNKNOWN
        if "dxfId" not in rule.attrib:
            return None if len(rule) else UNKNOWN
        key = index_id(rule.get("dxfId"))
        return self.differential[key] if 0 <= key < len(self.differential) else UNKNOWN

    def conditional(self, root, points):
        # Bounded bit masks avoid expanding whole-sheet references into cells.
        blocked = {col: {PERCENT: 0, UNKNOWN: 0} for col in points}
        for group in root.findall(NS + "conditionalFormatting"):
            reasons = {self.rule(rule) for rule in group}
            if reasons == {None}:
                continue
            reason = PERCENT if PERCENT in reasons else UNKNOWN
            refs = group.get("sqref", "").split()
            for ref in refs or [""]:
                try:
                    left, start, right, stop = range_boundaries(ref)
                    if 0 in (start, stop):
                        raise ValueError
                    left, right = left or 1, right or 16384
                    start, stop = start or 1, stop or 1048576
                    if not ref or not (
                        1 <= left <= right <= 16384 and 1 <= start <= stop <= 1048576
                    ):
                        raise ValueError
                except ValueError:
                    # Cannot prove that this rule misses a mapped input.
                    for masks in blocked.values():
                        masks[UNKNOWN] = -1
                    break
                if start > 5000:
                    continue
                mask = (1 << (min(stop, 5000) + 1)) - (1 << start)
                for col in points:
                    if left <= COLS.index(col) + 1 <= right:
                        blocked[col][reason] |= mask
        return blocked


def retain_columns(root, shared, records, width):
    parser = WorkSheetParser(None, shared, data_only=False)
    by_number = {int(row.get("r")): row for row in root.find(NS + "sheetData")}
    originals = {}
    for n, raw, errors in records:
        for col in COLS[:width]:
            raw.setdefault(col, None)
        for cell in by_number[n]:
            col = cell.get("r").rstrip("0123456789")
            if (
                len(cell)
                and col in COLS[:width]
                and cell.get("t", "n") == "n"
                and raw.get(col) is not None
                and cell[0].text != raw[col]
            ):
                originals.setdefault(n, {})[col] = cell[0].text
            if (
                not len(cell)
                or col not in COLS[:width]
                or col in errors
                or raw.get(col) is not None
            ):
                continue
            val = read_value(parser, cell)
            if cell.get("t") == "e":
                errors[col] = val
            elif val is not None:
                check(len(str(val)) <= 256, "text_limit")
                raw[col] = str(val)
    return originals


def repeated_market_header(raw, headers, source, layout, errors, row, first, shared):
    """Require the ID heading plus corroborating headings, never a lone label."""
    if not headers or layout not in ("Equities", "bonds"):
        return False
    aliases = source["column_aliases"][layout]
    id_heading = label_key(raw["B"])
    if not id_heading or (
        id_heading != label_key(headers["B"]) and id_heading not in aliases["B"]
    ):
        return False
    present = {col: label_key(raw[col]) for col in aliases if label_key(raw[col])}
    original = market_values(first, shared, "B")
    candidate = market_values(row, shared, "B")
    check(
        not errors
        and len(present) >= 3
        and all(
            text == label_key(headers[col]) or text in aliases[col]
            for col, text in present.items()
        )
        and all(original.get(k) == v for k, v in candidate.items() if k not in aliases),
        f"ambiguous_market_header {row.attrib['r']}",
    )
    return True


def numeric_security_id(value):
    number = Decimal(value)
    check(
        number >= 0 and number == int(number) and len(str(int(number))) <= 15,
        "invalid_id",
    )
    return str(int(number))


def market_values(row, shared, id_column):
    """Compare every populated column, including fields outside the financial map."""
    values = {}
    parser = WorkSheetParser(None, shared, data_only=False)
    for cell in row:
        col = cell.attrib["r"].rstrip("0123456789")
        if not len(cell) or col == id_column:
            continue
        kind = cell.get("t", "n")
        if kind in ("s", "str", "inlineStr"):
            values[col] = ("text", read_value(parser, cell))
        else:
            values[col] = (kind, cell[0].text)
    return values


def rows(
    root,
    shared,
    width,
    source,
    layout,
    styles,
    name,
    bank_format,
    issues,
    trace=None,
    audit=None,
    dictionary_market=False,
    numeric_ids=None,
):
    header = source["header"]
    mapped = source["column_aliases"][layout] if bank_format else None
    check(root.tag == NS + "worksheet" and len(root.findall(NS + "sheetData")) == 1)
    seen = set()
    headers = None
    header_row = None
    points = percentage_columns(source, layout)
    conditional = styles.conditional(root, points)
    defaults = {}
    outside = 0
    parser = WorkSheetParser(None, shared, data_only=False)
    for column in root.findall(NS + "cols/" + NS + "col"):
        start = int(column.attrib["min"])
        stop = min(int(column.attrib["max"]), width)
        check(start >= 1, "invalid_column")
        for index in range(start, stop + 1):
            defaults[COLS[index - 1]] = column.get("style", "0")
    for row in root.find(NS + "sheetData"):
        n = int(row.attrib["r"])
        check(
            row.tag == NS + "row" and 1 <= n <= 5000 and n not in seen,
            "row_limit_or_duplicate",
        )
        seen.add(n)
        raw = dict.fromkeys(COLS[:width])
        extra_values = False
        errors = {}
        used = set()
        for cell in row:
            col = cell_column(cell, n, used)
            check(col is not None, "invalid_address")
            ref = cell.attrib["r"]
            typ = cell.get("t", "n")
            if not len(cell):
                continue
            check(
                len(cell) == 1
                and cell[0].tag == NS + ("is" if typ == "inlineStr" else "v")
            )
            if col not in raw or (mapped is not None and col not in mapped):
                # Package-level formula, link and XML checks already ran on all columns.
                check(bank_format, "outside_mapping")
                check(
                    typ in {"inlineStr", "s", "str", "d", "n", "e", "b"},
                    "unsupported_type",
                )
                if (
                    dictionary_market
                    and col in COLS[: 24 if layout == "Equities" else 20]
                ):
                    extra_values = True
                outside += 1
                continue
            if col in conditional and n > header and typ != "e":
                for reason, mask in conditional[col].items():
                    check(not (mask & (1 << n)), f"{reason} {name}!{ref}")
            check(typ in {"inlineStr", "s", "e", "n", "d", "str"}, "unsupported_type")
            v = read_value(parser, cell)
            if typ == "e":
                errors[col] = v
                v = None
            elif typ == "n" and v is not None:
                style = index_id(cell.get("s", row.get("s", defaults.get(col, "0"))))
                check(0 <= style < len(styles.cells), f"{UNKNOWN} {name}!{ref}")
                if col in points and styles.cells[style]:
                    raise ValueError(f"{styles.cells[style]} {name}!{ref}")
                v = numeric(v)
                if source["fields"][layout].get(col) == "Security ID":
                    if bank_format and numeric_ids is not None:
                        numeric_ids.add(n)
                    else:
                        v = numeric_security_id(v)
            check(len(v or "") <= 256, "text_limit")
            raw[col] = v or None
        if n == header:
            header_row = row
            if audit is not None:
                audit["headers"] = raw
                audit["valid"] = (
                    physical_header(raw, source, layout)
                    and not errors
                    and all(raw[k] for k in source["fields"][layout])
                    and len([v for v in raw.values() if v])
                    == len({v for v in raw.values() if v})
                )
                headers = raw
                continue
            check(
                physical_header(raw, source, layout)
                if bank_format
                else not header_mismatches(raw, source, layout),
                "bad_header",
            )
            check(
                not errors
                and len([v for v in raw.values() if v])
                == len({v for v in raw.values() if v})
                and all(raw[k] for k in source["fields"][layout]),
                "bad_header",
            )
            headers = raw
        elif (
            bank_format
            and n > header
            and repeated_market_header(
                raw, headers, source, layout, errors, row, header_row, shared
            )
        ):
            if trace is not None:
                trace["preamble_or_repeat_rows"] += 1
                trace.setdefault("market_headers", {}).setdefault(name, []).append(n)
            continue
        elif (
            trace is not None
            and (any(raw.values()) or errors)
            and (n < header or raw == headers)
        ):
            trace["preamble_or_repeat_rows"] += 1
        elif (
            n > header
            and (any(raw.values()) or errors or extra_values)
            and raw != headers
        ):
            check(headers, "bad_header")
            yield n, raw, errors
    check(headers, "bad_header")
    if outside:
        if trace is not None:
            trace["outside_mapping"] += outside
        issues.append(f"{layout} {outside} outside_mapping")


def verified_funds(records, col, allowed, verified=None):
    """Two passes: trust explicit IDs only, never propagate a prior row."""
    ids, names = {}, {}
    fid, label = col["Fund ID"], col["Fund Name"]
    for _, raw, errors in records:
        fund, name = raw[fid], raw[label]
        check(fid not in errors, "unexpected_fund")
        if not fund or not fund.strip():
            continue
        check(
            fund == fund.strip()
            and "/" not in fund
            and fund != "all"
            and (allowed is None or fund in allowed),
            "unexpected_fund",
        )
        if name and name.strip() and label not in errors:
            ids.setdefault(name, set()).add(fund)
            names.setdefault(fund, set()).add(name)
    for name, fund in (verified or {}).items():
        check(
            (allowed is None or fund in allowed)
            and ids.setdefault(name, {fund}) == {fund}
            and names.setdefault(fund, {name}) == {name},
            "unexpected_fund",
        )
    mapping = {}
    for _, raw, errors in records:
        if (raw[fid] or "").strip():
            continue
        name = raw[label]
        candidates = ids.get(name, set())
        check(
            label not in errors
            and name
            and name.strip() == name
            and len(candidates) == 1,
            "unexpected_fund",
        )
        fund = next(iter(candidates))
        check(names[fund] == {name}, "unexpected_fund")
        mapping[name] = fund
    if mapping or verified:
        check(
            all(len(group) == 1 for table in (ids, names) for group in table.values()),
            "unexpected_fund",
        )
    return mapping


BANK_CODES = {"01": "ILS", "02": "USD"}
ACCOUNTING = "Accounting Item"
CONTROL = "Fund Summary"
INFO = "Information / Control"


def dictionary_role(code, description):
    desc = label_key(description)
    if not desc or code not in dd.LABELS:
        return dd.PENDING
    if code in dd.SECURITIES:
        return dd.PENDING if desc in NON_SECURITY_LABELS else dd.SECURITY
    if desc != label_key(dd.LABELS[code]) and not (
        code == "100" and desc.split()[0] in DEPOSIT_WORDS
    ):
        return dd.PENDING
    if code in dd.ACCOUNT_CODES:
        return ACCOUNTING
    if code in dd.REPORT_CODES:
        return "NAV" if code == "300" else CONTROL
    return INFO


def dictionary_blocker(code, description, errors):
    """Why a dictionary row stays unclassified; None when it is not blocked."""
    if {"C", "D"} & set(errors):
        return "invalid_cell"
    if not (code or "").strip():
        return "missing_code"
    if not label_key(description):
        return "missing_description"
    if code in dd.LABELS:
        return "conflict" if dictionary_role(code, description) == dd.PENDING else None
    return "unknown_code"


DEPOSIT_WORDS = {dd.LABELS["100"].split()[0], "פקדון"}
NON_SECURITY_LABELS = {
    label_key(v) for k, v in dd.LABELS.items() if k not in dd.SECURITIES
}


def dictionary_decisions(records, source, review):
    saved = type_map(source.get("_saved_types", []), source)
    new = type_map(review.get("types", []), source)
    check(
        not review.get("summary") and not saved.keys() & new.keys(), "invalid_item_type"
    )
    known = saved | new
    code_roles = {}
    current_codes = {dd.code_of(row["D"]) for _, row, _ in records}
    for (code, _), role in known.items():
        if code not in dd.LABELS and code in current_codes:
            check(code_roles.setdefault(code, role) == role, "invalid_item_type")
    result = {}
    matched = set()
    for n, row, err in records:
        code = dd.code_of(row["D"])
        pair = (code, row["C"])
        role = dictionary_role(*pair)
        if code in dd.LABELS:
            if pair in known and known[pair] != role:
                role = dd.PENDING
        elif code and row["C"] and pair in known:
            role = known[pair]
            check(role in {dd.SECURITY, ACCOUNTING, INFO, CONTROL}, "invalid_item_type")
            matched.add(pair)
        if "C" in err or "D" in err:
            role = dd.PENDING
        if role == dd.SECURITY:
            check((row["E"] or "").strip() and "E" not in err, "invalid_security")
        result[str(n)] = role
    check(new.keys() <= matched, "invalid_item_type")
    return result


def type_map(entries, source):
    roles = set(source["summaries"].values()) | {ACCOUNTING, CONTROL, INFO, dd.SECURITY}
    result = {}
    for entry in entries:
        check(
            isinstance(entry, list)
            and len(entry) == 3
            and all(isinstance(v, str) and v.strip() for v in entry),
            "invalid_item_type",
        )
        code, description, role = entry
        pair = (code, description)
        check(
            pair not in result
            and role in roles
            and label_key(description)
            and label_key(description) not in source["summaries"],
            "invalid_item_type",
        )
        result[pair] = role
    return result


def classified_rows(records, col, source, eligible, review):
    saved = type_map(source.get("_saved_types", []), source)
    new = type_map(review.get("types", []), source)
    check(not saved.keys() & new.keys(), "invalid_item_type")
    roles = saved | new
    decisions = review.get("summary", {}).copy()
    matched = set()
    for n, row, _ in records:
        if str(n) not in eligible:
            continue
        pair = (row[col["Asset ID"]], row[col["Security Name"]])
        if pair in roles:
            check(str(n) not in decisions, "invalid_item_type")
            decisions[str(n)] = roles[pair]
            matched.add(pair)
    check(new.keys() <= matched, "invalid_item_type")
    return decisions


def bank_currency(token, aliases):
    if token in BANK_CODES:
        return BANK_CODES[token]
    normalized = aliases.get(token, token)
    check(normalized in BANK_CODES.values(), "invalid_currency")
    return normalized


def reconcile(bank, col, strict=False):
    """Compare independently grouped raw amounts to the accepted holdings and official NAV."""
    from financial.metrics import context

    with localcontext(context()):
        controls = {}
        totals = {}
        for group in ("holdings", "summaries", "accounting", "information", "pending"):
            for key, entry in bank.get(group, {}).items():
                fund = key.split("/", 1)[0]
                raw = entry["raw"]
                direct = (raw[col["Fund ID"]] or "").strip()
                check((direct or entry.get("resolved_fund")) == fund, "fund_assignment")
                c = controls.setdefault(
                    fund, {"holdings": 0, "summaries": 0, "by_name": 0}
                )
                c[group] = c.get(group, 0) + 1
                c["by_name"] += int(not direct)
                if group == "holdings":
                    check(
                        entry["Fund ID"] == fund
                        and entry["Security ID"] == raw[col["Security ID"]].strip(),
                        "fund_assignment",
                    )
                    totals[fund] = totals.get(fund, Decimal(0)) + Decimal(
                        numeric(raw[col["Market Value in ILS"]])
                    )
        accepted = {}
        for h in bank["holdings"].values():
            fund = h["Fund ID"]
            accepted[fund] = accepted.get(fund, Decimal(0)) + Decimal(
                h["Market Value in ILS"]
            )
        check(accepted == totals, "fund_amount_mismatch")
        items = {}
        weights = {}
        for group in ("holdings", "accounting"):
            for key, entry in bank.get(group, {}).items():
                fund = entry["Fund ID"]
                amount = Decimal(entry["Market Value in ILS"])
                if group == "accounting":
                    check(
                        fund == key.split("/", 1)[0]
                        and amount
                        == Decimal(numeric(entry["raw"][col["Market Value in ILS"]])),
                        "fund_amount_mismatch",
                    )
                    items[fund] = items.get(fund, Decimal(0)) + amount
                weight = entry.get("Weight in Total Fund")
                if weight is not None:
                    weights.setdefault(fund, []).append(
                        (group, key, amount, Decimal(weight))
                    )
        for fund, c in controls.items():
            if fund not in totals and c.get("pending"):
                c.update(
                    total=None,
                    accounting_total=None,
                    calculated_nav=None,
                    nav=bank["bank"].get(fund, {}).get("NAV"),
                    difference=None,
                    weight_errors=0,
                    exposure_errors=0,
                )
                continue
            total = totals[fund]
            nav = bank["bank"].get(fund, {}).get("NAV")
            if strict:
                official = Decimal(nav) if nav is not None else None
                adjustments = items.get(fund, Decimal(0))
                calculated = total + adjustments
                discrepancies = [
                    [group, key]
                    for group, key, amount, weight in weights.get(fund, ())
                    if official is None or amount * 100 != weight * official
                ]
                errors = len(discrepancies)
                for field in (
                    "Equity Exposure",
                    "FX Exposure",
                    "Positive Bond Exposure",
                    "Negative Bond Exposure",
                ):
                    metrics = bank["bank"].get(fund, {})
                    pct, ils = metrics.get(field), metrics.get(field + " ILS")
                    if field in metrics and (
                        official is None
                        or pct is None
                        or ils is None
                        or Decimal(ils) * 100 != Decimal(pct) * official
                    ):
                        discrepancies.append(["summaries", fund + "/" + field])
                exposure_errors = len(discrepancies) - errors
                c.update(
                    accounting=c.get("accounting", 0),
                    accounting_total=format(adjustments, "f"),
                    calculated_nav=format(calculated, "f"),
                    weight_errors=errors,
                    exposure_errors=exposure_errors,
                    discrepancies=discrepancies,
                    blocked=bool(
                        not official
                        or calculated != official
                        or errors
                        or exposure_errors
                    ),
                )
                total = calculated
            c.update(
                total=format(totals[fund], "f"),
                nav=nav,
                difference=None if nav is None else format(total - Decimal(nav), "f"),
            )
        if bank.get("dictionary"):
            dd.allocation(bank, controls)
        return controls


def parse(raw, source=None, *, bank_format=False, unrated=False, trace=None):
    try:
        with localcontext() as ctx:
            ctx.prec = 512
            return extract(
                raw, SOURCE if source is None else source, bank_format, unrated, trace
            )
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("invalid_workbook") from exc


def extract(raw, source, bank_format, unrated, trace=None, audit=None):
    validate_profile(source)
    files = dict(static_parts(raw, consolidated=True, bank_format=bank_format))
    if trace is not None:
        trace.update(
            isolated_taskpanes=int(bool(PANE_PARTS.intersection(files))),
            auxiliary_parts=sum(auxiliary(path) for path in files),
            office_parts=len(OPTIONAL_PARTS.intersection(files)),
            defined_names=len(
                files["xl/workbook.xml"].findall(
                    NS + "definedNames/" + NS + "definedName"
                )
            ),
            extension_groups=sum(
                1
                for root in files.values()
                for node in root.iter()
                if node.tag.endswith("}extLst")
            ),
            outside_mapping=0,
            auxiliary_cells=0,
            preamble_or_repeat_rows=0,
            identical_market_rows=0,
            rows={"holdings": {}, "summaries": {}, "market": {}},
        )
    if bank_format:
        discard_metadata(files)
    lookup = validate_package(files, bank_format=bank_format)
    styles = UnitStyles(files["xl/styles.xml"])
    shared = [Text.from_tree(i).content for i in files.get("xl/sharedStrings.xml", [])]
    book = files["xl/workbook.xml"]
    props = book.find(NS + "workbookPr")
    epoch = (
        date(1904, 1, 1)
        if props is not None and props.get("date1904") in ("1", "true")
        else date(1899, 12, 30)
    )
    sheets = source["sheets"]
    check(
        set(sheets.values()) == {"bank", "Equities", "rated", "unrated", "Government"}
        and list(sheets.values()).count("bank") == 1,
        "sheet_config",
    )
    seen = set()
    paths = set()
    ids = set()
    bank = {"holdings": {}, "bank": {}, "summaries": {}, "issues": []}
    market = {"market": {}, "issues": []}
    dictionary = False
    dates = set()
    fund_dates = {}
    check(len(book.findall(NS + "sheets")) == 1)
    funds = set()
    allowed = source["fund_ids"] if bank_format else source["funds"]
    if bank_format or unrated:
        slots = [
            sheet_slot(tab.get("name", ""), source, bank_format=bank_format)
            for tab in book.find(NS + "sheets")
        ]
        candidate = (
            bank_format
            and source["manual_unrated"]
            and len(slots) == len(source["manual_unrated"]) + 1
            and set(slots) == set(source["manual_unrated"]) | {None}
        )
        check(not unrated or candidate, "invalid_unrated_confirmation")
        check(not candidate or unrated, "unknown_sheet_confirm_unrated")
    tabs = source["bank_tabs"] if bank_format else {}
    groups = {
        slot: {name for name, role in tabs.items() if role == slot}
        for slot in source["multiple_slots"]
    }
    titles = set()
    present = {}
    ordered = list(book.find(NS + "sheets"))
    if bank_format:
        ordered.sort(
            key=lambda tab: (
                sheets.get(sheet_slot(tab.get("name", ""), source, bank_format=True))
                != "bank"
            )
        )
    for sheet in ordered:
        name = sheet.attrib["name"]
        slot = sheet_slot(name, source, bank_format=bank_format)
        if slot is None and unrated:
            choices = [slot for slot, kind in sheets.items() if kind == "unrated"]
            check(len(choices) == 1, "invalid_unrated_confirmation")
            slot = choices[0]
            market["issues"].append("unrated confirmed_role")
        path = lookup[sheet.attrib[RID]]
        num = sheet.attrib["sheetId"]
        check(
            sheet.tag == NS + "sheet"
            and re.fullmatch("[1-9][0-9]*", num)
            and num not in ids
            and slot is not None
            and name.casefold() not in titles
            and (
                slot not in seen
                or slot == "auxiliary"
                or (slot in groups and name in groups[slot] and present.get(slot))
            )
            and path not in paths
            and path.startswith("xl/worksheets/"),
            "unknown_sheet",
        )
        titles.add(name.casefold())
        if name in groups.get(slot, ()):
            present.setdefault(slot, set()).add(name)
        paths.add(path)
        ids.add(num)
        if slot == "auxiliary":
            if trace is not None:
                trace["auxiliary_cells"] += sum(
                    1 for cell in files[path].iter(NS + "c") if len(cell)
                )
            check(files[path].tag == NS + "worksheet", "invalid_component")
            continue
        seen.add(slot)
        kind = sheets[slot]
        isbank = kind == "bank"
        eq = kind == "Equities"
        issues = (bank if isbank else market)["issues"]
        layout = kind if kind in ("bank", "Equities") else "bonds"
        fields = source["fields"][layout]
        col = {label: k for k, label in fields.items()}
        numeric_ids = set()
        records = rows(
            files[path],
            shared,
            len(source["headers"][layout]),
            source,
            layout,
            styles,
            name,
            bank_format,
            issues,
            trace,
            audit if isbank else None,
            dictionary_market=dictionary and not isbank,
            numeric_ids=numeric_ids,
        )
        if audit is not None and isbank:
            root = files[path]
            audit["records"] = list(records)
            audit["merges"] = [x.get("ref", "") for x in root.iter(NS + "mergeCell")]
            audit["occupied"] = {
                int(row.get("r")): [
                    cell.get("r").rstrip("0123456789") for cell in row if len(cell)
                ]
                for row in root.find(NS + "sheetData")
            }
            audit["outline"] = {
                int(row.get("r")): row.get("outlineLevel", "0")
                for row in root.find(NS + "sheetData")
            }
            return audit
        if dictionary and not isbank:
            records = list(records)
            originals = retain_columns(files[path], shared, records, 24 if eq else 20)
        if isbank and bank_format:
            records = list(records)
            accounting_seen = set()
            records_bank = records
            bank_columns = col
            review = source.get("_review", {})
            currency = review.get("currency", {})
            eligible = {
                str(n)
                for n, row, err in records
                if not (row[col["Security ID"]] or "").strip()
                and label_key(row[col["Security Name"]])
                and label_key(row[col["Security Name"]]) not in source["summaries"]
                and not err
            }
            dictionary = dd.uses_dictionary(records)
            if dictionary:
                originals = retain_columns(files[path], shared, records, 28)
                bank.update(dictionary="0.2", reported={}, provisional=[])
                summary = dictionary_decisions(records, source, review)
            else:
                summary = classified_rows(records, col, source, eligible, review)
            check(
                dictionary
                or set(summary) <= eligible
                and set(summary.values())
                <= set(source["summaries"].values()) | {ACCOUNTING, CONTROL, INFO},
                "invalid_summary",
            )
            tokens = {
                row[col["Currency"]]
                for n, row, err in records
                if (
                    (row[col["Security ID"]] or "").strip()
                    or summary.get(str(n)) == ACCOUNTING
                )
                and col["Currency"] not in err
            }
            check(
                all(
                    k
                    and k.strip()
                    and k in tokens
                    and not valid("Currency", k)
                    and v == k.strip().upper()
                    and v in BANK_CODES.values()
                    for k, v in currency.items()
                ),
                "invalid_currency",
            )
            development = source.get("_development", False)
            if development:
                check(
                    source.get("_verified")
                    and not review.get("funds")
                    and all(
                        not (row[col["Fund ID"]] or "").strip() for _, row, _ in records
                    ),
                    "invalid_funds",
                )
            strict = (
                dictionary
                or development
                or ACCOUNTING in summary.values()
                or CONTROL in summary.values()
                or INFO in summary.values()
                or bool(review.get("types"))
                or bool(source.get("_saved_types"))
                or any(row[col["Currency"]] in BANK_CODES for _, row, _ in records)
            )
            mapping = verified_funds(records, col, allowed, source.get("_verified"))
        if not isbank:
            market_rows = {
                int(row.attrib["r"]): row for row in files[path].find(NS + "sheetData")
            }
            first_market_row = {}
            signatures = {}
        for n, r, errors in records:
            if n in numeric_ids and (
                not isbank or not dictionary or summary.get(str(n)) == dd.SECURITY
            ):
                id_column = col["Security ID"]
                token = r[id_column]
                r[id_column] = numeric_security_id(token)
                if dictionary and token != r[id_column]:
                    originals.setdefault(n, {}).setdefault(id_column, token)
            loc = f"{name} {n}"
            issues.extend(f"{loc} {k} Excel" for k in errors)

            def value(
                k,
                text=False,
                required=False,
                *,
                r=r,
                issues=issues,
                loc=loc,
                errors=errors,
            ):
                v = r[k]
                # retain_columns preserves explicit empty strings in raw.
                # Apply the numeric contract to those cells too.
                if v is not None and not text:
                    try:
                        v = numeric(v)
                    except ValueError:
                        v = None
                if v is None:
                    check(not required, f"missing_required {loc} {k}")
                    if k not in errors:
                        issues.append(f"{loc} {k} missing")
                return v

            entry = {"raw": r, "errors": errors, "sheet": name}
            if dictionary:
                entry["source_row"] = n
                if n in originals:
                    entry["source_tokens"] = originals[n]
            if isbank:
                f = r[col["Fund ID"]]
                if bank_format and not (f or "").strip():
                    f = mapping[r[col["Fund Name"]]]
                    entry["resolved_fund"] = f
                check(
                    f
                    and f.strip() == f
                    and "/" not in f
                    and f != "all"
                    and (allowed is None or f in allowed),
                    f"unexpected_fund {loc}",
                )
                if bank_format:
                    check(f.startswith("DEV-") == development, "invalid_funds")
                funds.add(f)
                desc = label_key(r[col["Security Name"]])
                field = source["summaries"].get(desc)
                if bank_format and str(n) in summary:
                    field = summary[str(n)]
                    entry["confirmed_summary"] = field
                if dictionary:
                    code = dd.code_of(r["D"])
                    entry.update(asset_code=code, classification=field)
                    entry.pop("confirmed_summary", None)
                    if code in dd.PROVISIONAL and code not in bank["provisional"]:
                        bank["provisional"].append(code)
                    if field == dd.SECURITY:
                        field = None
                    if code == "100":
                        entry["credit_bank"] = r.get("X")
                    if code in dd.REPORT_CODES and field != dd.PENDING:
                        reports = bank["reported"].setdefault(f, {})
                        check(code not in reports, "duplicate_summary")
                        reports[code] = {"H": r["H"], "K": r["K"]}

                if r[col["Holdings Date"]] or col["Holdings Date"] in errors:
                    valuation = day(r[col["Holdings Date"]], epoch)
                    if bank_format:
                        check(
                            fund_dates.setdefault(f, valuation) == valuation,
                            f"conflicting_fund_date {n}",
                        )
                    else:
                        dates.add(valuation)
                holding_fields = any(
                    r[k] is not None or k in errors
                    for k in (col["Asset ID"], col["Security ID"], col["Quantity"])
                )
                sid = r[col["Security ID"]]
                if bank_format:
                    sid = (sid or "").strip()
                    if field and not sid and col["Security ID"] not in errors:
                        holding_fields = False
                if dictionary and field:
                    holding_fields = False
                if bank_format and field in (INFO, dd.PENDING):
                    group = "pending" if field == dd.PENDING else "information"
                    entry["Fund ID"] = f
                    key = f + "/" + str(n)
                    bank.setdefault(group, {})[key] = entry
                    if trace is not None:
                        trace["rows"].setdefault(group, {})[key] = n
                    continue
                if bank_format and field == ACCOUNTING:
                    signature = (
                        f,
                        tuple(
                            (k, v)
                            for k, v in sorted(r.items())
                            if k not in (col["Fund ID"], col["Fund Name"])
                        ),
                    )
                    check(signature not in accounting_seen, "duplicate_accounting")
                    accounting_seen.add(signature)
                    token = r[col["Currency"]]
                    entry["Currency"] = (
                        "ILS"
                        if dictionary and code == "100" and token == "05"
                        else bank_currency(token, currency)
                        if token
                        else None
                    )
                    entry["Fund ID"] = f
                    entry["Market Value in ILS"] = value(
                        col["Market Value in ILS"], required=True
                    )
                    weight = col["Weight in Total Fund"]
                    entry["Weight in Total Fund"] = (
                        numeric(r[weight]) if r[weight] is not None else None
                    )
                    key = f + "/" + str(n)
                    bank.setdefault("accounting", {})[key] = entry
                    if trace is not None:
                        trace["rows"].setdefault("accounting", {})[key] = n
                    continue
                if bank_format and not sid and not field:
                    check(not strict, "unclassified_record")
                    bank["issues"].append(f"{loc} unverified_summary")
                check(not (field and holding_fields), f"conflicting_row {name}!{n}")
                if desc and not holding_fields:
                    key = (
                        f
                        + "/"
                        + (
                            ("control/" + str(n))
                            if field == CONTROL
                            else (field or desc)
                        )
                    )
                    check(key not in bank["summaries"], f"duplicate_summary {loc}")
                    bank["summaries"][key] = entry
                    if trace is not None:
                        trace["rows"]["summaries"][key] = n
                    if field and field != CONTROL:
                        official = bank["bank"].setdefault(f, {})
                        if field != "Bond Duration":
                            official[field + " ILS"] = value(col["Market Value in ILS"])
                            official[field] = (
                                official[field + " ILS"]
                                if field == "NAV"
                                else value(col["Weight in Total Fund"])
                            )
                    continue
                check(r[col["Holdings Date"]], "missing_date")
                if bank_format:
                    r = {
                        **r,
                        col["Currency"]: bank_currency(r[col["Currency"]], currency),
                    }
                check(
                    sid
                    and sid.strip() == sid
                    and valid("Currency", r[col["Currency"]] or ""),
                    f"invalid_holding {loc}",
                )
                if bank_format:
                    r = {**r, col["Fund ID"]: f, col["Security ID"]: sid}
                key = f + "/" + sid
                check(key not in bank["holdings"], f"duplicate_holding {loc}")
                entry.update(
                    {
                        label: value(k, label in TEXT, label in REQUIRED, r=r)
                        for k, label in fields.items()
                        if label != "Holdings Date"
                    }
                )
                bank["holdings"][key] = entry
                if trace is not None:
                    trace["rows"]["holdings"][key] = n
            else:
                sid = r[col["Security ID"]]
                if bank_format:
                    sid = (sid or "").strip()
                    if not sid:
                        key = name + "/" + str(n)
                        market.setdefault("unidentified", {})[key] = entry
                        issues.append(f"{loc} unidentified_market")
                        if trace is not None:
                            trace["rows"].setdefault("unidentified", {})[key] = n
                        continue
                check(sid and sid.strip() == sid, f"invalid_security {loc}")
                if sid in market["market"]:
                    first = first_market_row.get(sid)
                    check(
                        bank_format and first is not None, f"duplicate_security {loc}"
                    )
                    if first not in signatures:
                        signatures[first] = market_values(
                            market_rows[first], shared, col["Security ID"]
                        )
                    check(
                        signatures[first]
                        == market_values(market_rows[n], shared, col["Security ID"]),
                        f"duplicate_security {loc} (first row {first})",
                    )
                    existing = market["market"][sid]
                    existing.setdefault("source_row", first)
                    existing.setdefault("duplicate_rows", []).append(
                        {
                            "row": n,
                            "raw_id": r[col["Security ID"]],
                            "source_tokens": entry.get("source_tokens", {}),
                        }
                    )
                    if trace is not None:
                        trace["identical_market_rows"] += 1
                    continue
                first_market_row[sid] = n
                entry.update(
                    {
                        label: value(k, label in TEXT)
                        for k, label in fields.items()
                        if label != "Security ID"
                    }
                )
                if not eq and entry["Government Spread"] is not None:
                    entry["Government Spread"] = str(
                        Decimal(entry["Government Spread"]) * 100
                    )
                entry.update(
                    source="Bonds" if kind in ("rated", "unrated") else kind,
                    classification=kind,
                )
                market["market"][sid] = entry
                if trace is not None:
                    trace["rows"]["market"][sid] = n
    check(
        (
            sheets.keys() - seen
            <= (set(source["optional_slots"]) if bank_format else set())
        )
        and "bank" in {sheets[k] for k in seen}
        and paths == files.keys() - BASE - {"xl/sharedStrings.xml"},
        "missing_sheet",
    )
    if bank_format:
        check(fund_dates and funds == fund_dates.keys(), "missing_date")
        bank["fund_dates"] = fund_dates
        # The archive needs a sort key. Each fund keeps its own valuation date.
        bank["day"] = max(fund_dates.values())
    else:
        check(len(dates) == 1 and min(dates) >= SCHEMA["effective"], "wrong_day")
        bank["day"] = dates.pop()
    if bank_format:
        check(funds, "missing_fund")
        for slot, names in present.items():
            for name in sorted(groups[slot] - names):
                market["issues"].append(
                    name
                    + (" missing_rating" if sheets[slot] == "rated" else " missing_tab")
                )
        for slot in sorted(sheets.keys() - seen):
            market["issues"].append(sheets[slot] + " missing_sheet")
        bank["issues"].append("bank missing_policy")
    for f in sorted(funds) if bank_format else source["funds"]:
        check(
            any(h["Fund ID"] == f for h in bank["holdings"].values())
            or any(row["Fund ID"] == f for row in bank.get("pending", {}).values()),
            "missing_fund",
        )
        for field in [
            "NAV",
            "FX Exposure",
            "Equity Exposure",
            "Positive Bond Exposure",
        ]:
            if dictionary and field != "NAV":
                code = {
                    "FX Exposure": "320",
                    "Equity Exposure": "319",
                    "Positive Bond Exposure": "326",
                }[field]
                if code in bank["reported"].get(f, {}):
                    continue
            if bank["bank"].get(f, {}).get(field) is None:
                bank["issues"].append(f"{f} {field} missing")
    if bank_format:
        check(
            len(records_bank)
            == sum(
                len(bank.get(g, {}))
                for g in (
                    "holdings",
                    "accounting",
                    "summaries",
                    "information",
                    "pending",
                )
            ),
            "incomplete_provenance",
        )
        bank["reconciliation"] = reconcile(bank, bank_columns, strict)
    return bank, market
