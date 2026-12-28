"""Read-only XLSX structural audit. Never render input strings or exception text."""

import os
import posixpath
import re
import sys
import warnings
import zlib
from collections import Counter
from getpass import getpass
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from imports import (
    approved_bank_profile,
    decode_profile,
    local_funds,
    profile_bytes,
    saved_types,
)
from ingestion import dictionary as dd
from ingestion import reader as r
from ingestion.workbook import (
    ACCOUNTING,
    BANK_CODES,
    COLS,
    SOURCE,
    UnitStyles,
    cell_column,
    dictionary_role,
    header_mismatches,
    index_id,
    label_key,
    parse,
    percentage_columns,
    physical_header,
    sheet_slot,
    type_map,
    validate_profile,
    verified_funds,
)

NS = r.NS
BLOCKED = {
    "f",
    "formula",
    "formula1",
    "formula2",
    "hyperlink",
    "externalReferences",
    "oleObjects",
    "dataValidations",
    "extLst",
}
BOOK = "xl/workbook.xml"
RELS = "xl/_rels/workbook.xml.rels"
SHARED = "xl/sharedStrings.xml"
STYLES = "xl/styles.xml"
SAFE_ATTRIBUTES = {
    "comment",
    "description",
    "function",
    "functionGroupId",
    "vbProcedure",
    "xlm",
    "publishToServer",
    "workbookParameter",
    "shortcutKey",
    "statusBar",
    "customMenu",
    "help",
}


def reference_problem(text, sheets, scope):
    if not text:
        return "empty_reference"
    if len(text) > 8192:
        return "reference_too_long"
    pos = 0
    while True:
        area = r._AREA.match(text, pos)
        if not area:
            tail = text[pos:]
            if "#ref!" in tail.casefold():
                return "broken_reference"
            if (
                ("[" in tail and "]" in tail and "!" in tail)
                or "://" in tail
                or "\\" in tail
            ):
                return "external_reference"
            if "(" in tail or ")" in tail:
                return "dynamic_expression"
            if not tail:
                return "empty_union_member"
            if tail.strip() != tail:
                return "unexpected_whitespace"
            if tail.startswith("="):
                return "leading_equals"
            if "!" not in tail:
                return "unqualified_reference_or_constant"
            qualifier, addr = tail.split("!", 1)
            if ":" in qualifier:
                return "multi_sheet_reference"
            if re.fullmatch(
                r"\$?[A-Za-z]{1,3}\$?\d+(?::\$?[A-Za-z]{1,3}\$?\d+)?", addr
            ):
                return (
                    "relative_reference"
                    if addr.count("$") < 2 * (1 + addr.count(":"))
                    else "invalid_absolute_coordinates"
                )
            if re.fullmatch(r"\$?[A-Za-z]+:\$?[A-Za-z]+|\$?\d+:\$?\d+", addr):
                return "whole_column_or_row"
            return "not_static_absolute_A1"
        title = area["sheet"]
        if title.startswith("'"):
            title = title[1:-1].replace("''", "'")
        if any(c in title for c in "[]/\\"):
            return "external_reference"
        if ":" in title:
            return "multi_sheet_reference"
        target = sheets.get(title.casefold())
        if target is None:
            return "unknown_sheet"
        if scope is not None and scope != target:
            return "scope_target_mismatch"
        left, top, right, bottom = r.range_boundaries(area["cells"])
        if left > right or top > bottom:
            return "reversed_range"
        if right > 16384 or bottom > 1048576:
            return "coordinates_out_of_bounds"
        pos = area.end()
        if pos == len(text):
            return None
        if text[pos] != ",":
            return "non_union_operator_or_trailing_content"
        pos += 1


def inspect_names(book, counts):
    groups = book.findall(NS + "definedNames")
    tabs = book.findall(NS + "sheets")
    children = {node for group in groups for node in group}
    if not children:
        return children
    if len(groups) != 1 or len(tabs) != 1 or book.tag != NS + "workbook":
        counts["definedNames", "invalid_container_or_sheet_list"] += 1
    sheets = {}
    if tabs:
        for i, tab in enumerate(tabs[0]):
            title = tab.get("name", "").casefold()
            if (
                not title
                or title in sheets
                or tab.tag != NS + "sheet"
                or re.search(r"[\[\]:*?/\\!]", title)
            ):
                counts["definedNames", "invalid_or_ambiguous_sheet_identity"] += 1
            sheets[title] = i
    seen = set()
    for group in groups:
        for node in group:
            if node.tag != NS + "definedName":
                counts["definedNames", "unexpected_child"] += 1
                continue
            hidden = node.get("hidden", "0")
            kind = "definedName." + {
                "0": "visible",
                "false": "visible",
                "1": "hidden",
                "true": "hidden",
            }.get(hidden, "invalid_visibility")
            reasons = set()
            if hidden not in ("0", "1", "true", "false"):
                reasons.add("invalid_hidden_flag")
            if len(node):
                reasons.add("unexpected_nested_xml")
            for attr in node.attrib.keys() - {"name", "localSheetId", "hidden"}:
                reasons.add(
                    "unsupported_attribute."
                    + (attr if attr in SAFE_ATTRIBUTES else "other")
                )
            label = node.get("name", "").casefold()
            if not re.fullmatch(r"[^\W\d][\w.]{0,254}", label):
                reasons.add("invalid_name_syntax_or_length")
            if label.removeprefix("_xlnm.") in {
                "auto_open",
                "auto_close",
                "auto_activate",
                "auto_deactivate",
            }:
                reasons.add("reserved_automatic_name")
            if re.fullmatch(r"[a-z]{1,3}[1-9][0-9]*|r[0-9]*c[0-9]*|[rc]", label):
                reasons.add("cell_like_name")
            scope = None
            if "localSheetId" in node.attrib:
                scope = index_id(node.get("localSheetId"))
                if scope < 0:
                    reasons.add("invalid_local_sheet_id")
                elif scope >= len(sheets):
                    reasons.add("local_sheet_id_out_of_range")
            if (label, scope) in seen:
                reasons.add("duplicate_in_scope")
            seen.add((label, scope))
            issue = reference_problem(node.text, sheets, scope)
            if issue == "broken_reference":
                text = node.text or ""
                if text.upper() == "#REF!":
                    detail = "literal_ref_error"
                elif any(c in text for c in ("[", "]", "\\", "://")):
                    detail = "broken_with_external_or_structured_syntax"
                elif any(c in text for c in ("(", ")", "+", "*", "=")):
                    detail = "broken_with_expression"
                elif (
                    text.endswith("!#REF!")
                    and text[:-6].strip("'").casefold() in sheets
                ):
                    detail = "local_sheet_ref_error"
                else:
                    if re.fullmatch(
                        r"#REF!\$[A-Z]{1,3}\$[1-9]\d{0,6}(?::\$[A-Z]{1,3}\$[1-9]\d{0,6})?",
                        text,
                    ):
                        detail = "broken_absolute_address"
                    elif re.fullmatch(r"(?:#REF!){2,}", text):
                        detail = "multiple_error_tokens"
                    elif "," in text:
                        detail = "broken_union"
                    elif "!" in text.replace("#REF!", ""):
                        detail = "broken_qualified_reference"
                    else:
                        detail = "other_broken_reference"
                counts["name_detail", detail] += 1
            if issue:
                reasons.add(issue)
            for reason in reasons:
                counts[kind, reason] += 1
    return children


def part_category(path):
    # Never copy input filenames, relation types, MIME strings or URIs to the report.
    for pattern, label in (
        (r"xl/worksheets/_rels/sheet\d+\.xml\.rels", "worksheet_relationships"),
        (r"xl/printerSettings/printerSettings\d+\.bin", "printer_settings"),
        (r"xl/calcChain\.xml", "calculation_chain"),
        (r"xl/metadata\.xml", "cell_metadata"),
        (r"xl/connections\.xml", "data_connections"),
        (r"xl/styles\.xml", "styles"),
        (r"xl/sharedStrings\.xml", "shared_strings"),
        (r"xl/queryTables/.*", "query_table"),
        (r"xl/.*(?:vbaProject|activeX|embeddings).*", "executable_or_embedded"),
        (r"xl/externalLinks/.*", "external_link"),
        (r"xl/tables/.*", "table"),
        (r"xl/(?:drawings|media)/.*", "drawing_or_media"),
        (r"xl/(?:comments|threadedComments|persons).*", "comments"),
        (r"xl/theme/.*", "theme"),
        (r"docProps/.*", "document_properties"),
        (r"customXml/.*", "custom_xml"),
        (r"xl/worksheets/sheet\d+\.xml", "worksheet"),
    ):
        if re.fullmatch(pattern, path, re.IGNORECASE):
            return label
    return "other"


def extension_details(node, owner, counts):
    known = {
        "themeFamily",
        "pivotCaches",
        "workbookView",
        "workbookProtection",
        "model",
        "revisionPtr",
        "workbookProperties",
        "pivotTableData",
        "customWorkbookViews",
        "externalLink",
        "slicerStyles",
        "timelineStyles",
        "workbookPr",
        "version",
        "calcFeatures",
        "conditionalFormattings",
        "dataValidations",
        "sparklineGroups",
        "compatExt",
        "dataModel",
        "externalReferences",
        "dynamicArrayProperties",
        "pivotTableDefinition",
        "absPath",
        "externalLinksPr",
    }
    payloads = [child.tag.split("}")[-1] for ext in node for child in ext]
    for ext in node:
        payload_shape = (
            "empty"
            if not len(ext)
            else "nested"
            if any(len(child) for child in ext)
            else "leaf"
        )
        counts["extension_shape", owner + "." + payload_shape] += 1
    for key in payloads or ["unknown"]:
        counts[
            "extension_detail",
            owner + "." + (key if key in known else "unknown"),
        ] += 1


def scan_xml(path, root, names, counts):
    checked = inspect_names(root, counts) if path == BOOK else set()
    checked.update(r.empty_extensions(root))
    passive = r.inert_extensions(root)
    if path == BOOK and counts["name_detail", "literal_ref_error"]:
        counts[
            "bank_profile",
            "names_inert"
            if r._static_names(root, bank_format=True)
            else "blocked_name_group",
        ] += 1
    predicates = {}
    if root.tag == NS + "worksheet":
        predicates = {
            child: rule
            for rule in root.findall(NS + "conditionalFormatting/" + NS + "cfRule")
            for child in rule.findall(NS + "formula")
        }
    for node in root.iter():
        if node in checked and node.tag == NS + "extLst":
            continue
        tag = node.tag.split("}")[-1]
        if tag == "extLst":
            owner = {BOOK: "workbook", STYLES: "styles"}.get(path, part_category(path))
            counts[
                "bank_profile",
                "inert_extension_group"
                if node in passive
                else "blocked_extension_group",
            ] += 1
            extension_details(node, owner, counts)
        if node in predicates:
            if len(node) or node.attrib:
                counts["formula", "invalid_conditional_predicate"] += 1
        elif tag == "definedName" and node not in checked:
            counts["definedName", "outside_workbook_name_container"] += 1
        elif tag in BLOCKED:
            counts[tag, "formula_or_link"] += 1
        elif tag == "Relationship":
            target = node.get("Target", "")
            # Resolve only as a package identifier in memory. Never open a target.
            base = posixpath.dirname(posixpath.dirname(path))
            resolved = posixpath.normpath(posixpath.join(base, target)).lstrip("/")
            if (
                path not in {RELS, "_rels/.rels"}
                or resolved not in names
                or resolved not in r.BASE | {SHARED}
                and part_category(resolved) != "worksheet"
            ):
                status = "present" if resolved in names else "missing"
                counts[
                    "relationship_detail", status + "." + part_category(resolved)
                ] += 1
                rel = node.get("Type", "")
                kind = next(
                    (
                        key
                        for key in (
                            "printerSettings",
                            "customXml",
                            "customXmlProps",
                            "comments",
                            "drawing",
                            "vmlDrawing",
                            "calcChain",
                            "sheetMetadata",
                            "custom-properties",
                            "table",
                            "externalLink",
                        )
                        if rel == r.REL + key
                    ),
                    "unknown",
                )
                counts["relationship_kind", kind] += 1
            if node.get("TargetMode", "Internal") != "Internal":
                counts["Relationship", "external_link"] += 1
            elif (
                target.lstrip("/") not in names | {"styles.xml", "theme/theme1.xml"}
                and "xl/" + target not in names
            ):
                counts["Relationship", "unresolved_internal_target"] += 1
    # UnitStyles expects predicates to have been discarded by static_parts.
    # This parsed tree exists only in memory. No input is serialized or written.
    for predicate, rule in predicates.items():
        if not len(predicate) and not predicate.attrib:
            rule.remove(predicate)


def read_parts(raw, counts, *, report=None, bank_format=False):
    files = {}
    with ZipFile(BytesIO(raw)) as archive:
        names = set(archive.namelist())
        items = archive.infolist()
        if len(names) != len(items):
            counts["archive", "duplicate_part"] += len(items) - len(names)
        if len(items) > 32:
            counts["archive", "part_limit_scan_incomplete"] += 1
        if sum(i.file_size for i in items) > 8388608:
            counts["archive", "expanded_limit_scan_incomplete"] += 1
        if len(items) > 32 or sum(i.file_size for i in items) > 8388608:
            return files
        required = r.BASE - r.OPTIONAL_PARTS if bank_format else r.BASE
        for path in required - names:
            counts["archive", "missing_required_part"] += 1
        for item in items:
            path = item.filename
            supported = path in r.BASE | {SHARED} or re.fullmatch(
                r"xl/worksheets/sheet[1-9][0-9]?\.xml", path
            )
            if bank_format and (r.auxiliary(path) or path in r.PANE_PARTS):
                supported = True
            if not supported:
                counts["archive", "unsupported_part"] += 1
                counts["part_detail", part_category(path)] += 1
                if not path.endswith((".xml", ".rels")):
                    continue
            if item.compress_type not in (0, 8) or item.flag_bits & 1:
                counts["archive", "unsupported_or_encrypted_part"] += 1
                continue
            try:
                xml = archive.read(item).decode("utf-8-sig")
                if "<!" in xml or "\x00" in xml:
                    counts["XML", "unsafe_xml_skipped"] += 1
                    continue
                for marker in ("macroenabled", "vbaproject", "externallink"):
                    if marker in xml.lower():
                        counts["active_content", marker] += 1
                root = r.package_xml(xml, path, bank_format)
            except (
                OSError,
                ValueError,
                UnicodeError,
                ET.ParseError,
                LookupError,
                BadZipFile,
                RuntimeError,
                EOFError,
                zlib.error,
            ):
                counts["XML", "unreadable_part_skipped"] += 1
                continue
            if report is not None:
                blocked_extensions = False
                for error in r.xml_blocks(root, path, names, True, bank_format, report):
                    if isinstance(error, r.BlockedXML):
                        if error.tag == "definedName":
                            report["defined_name_group_blocked"] = 1
                        else:
                            report[f"{error}.{error.tag}"] += 1
                            blocked_extensions |= error.tag == "extLst"
                    else:
                        report[
                            "unsupported_component"
                            if str(error) == "unsupported_component"
                            else "active_content"
                        ] += 1
                if blocked_extensions:
                    owner = {BOOK: "workbook", STYLES: "styles"}.get(
                        path, part_category(path)
                    )
                    for node in root.iter():
                        if node.tag.split("}")[-1] == "extLst":
                            extension_details(node, owner, counts)
                if supported:
                    files[path] = root
                continue
            scan_xml(path, root, names, counts)
            if path in {RELS, "_rels/.rels"}:
                for node in root:
                    node.set("Target", r.package_target(path, node.get("Target", "")))
            if supported:
                files[path] = root
    return files


def _bank_row_signals(values, col, source, counts):
    """Report independent structural conflicts, never infer a fund or classify a position."""
    fund = values.get(col["Fund ID"]) or ""
    security = values.get(col["Security ID"]) or ""
    if not fund.strip():
        counts["worksheet", "missing_fund_id"] += 1
    if security != security.strip():
        counts["worksheet", "padded_security_id"] += 1
    if label_key(values.get(col["Security Name"])) in source["summaries"] and any(
        values.get(col[field]) for field in ("Asset ID", "Security ID", "Quantity")
    ):
        counts["worksheet", "conflicting_summary_fields"] += 1


def inspect_sheet(
    root, kind, styles, strings, counts, source, *, structural=False, bank_format=False
):
    mapped = source["column_aliases"][kind] if bank_format else None
    width = len(source["headers"][kind])
    points = percentage_columns(source, kind)
    masks = styles.conditional(root, points) if styles else {}
    if root.tag != NS + "worksheet" or len(root.findall(NS + "sheetData")) != 1:
        counts["worksheet", "invalid_sheet_data"] += 1
        return
    defaults = {}
    for col in root.findall(NS + "cols/" + NS + "col"):
        lo, hi = index_id(col.get("min")), index_id(col.get("max"))
        if lo < 1 or hi < 1:
            counts["worksheet", "invalid_column"] += 1
        for i in range(max(1, lo), min(hi, width) + 1):
            defaults[COLS[i - 1]] = col.get("style", "0")
    seen = set()
    header = source["header"]
    inspect_funds = structural and bank_format and kind == "bank"
    fields = {v: k for k, v in source["fields"]["bank"].items()}
    first = None
    fund_rows = []
    for row in root.find(NS + "sheetData"):
        n = index_id(row.get("r"))
        if row.tag != NS + "row" or n in seen or not 1 <= n <= 5000:
            counts["worksheet", "row_limit_or_duplicate"] += 1
            continue
        seen.add(n)
        used = set()
        headers = {}
        for cell in row:
            col = cell_column(cell, n, used)
            if col is None:
                counts["cell", "invalid_address"] += 1
                continue
            if col not in COLS[:width] or (mapped is not None and col not in mapped):
                if structural:
                    if len(cell) and not bank_format:
                        counts["cell", "outside_mapping"] += 1
                    if len(cell) and cell.get("t", "n") not in {
                        "inlineStr",
                        "s",
                        "str",
                        "d",
                        "n",
                        "e",
                        "b",
                    }:
                        counts["cell", "unsupported_type"] += 1
                    continue
                counts[
                    "cell_detail",
                    "outside_mapping_populated"
                    if len(cell)
                    else "outside_mapping_empty",
                ] += 1
                continue
            if not len(cell):
                continue
            typ = cell.get("t", "n")
            if len(cell) != 1 or cell[0].tag != NS + (
                "is" if typ == "inlineStr" else "v"
            ):
                if cell.find(NS + "f") is None:
                    counts["cell", "invalid_value_structure"] += 1
                continue
            if n > header and col in masks and typ != "e":
                for reason, mask in masks[col].items():
                    if mask & (1 << n):
                        counts["conditional_format", reason] += 1
            if typ == "n" and cell[0].text is not None and styles:
                idx = index_id(cell.get("s", row.get("s", defaults.get(col, "0"))))
                if not 0 <= idx < len(styles.cells):
                    counts["cell", "unresolved_style"] += 1
                elif col in points and styles.cells[idx]:
                    counts["number_format", styles.cells[idx]] += 1
            if typ not in {"n", "s", "inlineStr", "e", "d", "str"}:
                counts["cell", "unsupported_type"] += 1
            if typ == "s" and not 0 <= index_id(cell[0].text) < len(strings):
                counts["cell", "invalid_shared_string_reference"] += 1
                continue
            if n == header or (inspect_funds and n > header):
                if typ == "s":
                    headers[col] = strings[index_id(cell[0].text)]
                elif typ == "inlineStr":
                    headers[col] = "".join(cell[0].itertext())
                else:
                    headers[col] = cell[0].text
        if inspect_funds and n > header and any(headers.values()) and headers != first:
            fund_rows.append((n, dict.fromkeys(COLS[:width]) | headers, {}))
        if n == header:
            first = headers
            layout = kind if kind in ("bank", "Equities") else "bonds"
            values = {k: headers.get(k) for k in COLS[:width]}
            if (
                not physical_header(values, source, layout)
                if bank_format
                else header_mismatches(values, source, layout)
            ):
                counts["worksheet", "bad_header"] += 1
    if fund_rows:
        mapped_types = type_map(
            source.get("_saved_types", []) + source.get("_review", {}).get("types", []),
            source,
        )
        dictionary = dd.uses_dictionary(fund_rows)
        for n, values, _ in fund_rows:
            if dictionary:
                code = dd.code_of(values["D"])
                role = dictionary_role(code, values["C"])
                if code not in dd.LABELS:
                    role = mapped_types.get((code, values["C"]), role)
                if role == dd.PENDING:
                    counts["worksheet", "unclassified_record"] += 1
                    if label_key(values["C"]) in source["summaries"] and any(
                        values[c] for c in "DEG"
                    ):
                        counts["worksheet", "conflicting_summary_fields"] += 1
                    sid = values["E"] or ""
                    if sid != sid.strip():
                        counts["worksheet", "padded_security_id"] += 1
                elif role == dd.SECURITY and not (values["E"] or "").strip():
                    counts["worksheet", "missing_security_id"] += 1
                if role in (ACCOUNTING, dd.SECURITY) and (
                    values["P"] or role == dd.SECURITY
                ):
                    token = values["P"]
                    if (
                        token not in BANK_CODES
                        and token not in BANK_CODES.values()
                        and not (code == "100" and token == "05")
                        and token not in source.get("_review", {}).get("currency", {})
                    ):
                        counts["worksheet", "invalid_currency_format"] += 1
                continue
            if label_key(values[fields["Security Name"]]) in source["summaries"]:
                continue
            if (values[fields["Security ID"]] or "").strip():
                if (
                    values[fields["Currency"]] not in BANK_CODES
                    and values[fields["Currency"]] not in BANK_CODES.values()
                ):
                    counts["worksheet", "invalid_currency_format"] += 1
            elif (
                values[fields["Asset ID"]],
                values[fields["Security Name"]],
            ) in mapped_types or str(n) in source.get("_review", {}).get("summary", {}):
                continue
            elif any(values[fields[k]] is not None for k in ("Asset ID", "Quantity")):
                counts["worksheet", "unrecognized_without_security"] += 1
        try:
            verified_funds(
                fund_rows, fields, source["fund_ids"], source.get("_verified")
            )
        except ValueError:
            for _, values, _ in fund_rows:
                if dictionary:
                    if not (values["A"] or "").strip():
                        counts["worksheet", "missing_fund_id"] += 1
                else:
                    _bank_row_signals(values, fields, source, counts)
        else:
            for _, values, _ in fund_rows:
                if (
                    not dictionary
                    and label_key(values[fields["Security Name"]])
                    in source["summaries"]
                    and (values[fields["Security ID"]] or "").strip()
                ):
                    counts["worksheet", "conflicting_summary_fields"] += 1
    if header not in seen:
        counts["worksheet", "missing_header"] += 1


def inspect_links(root, expected, counts):
    ns = "{" + r.PKG + "relationships}"
    if root.tag != ns + "Relationships":
        counts["package", "invalid_relationships_root"] += 1
    seen = set()
    for node in root:
        rid = node.get("Id")
        if node.tag != ns + "Relationship" or len(node):
            counts["package", "invalid_relationship_element"] += 1
        if not rid or rid in seen:
            counts["package", "missing_or_duplicate_relationship_id"] += 1
        seen.add(rid)
        target = node.get("Target", "")
        if target.startswith("worksheets/"):
            target = "/xl/" + target
        if target not in expected:
            counts["package", "unexpected_or_duplicate_relationship_target"] += 1
        elif expected.pop(target) != node.get("Type"):
            counts["package", "incorrect_relationship_type"] += 1
    if expected:
        counts["package", "missing_relationship"] += len(expected)


def layout_details(root, strings, slot, ordinal, counts, source):
    """Compare fixed field positions for diagnostics only. Never map by inference."""
    tab = f"tab{ordinal}"
    role = source["sheets"].get(slot)
    layout = role if role in ("bank", "Equities") else "bonds" if role else None
    candidates = []
    shape = []
    rows = root.findall(NS + "sheetData/" + NS + "row")
    for row in rows[:12]:
        n = index_id(row.get("r"))
        if not 1 <= n <= 5000:
            continue
        values = {}
        text_cells = 0
        for cell in row:
            col = cell.get("r", "").rstrip("0123456789")
            if col not in COLS or len(cell) != 1:
                continue
            v = cell[0].text
            if cell.get("t") == "s":
                idx = index_id(v)
                v = strings[idx] if 0 <= idx < len(strings) else None
            elif cell.get("t") == "inlineStr":
                v = "".join(cell[0].itertext())
            values[col] = v
            if v and cell.get("t") in {"inlineStr", "s", "str"}:
                text_cells += 1
        if values:
            width = max(
                (COLS.index(col) + 1 for col, value in values.items() if value),
                default=0,
            )
            shape.append((text_cells, n, width))
        for key in [layout] if layout else ["bank", "Equities", "bonds"]:
            cols = COLS[: len(source["headers"][key])]
            raw = {col: values.get(col) for col in cols}
            missing = header_mismatches(raw, source, key)
            score = len(source["column_aliases"][key]) - len(missing)
            if not missing:
                score = 100
            candidates.append((score, n, key, missing, raw))
    score, n, key, missing, raw = max(
        candidates, key=lambda x: x[0], default=(0, 0, layout, [], {})
    )
    if not layout and score < 2:
        counts[tab, "unrecognized_layout"] += 1
        if shape:
            _, candidate, width = max(shape, key=lambda item: item[0])
            counts[tab, "text_row_candidate." + str(candidate)] += 1
            counts[tab, "column_span_up_to_AB." + str(width)] += 1
            counts[
                tab,
                "configured_header_row_present"
                if any(item[1] == source["header"] for item in shape)
                else "configured_header_row_absent",
            ] += 1
        return None
    if not role or missing or n != source["header"]:
        counts[
            "bank_profile",
            "physical_header_accepted"
            if n == source["header"] and physical_header(raw, source, key)
            else "unverified_header",
        ] += 1
        counts[tab, "layout." + key] += 1
        counts[
            tab,
            "header_candidate_row." + str(n)
            if score >= 2
            else "no_verified_header_row",
        ] += 1
        for col in missing:
            reason = "header_mismatch." if raw.get(col) else "header_absent."
            counts[tab, reason + col] += 1
    if key == "bank":
        fund_col = next(
            k for k, v in source["fields"]["bank"].items() if v == "Fund ID"
        )
        funds = set()
        for row in rows:
            if index_id(row.get("r")) <= n:
                continue
            for cell in row:
                if cell.get("r", "").rstrip("0123456789") != fund_col or len(cell) != 1:
                    continue
                v = cell[0].text
                if cell.get("t") == "s":
                    idx = index_id(v)
                    v = strings[idx] if 0 <= idx < len(strings) else None
                elif cell.get("t") == "inlineStr":
                    v = "".join(cell[0].itertext())
                if v:
                    funds.add(v)
        if (
            not set(funds) <= set(source["fund_ids"])
            if source["fund_ids"] is not None
            else funds != set(source["funds"])
        ):
            counts[tab, "fund_config_mismatch"] += 1
    return key


def inspect_package(files, counts, source, *, bank_format=False, structural=False):
    if not files:
        return
    sheets = files.keys() - r.BASE - {SHARED}
    shared = SHARED in files
    theme = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    for key, tag in [
        (BOOK, NS + "workbook"),
        (STYLES, NS + "styleSheet"),
        ("xl/theme/theme1.xml", theme + "theme"),
        ("docProps/core.xml", "{" + r.PKG + "metadata/core-properties}coreProperties"),
        ("docProps/app.xml", "{" + r.DOC + "extended-properties}Properties"),
    ]:
        if key in files and (files[key].tag != tag or not len(files[key])):
            counts["package", "invalid_component"] += 1
    if (
        "xl/theme/theme1.xml" in files
        and files["xl/theme/theme1.xml"].find(theme + "themeElements") is None
    ):
        counts["package", "invalid_theme"] += 1
    if STYLES in files and files[STYLES].find(NS + "cellXfs/" + NS + "xf") is None:
        counts["package", "missing_cell_styles"] += 1
    if "[Content_Types].xml" in files:
        types = files["[Content_Types].xml"]
        ns = "{" + r.PKG + "content-types}"
        if types.tag != ns + "Types" or types.attrib:
            counts["package", "invalid_content_types_root"] += 1
        expected = {
            "rels": "application/vnd.openxmlformats-package.relationships+xml",
            "xml": "application/xml",
            "/" + BOOK: r.MIME + "spreadsheetml.sheet.main+xml",
            "/" + STYLES: r.MIME + "spreadsheetml.styles+xml",
            "/xl/theme/theme1.xml": r.MIME + "theme+xml",
            "/docProps/app.xml": r.MIME + "extended-properties+xml",
            "/docProps/core.xml": "application/vnd.openxmlformats-package.core-properties+xml",
            **{"/" + sheet: r.MIME + "spreadsheetml.worksheet+xml" for sheet in sheets},
        }
        if bank_format:
            for part in r.OPTIONAL_PARTS:
                del expected["/" + part]
        if shared:
            expected["/" + SHARED] = r.MIME + "spreadsheetml.sharedStrings+xml"
        for item in types:
            attr = "Extension" if item.tag == ns + "Default" else "PartName"
            key = item.get(attr, "")
            if (
                item.tag not in (ns + "Default", ns + "Override")
                or len(item)
                or set(item.attrib) != {attr, "ContentType"}
                or key.startswith("/") != (attr == "PartName")
            ):
                counts["package", "invalid_content_type_element"] += 1
            elif key not in expected:
                counts["package", "unexpected_or_duplicate_content_type"] += 1
                counts[
                    "content_type_detail",
                    part_category(key.lstrip("/"))
                    if attr == "PartName"
                    else "additional_default",
                ] += 1
            elif expected.pop(key) != item.get("ContentType"):
                counts["package", "incorrect_content_type"] += 1
        if expected:
            counts["package", "missing_content_type"] += len(expected)
    if "_rels/.rels" in files:
        inspect_links(
            files["_rels/.rels"],
            {BOOK: r.REL + "officeDocument"}
            if bank_format
            else {
                BOOK: r.REL + "officeDocument",
                "docProps/core.xml": r.PKG + "relationships/metadata/core-properties",
                "docProps/app.xml": r.REL + "extended-properties",
            },
            counts,
        )
    if RELS in files:
        expected = {
            "styles.xml": r.REL + "styles",
            "theme/theme1.xml": r.REL + "theme",
            **{"/" + sheet: r.REL + "worksheet" for sheet in sheets},
        }
        if shared:
            expected["sharedStrings.xml"] = r.REL + "sharedStrings"
        if bank_format:
            del expected["theme/theme1.xml"]
        inspect_links(files[RELS], expected, counts)
    if BOOK not in files or (not structural and RELS not in files):
        return
    paths = {}
    for item in files.get(RELS, []):
        dest = item.get("Target", "").lstrip("/")
        if dest.startswith("worksheets/"):
            dest = "xl/" + dest
        paths[item.get("Id")] = dest
    styles = None
    if STYLES in files:
        try:
            styles = UnitStyles(files[STYLES])
        except (ValueError, TypeError, KeyError, IndexError):
            counts["styles", "unresolved_styles"] += 1
    strings = ["".join(node.itertext()) for node in files.get(SHARED, [])]
    expected = source["sheets"]
    if structural:
        groups = files[BOOK].findall(NS + "sheets")
        if len(groups) != 1 or any(
            child.tag != NS + "sheet" for group in groups for child in group
        ):
            counts["worksheet", "invalid_sheet_container"] += 1
    seen = set()
    ids = set()
    targets = set()
    titles = set()
    rated_tabs = set()
    for ordinal, tab in enumerate(
        files[BOOK].findall(NS + "sheets/" + NS + "sheet"), 1
    ):
        title = tab.get("name")
        slot = sheet_slot(
            title or "", source, bank_format=bank_format or not structural
        )
        dest = paths.get(tab.get(r.RID))
        sid = tab.get("sheetId", "")
        if not re.fullmatch("[1-9][0-9]*", sid) or sid in ids:
            counts["worksheet", "invalid_sheet_id"] += 1
        ids.add(sid)
        grade = (bank_format or not structural) and source["bank_tabs"].get(
            title
        ) in source["multiple_slots"]
        if (
            slot is None
            or (title or "").casefold() in titles
            or (slot in seen and not (grade and slot in rated_tabs))
        ):
            counts["worksheet", "duplicate_or_unknown_sheet"] += 1
            counts[
                f"tab{ordinal}", "unknown_title" if slot is None else "duplicate_role"
            ] += 1
        titles.add((title or "").casefold())
        if grade:
            rated_tabs.add(slot)
        if slot not in (None, "auxiliary"):
            seen.add(slot)
        if (
            not dest
            or dest in targets
            or dest not in files
            or not dest.startswith("xl/worksheets/")
        ):
            counts["worksheet", "duplicate_or_unresolved_target"] += 1
            continue
        targets.add(dest)
        if slot == "auxiliary":
            if structural and files[dest].tag != NS + "worksheet":
                counts["worksheet", "invalid_component"] += 1
            continue
        try:
            if structural:
                if slot is not None:
                    kind = expected[slot]
                    layout = kind if kind in ("bank", "Equities") else "bonds"
                    inspect_sheet(
                        files[dest],
                        layout,
                        styles,
                        strings,
                        counts,
                        source,
                        structural=True,
                        bank_format=bank_format,
                    )
                continue
            layout = layout_details(files[dest], strings, slot, ordinal, counts, source)
            if layout:
                inspect_sheet(files[dest], layout, styles, strings, counts, source)
        except (ValueError, TypeError, KeyError, IndexError):
            counts["worksheet", "structure_scan_incomplete"] += 1
    if (
        (not structural or bank_format)
        and source["manual_unrated"]
        and len(ids) == len(source["manual_unrated"]) + 1
        and seen == set(source["manual_unrated"])
        and counts["worksheet", "duplicate_or_unknown_sheet"] == 1
        and any(counts[f"tab{i}", "unknown_title"] for i in range(1, len(ids) + 1))
    ):
        counts["bank_profile", "requires_unrated_confirmation"] += 1
        if structural:
            del counts["worksheet", "duplicate_or_unknown_sheet"]
    if structural:
        missing = expected.keys() - seen
        if bank_format:
            missing -= set(source["optional_slots"])
        if missing:
            counts["worksheet", "missing_configured_sheet"] += len(missing)
    elif expected.keys() - seen:
        counts["worksheet", "missing_configured_sheet"] += len(expected.keys() - seen)
        for slot in expected.keys() - seen:
            counts["worksheet", "missing_role." + expected[slot]] += 1
    orphans = files.keys() - r.BASE - {SHARED} - targets
    if orphans:
        counts["worksheet", "unmapped_sheet_part"] += len(orphans)


def accepted_report(counts, market):
    """Only the bank parser can authorize ignoring a structural difference."""
    result = Counter()
    for (category, reason), count in counts.items():
        if category in {"cell_detail", "name_detail"} or (
            category == "bank_profile"
            and reason
            in {"physical_header_accepted", "names_inert", "inert_extension_group"}
        ):
            result[category, reason] += count
        elif category == "part_detail":
            result["ignored_metadata", reason] += count
        elif (category, reason) == ("bank_profile", "blocked_extension_group"):
            result["ignored_metadata", "verified_extension_group"] += count
    for issue in market["issues"]:
        role, _, reason = issue.rpartition(" ")
        if reason == "missing_sheet" and role in {
            "rated",
            "unrated",
            "Government",
            "Equities",
        }:
            result["coverage", "optional_missing." + role] += 1
        elif reason in {"missing_rating", "missing_tab"}:
            result["coverage", "optional_missing." + reason] += 1
    return result


def business_audit(raw, source, *, unrated=False):
    """Local interactive display only. Never emit through CLI or telemetry."""
    from decimal import localcontext

    from ingestion.workbook import extract

    try:
        with localcontext() as ctx:
            ctx.prec = 512
            result = extract(raw, source, True, unrated, audit={})
            r.check(isinstance(result, dict) and "headers" in result, "missing_bank")
            return result
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("invalid_workbook") from exc


def structural_report(raw, bank_format, source=SOURCE):
    """Read-only failure details. No workbook strings or exception messages leave here."""
    report = Counter()
    if len(raw) > 2097152:
        return Counter(size_limit_scan_incomplete=1)
    counts = Counter()
    try:
        files = read_parts(raw, counts, report=report, bank_format=bank_format)
        if bank_format:
            try:
                r.discard_metadata(files)
            except (KeyError, ValueError) as exc:
                code = str(exc)
                report[
                    code
                    if code
                    in {
                        "invalid_relationship",
                        "invalid_content_types",
                        "unsupported_part",
                        "unsupported_metadata",
                        "unsupported_taskpane",
                        "missing_content_type",
                    }
                    else "metadata_scan_incomplete"
                ] += 1
            files = {
                k: v
                for k, v in files.items()
                if not r.auxiliary(k)
                and k not in r.OPTIONAL_PARTS
                and k not in r.PANE_PARTS
            }
        inspect_package(files, counts, source, bank_format=bank_format, structural=True)
    except Exception:  # noqa: BLE001
        report["structure_scan_incomplete"] += 1
    for (category, reason), count in counts.items():
        if category in {
            "part_detail",
            "content_type_detail",
            "extension_detail",
            "extension_shape",
        }:
            report[f"{category}.{reason}"] += count
        elif not category.startswith("tab"):
            report[reason] += count
    return report


def diagnose(path, *, include_status=False):
    counts = Counter()
    with path.open("rb") as stream:
        raw = stream.read(2097153)
    if len(raw) > 2097152:
        counts["archive", "size_limit_scan_incomplete"] += 1
        return counts
    home = Path(os.getenv("DESK_HOME", "data/dashboard-synthetic"))
    source = decode_profile(profile_bytes(home / "bank-imports.sqlite", True))
    source["_saved_types"] = (
        saved_types(home / "bank-imports.sqlite")
        if approved_bank_profile(source)
        else []
    )
    source["_verified"] = local_funds(home / "bank-imports.sqlite", True)
    validate_profile(source)
    # Use the same bounded bytes and local profile as Preview. The legacy
    # inventory explains differences but never authorizes an import.
    try:
        _, market = parse(raw, source, bank_format=True)
    except ValueError as exc:
        status = (
            "requires_role_confirmation"
            if str(exc) == "unknown_sheet_confirm_unrated"
            else "rejected"
        )
        if isinstance(exc, r.BlockedXML):
            status = "rejected." + exc.tag
        market = None
    else:
        status = "accepted_for_preview"
    files = read_parts(raw, counts)
    inspect_package(files, counts, source)
    if market is not None:
        counts = accepted_report(counts, market)
    elif include_status:
        counts = Counter(
            {
                ("inventory." + category, reason): count
                for (category, reason), count in counts.items()
            }
        )
    if include_status:
        counts["import_status", status] = 1
        if status.startswith("rejected"):
            for reason, count in structural_report(raw, True, source).items():
                counts["structural", reason] = count
    return counts


def main(args):
    # Never print exception details, paths, user-provided XML or log records.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            if not args:
                selected = (
                    getpass("Paste local XLSX path (hidden): ").strip().strip('"')
                )
                if not selected:
                    return
            elif len(args) == 1:
                selected = args[0]
            else:
                raise ValueError
            counts = diagnose(Path(selected), include_status=True)
        except BadZipFile:
            counts = {("archive", "invalid_zip"): 1}
        except OSError:
            counts = {("file", "unreadable"): 1}
        except Exception:  # noqa: BLE001
            counts = {("diagnostic", "scan_incomplete"): 1}
        print("category | count | reason")
        for (category, reason), count in sorted(
            counts.items(), key=lambda entry: (entry[0][0] != "import_status", entry[0])
        ):
            print(f"{category} | {count} | {reason}")
        if not counts:
            print("structure | 0 | no_structural_blocker_detected")


if __name__ == "__main__":
    main(sys.argv[1:])
