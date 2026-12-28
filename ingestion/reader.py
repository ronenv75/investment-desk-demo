"""Bounded, static subset of XLSX. Never evaluate cells or follow links."""

import io
import json
import re
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from openpyxl.utils.cell import range_boundaries

SCHEMA = json.loads(Path(__file__).with_name("schema.json").read_text(encoding="utf8"))
BASE = {
    "[Content_Types].xml",
    "docProps/app.xml",
    "docProps/core.xml",
    "xl/styles.xml",
    "xl/theme/theme1.xml",
    "_rels/.rels",
    "xl/workbook.xml",
    "xl/_rels/workbook.xml.rels",
}
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
RID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
INVALID = object()


class BlockedXML(ValueError):
    """Only allowlisted package paths and fixed structural tags reach the UI."""

    def __init__(self, code, part, tag):
        super().__init__(code)
        self.part = part
        self.tag = tag


def check(ok, code="invalid_workbook"):
    if not ok:
        raise ValueError(code)


def parts(path):
    check(path.suffix.lower() == ".xlsx", "xlsx_required")
    with path.open("rb") as f:
        raw = f.read(2097153)
    yield from static_parts(raw)


_CELL = r"\$[A-Za-z]{1,3}\$[1-9][0-9]{0,6}"
_SHEET = r"(?P<sheet>'(?:[^']|'')+'|[\w.]+)!"
_CELLS = rf"{_CELL}(?::{_CELL})?"
_AREA = re.compile(_SHEET + rf"(?P<cells>{_CELLS})")
_BROKEN_AREA = re.compile(rf"#REF!(?P<cells>{_CELLS})?")
_LOCAL_ERROR = re.compile(_SHEET + r"#REF!")
_TITLE = re.compile(
    _SHEET
    + r"(?P<cells>\$[A-Za-z]{1,3}:\$[A-Za-z]{1,3}|\$[1-9][0-9]{0,6}:\$[1-9][0-9]{0,6})"
)


def _reference_error(text, sheets, scope, bank_format, titles):
    """Consume the entire union. A comma inside a quoted title is not a separator."""
    if not text or len(text) > 8192:
        return "defined_name_length"
    if scope is not None and not 0 <= scope < len(sheets):
        return "defined_name_scope"
    if bank_format and titles and scope is None:
        return "defined_name_scope"
    patterns = [_AREA]
    if bank_format:
        patterns.extend((_BROKEN_AREA, _LOCAL_ERROR))
        if titles and scope is not None:
            patterns.append(_TITLE)
    pos = 0
    while True:
        if bank_format:
            while pos < len(text) and text[pos] in " \t":
                pos += 1
        for pattern in patterns:
            match = pattern.match(text, pos)
            if match:
                break
        else:
            tail = text[pos:]
            if any(c in tail for c in "[]:/\\"):
                return "defined_name_external_or_unsupported"
            if any(c in tail for c in "()+*="):
                return "defined_name_expression"
            return "defined_name_union_member" if pos else "defined_name_reference"
        sheet = match.groupdict().get("sheet")
        if sheet:
            if sheet.startswith("'"):
                sheet = sheet[1:-1].replace("''", "'")
            target = sheets.get(sheet.casefold())
            if target is None or (scope is not None and target != scope):
                return "defined_name_scope"
        cells = match.groupdict().get("cells")
        if cells:
            try:
                left, top, right, bottom = range_boundaries(cells)
            except ValueError:
                return "defined_name_bounds"
            if (left is not None and not 1 <= left <= right <= 16384) or (
                top is not None and not 1 <= top <= bottom <= 1048576
            ):
                return "defined_name_bounds"
        pos = match.end()
        if bank_format:
            while pos < len(text) and text[pos] in " \t":
                pos += 1
        if pos == len(text):
            return None
        if text[pos] != ",":
            return "defined_name_expression"
        pos += 1


def _static_names(book, *, bank_format=False, findings=None):
    """Fail closed as a group, optionally recording each rejected definition."""
    groups = book.findall(NS + "definedNames")
    tabs = book.findall(NS + "sheets")
    if book.tag != NS + "workbook" or len(groups) != 1 or len(tabs) != 1:
        if findings is not None and groups:
            findings["defined_name_container"] += 1
        return set()
    sheets = {}
    for index, tab in enumerate(tabs[0]):
        title = tab.get("name", "").casefold()
        if (
            tab.tag != NS + "sheet"
            or not title
            or title in sheets
            or re.search(r"[\[\]:*?/\\!]", title)
        ):
            if findings is not None and groups[0].find(NS + "definedName") is not None:
                findings["defined_name_sheet_identity"] += 1
            return set()
        sheets[title] = index
    seen = set()
    errors = []
    for node in groups[0]:
        name = node.get("name", "").casefold()
        if (
            node.tag != NS + "definedName"
            or len(node)
            or node.attrib.keys() - {"name", "localSheetId", "hidden"}
            or node.get("hidden", "0") not in {"0", "1", "false", "true"}
            or not re.fullmatch(r"[^\W\d][\w.]{0,254}", name)
            or name.removeprefix("_xlnm.")
            in {"auto_open", "auto_close", "auto_activate", "auto_deactivate"}
            or re.fullmatch(r"[a-z]{1,3}[1-9][0-9]*|r[0-9]*c[0-9]*|[rc]", name)
        ):
            errors.append("defined_name_metadata")
            continue
        scope = None
        if "localSheetId" in node.attrib:
            raw = node.get("localSheetId")
            if not re.fullmatch(r"[0-9]{1,10}", raw):
                errors.append("defined_name_scope")
                continue
            scope = int(raw)
        if (name, scope) in seen:
            errors.append("defined_name_duplicate")
        seen.add((name, scope))
        error = _reference_error(
            node.text, sheets, scope, bank_format, name == "_xlnm.print_titles"
        )
        if error:
            errors.append(error)
    if errors:
        if findings is not None:
            findings.update(errors)
        return set()
    return set(groups[0])


def empty_extensions(root):
    """Only empty top-level SpreadsheetML containers carry no payload."""
    if root.tag not in {NS + "worksheet", NS + "workbook", NS + "styleSheet"}:
        return set()
    return {
        node
        for node in root.findall(NS + "extLst")
        if not node.attrib and not len(node) and not (node.text or "").strip()
    }


_OFFICE = "http://schemas.microsoft.com/office/spreadsheetml/"
_MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
_ABS_PATH = "{" + _OFFICE + "2010/11/ac}absPath"
_REVISION = "{" + _OFFICE + "2014/revision}revisionPtr"
_VERSION = "{" + _OFFICE + "2024/workbookCompatibilityVersion}version"
_VERSION_URI = "{D14903EA-33C4-47F7-8F05-3474C54BE107}"
_GUID = r"\{[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\}"


def _plain(node):
    return not (node.text or "").strip() and not (node.tail or "").strip()


def _directory_syntax(value):
    # Path metadata only. Never call a resolver, open a file or retain this value.
    if not 1 <= len(value) <= 1024:
        return False
    if re.fullmatch(r'[A-Za-z]:\\(?:[^\\/:*?"<>|%\x00-\x1f]+\\)*', value):
        segments = value[3:-1].split("\\")
    elif re.fullmatch(
        r'https://[a-zA-Z0-9.-]+\.sharepoint\.com/(?:[^\\/:*?"<>|#\x00-\x1f]+/)*', value
    ):
        segments = value.split("/")[3:-1]
        if any(re.search(r"%(?!20)", x) for x in segments):
            return False
    else:
        return False
    return all(not part.endswith((".", " ")) for part in segments)


def _saved_directory(group):
    """Recognize a passive saved directory. Never resolve, log or persist it."""
    if group.attrib or len(group) != 1 or not _plain(group):
        return False
    choice = group[0]
    if (
        choice.tag != _MC + "Choice"
        or choice.attrib != {"Requires": "x15"}
        or len(choice) != 1
        or not _plain(choice)
    ):
        return False
    leaf = choice[0]
    value = leaf.get("url", "")
    return (
        leaf.tag == _ABS_PATH
        and set(leaf.attrib) == {"url"}
        and not len(leaf)
        and _plain(leaf)
        and _directory_syntax(value)
    )


def _revision(node):
    rev6 = "{" + _OFFICE + "2016/revision6}"
    uid = "{" + _OFFICE + "2016/revision10}uidLastSave"
    fields = {
        rev6 + "coauthVersionLast": "47",
        rev6 + "coauthVersionMax": "47",
    }
    return (
        not len(node)
        and _plain(node)
        and len(node.attrib) == 5
        and all(node.get(k) == v for k, v in fields.items())
        and re.fullmatch(r"[0-9]{1,10}", node.get("revIDLastSave", ""))
        and int(node.get("revIDLastSave")) <= 4294967295
        and re.fullmatch("8_" + _GUID, node.get("documentId", ""))
        and re.fullmatch(_GUID, node.get(uid, ""))
    )


def package_xml(content, part, bank_format):
    if not bank_format or part != "xl/workbook.xml":
        return ET.fromstring(content)
    # Requires is a prefix, not an expanded XML name. Check its root binding
    # and reject shadowing before recognizing this one exact Choice.
    it = ET.iterparse(io.StringIO(content), events=("start-ns", "start"))
    bound = False
    started = False
    shadow = False
    for event, value in it:
        if event == "start":
            started = True
        elif value[0] == "x15":
            if value[1] != _OFFICE + "2010/11/main":
                shadow = True
            elif not started:
                bound = True
    root = it.root
    if root.tag == NS + "workbook":
        groups = root.findall(_MC + "AlternateContent")
        if bound and not shadow and len(groups) == 1 and _saved_directory(groups[0]):
            root.remove(groups[0])
        revisions = root.findall(_REVISION)
        if len(revisions) == 1 and _revision(revisions[0]):
            root.remove(revisions[0])
    return root


def inert_extensions(root):
    """Only passive Office preferences in their expected container and namespace."""
    x14 = "{http://schemas.microsoft.com/office/spreadsheetml/2009/9/main}"
    x15 = "{http://schemas.microsoft.com/office/spreadsheetml/2010/11/main}"
    calc = "{http://schemas.microsoft.com/office/spreadsheetml/2018/calcfeatures}"
    drawing = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    theme = "{http://schemas.microsoft.com/office/thememl/2012/main}"

    def safe(ext, ns):
        if (
            ext.tag != ns + "ext"
            or len(ext) != 1
            or not _plain(ext)
            or set(ext.attrib) != {"uri"}
            or not re.fullmatch(_GUID, ext.get("uri", ""))
        ):
            return False
        item = ext[0]
        if not _plain(item):
            return False
        if ext.get("uri") == _VERSION_URI or item.tag == _VERSION:
            return (
                root.tag == NS + "workbook"
                and ext.get("uri") == _VERSION_URI
                and item.tag == _VERSION
                and not len(item)
                and item.attrib == {"setVersion": "2"}
            )
        if root.tag == NS + "workbook" and item.tag == calc + "calcFeatures":
            return not item.attrib and all(
                f.tag == calc + "feature"
                and not len(f)
                and _plain(f)
                and set(f.attrib) == {"name"}
                and re.fullmatch(r"microsoft\.com:[\w.]{1,80}", f.get("name", ""))
                for f in item
            )
        if len(item):
            return False
        if root.tag == NS + "workbook" and item.tag == x15 + "workbookPr":
            return set(item.attrib) == {"chartTrackingRefBase"} and item.get(
                "chartTrackingRefBase"
            ) in {"0", "1", "true", "false"}
        if root.tag == NS + "styleSheet":
            key = {
                x14 + "slicerStyles": "defaultSlicerStyle",
                x15 + "timelineStyles": "defaultTimelineStyle",
            }.get(item.tag)
            return (
                key
                and set(item.attrib) == {key}
                and re.fullmatch(r"[\w .-]{1,128}", item.get(key, ""))
            )
        if root.tag == drawing + "theme" and item.tag == theme + "themeFamily":
            return (
                set(item.attrib) == {"name", "id", "vid"}
                and all(re.fullmatch(_GUID, item.get(k, "")) for k in ("id", "vid"))
                and re.fullmatch(r"[\w .-]{1,128}", item.get("name", ""))
            )
        return False

    ns = drawing if root.tag == drawing + "theme" else NS
    return {
        group
        for group in root.findall(ns + "extLst")
        if not group.attrib and _plain(group) and all(safe(ext, ns) for ext in group)
    }


def package_target(part, target):
    # Only exact absolute spellings of already required internal destinations.
    if part == "xl/_rels/workbook.xml.rels" and target in {
        "/xl/styles.xml",
        "/xl/theme/theme1.xml",
        "/xl/sharedStrings.xml",
    }:
        return target.removeprefix("/xl/")
    if part == "_rels/.rels" and target in {
        "/xl/workbook.xml",
        "/docProps/core.xml",
        "/docProps/app.xml",
    }:
        return target[1:]
    return target


OPTIONAL_PARTS = {"docProps/app.xml", "docProps/core.xml", "xl/theme/theme1.xml"}


_PANE = "xl/webextensions/taskpanes.xml"
_PANE_RELS = "xl/webextensions/_rels/taskpanes.xml.rels"
_ADDIN = "xl/webextensions/webextension1.xml"
PANE_PARTS = frozenset({_PANE, _PANE_RELS, _ADDIN})
_OFFICE_REL = "http://schemas.microsoft.com/office/2011/relationships/"


def _isolate_taskpane(files):
    """Verify a closed, disconnected Office add-in subgraph. Never instantiate it."""
    if not PANE_PARTS.intersection(files):
        return

    def require(condition):
        check(condition, "unsupported_taskpane")

    require(PANE_PARTS <= files.keys())
    panes, links, addon = files[_PANE], files[_PANE_RELS], files[_ADDIN]
    tp = "{http://schemas.microsoft.com/office/webextensions/taskpanes/2010/11}"
    we = "{http://schemas.microsoft.com/office/webextensions/webextension/2010/11}"
    rel = "{" + PKG + "relationships}"
    for root in (panes, links, addon):
        require(all(_plain(n) for n in root.iter()))
    require(panes.tag == tp + "taskpanes" and not panes.attrib and len(panes) == 1)
    pane = panes[0]
    require(
        pane.tag == tp + "taskpane"
        and len(pane) == 1
        and set(pane.attrib) == {"dockstate", "visibility", "width", "row"}
        and pane.get("dockstate") in {"left", "right", "top", "bottom", "floating"}
        and pane.get("visibility") in {"0", "1", "false", "true"}
        and re.fullmatch(r"[0-9]{1,6}(?:[.][0-9]{1,16})?", pane.get("width"))
        and re.fullmatch(r"[0-9]{1,6}", pane.get("row"))
    )
    require(links.tag == rel + "Relationships" and not links.attrib and len(links) == 1)

    def edge(node, kind, target):
        require(
            node.tag == rel + "Relationship"
            and not len(node)
            and re.fullmatch(r"rId[1-9][0-9]{0,8}", node.get("Id", ""))
            and node.get("Type") == _OFFICE_REL + kind
            and node.get("Target") == target
            and node.get("TargetMode", "Internal") == "Internal"
        )

    edge(links[0], "webextension", "/" + _ADDIN)
    require(
        pane[0].tag == tp + "webextensionref"
        and not len(pane[0])
        and pane[0].attrib == {RID: links[0].get("Id")}
    )
    require(
        addon.tag == we + "webextension"
        and set(addon.attrib) == {"id"}
        and re.fullmatch(_GUID, addon.get("id"))
    )
    require(
        [n.tag for n in addon]
        == [
            we + x
            for x in (
                "reference",
                "alternateReferences",
                "properties",
                "bindings",
                "snapshot",
            )
        ]
    )
    ref, alts, props, bindings, snapshot = addon
    require(
        all(not n.attrib for n in (alts, props, bindings, snapshot))
        and not len(bindings)
        and not len(snapshot)
        and len(alts) <= 4
        and len(props) <= 32
    )
    for n in [ref, *alts]:
        require(
            n.tag == we + "reference"
            and not len(n)
            and set(n.attrib) == {"id", "version", "store", "storeType"}
        )
    for n in props:
        require(
            n.tag == we + "property"
            and not len(n)
            and set(n.attrib) == {"name", "value"}
        )
    for n in [ref, *alts, *props]:
        for key, value in n.attrib.items():
            if (
                n.tag == we + "property"
                and key == "value"
                and re.fullmatch(r'"[\w .{}@+-]{0,254}"', value)
            ):
                continue
            require(re.fullmatch(r"[\w .{}@+-]{0,256}", value))
    rels = files["_rels/.rels"]
    edges = [n for n in rels if n.get("Target") == _PANE]
    require(len(edges) == 1)
    edge(edges[0], "webextensiontaskpanes", _PANE)
    require(sum(n.get("Id") == edges[0].get("Id") for n in rels) == 1)
    types = files["[Content_Types].xml"]
    overrides = []
    for part, kind in ((_PANE, "webextensiontaskpanes"), (_ADDIN, "webextension")):
        nodes = [n for n in types if n.get("PartName") == "/" + part]
        require(
            len(nodes) == 1
            and nodes[0].tag == "{" + PKG + "content-types}Override"
            and not len(nodes[0])
            and nodes[0].attrib
            == {
                "PartName": "/" + part,
                "ContentType": "application/vnd.ms-office." + kind + "+xml",
            }
        )
        overrides.extend(nodes)
    rels.remove(edges[0])
    for node in overrides:
        types.remove(node)
    for part in PANE_PARTS:
        del files[part]


def auxiliary(path):
    return path == "docProps/custom.xml" or bool(
        re.fullmatch(
            r"customXml/(?:item(?:Props)?[1-9]\d?\.xml|_rels/item[1-9]\d?\.xml\.rels)",
            path,
        )
    )


def internal_part(owner, target):
    """Resolve a restricted OPC part reference lexically, never on disk or over a network."""
    if not re.fullmatch(r"/?[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*", target):
        return None
    if target.split("/")[-1] in {".", ".."}:
        return None
    base = [] if target.startswith("/") else owner.split("/")[:-2]
    for segment in target.lstrip("/").split("/"):
        if segment == "..":
            if not base:
                return None
            base.pop()
        elif segment != ".":
            if segment.endswith("."):
                return None
            base.append(segment)
    return "/".join(base)


def relationship_error(part, node, names):
    if node.get("TargetMode", "Internal") != "Internal":
        return "external_link"
    target = internal_part(part, node.get("Target", ""))
    if target is None:
        return "invalid_internal_target"
    if part not in {"_rels/.rels", "xl/_rels/workbook.xml.rels", _PANE_RELS} and not (
        auxiliary(part) and part.endswith(".rels")
    ):
        return "unsupported_relationship_owner"
    if target not in names and target not in OPTIONAL_PARTS:
        return "missing_internal_target"
    if (
        target not in BASE
        and target not in PANE_PARTS
        and not auxiliary(target)
        and target != "xl/sharedStrings.xml"
        and not re.fullmatch(r"xl/worksheets/sheet[1-9][0-9]?\.xml", target)
    ):
        return "unsupported_internal_target"
    if (
        set(node.attrib) - {"Target", "Type", "Id", "TargetMode"}
        or len(node)
        or (node.text or "").strip()
    ):
        return "invalid_relationship"
    if part == "xl/_rels/workbook.xml.rels":
        if not target.startswith(("xl/", "customXml/")):
            return "unsupported_internal_target"
        node.set(
            "Target",
            target.removeprefix("xl/") if target.startswith("xl/") else "/" + target,
        )
    elif part == "_rels/.rels":
        node.set("Target", target)
    else:
        node.set("Target", "/" + target)
    return None


def metadata_target(part, node):
    """Match fixed internal destinations only. Never open a relationship."""
    if node.get("TargetMode", "Internal") != "Internal":
        return None
    target = node.get("Target", "")
    kind = node.get("Type", "")
    for owner, destination, rel in (
        (
            "_rels/.rels",
            "docProps/core.xml",
            PKG + "relationships/metadata/core-properties",
        ),
        ("_rels/.rels", "docProps/app.xml", REL + "extended-properties"),
        ("xl/_rels/workbook.xml.rels", "xl/theme/theme1.xml", REL + "theme"),
    ):
        if (
            part == owner
            and kind == rel
            and target in ("/" + destination, destination.removeprefix("xl/"))
        ):
            return destination
    if (
        part == "_rels/.rels"
        and kind == REL + "custom-properties"
        and target in ("docProps/custom.xml", "/docProps/custom.xml")
    ):
        return "docProps/custom.xml"
    if (
        part == "xl/_rels/workbook.xml.rels"
        and kind == REL + "customXml"
        and re.fullmatch(r"(?:\.\./|/)customXml/item[1-9]\d?\.xml", target)
    ):
        return target.split("/", 1)[1]
    match = re.fullmatch(r"customXml/_rels/item([1-9]\d?)\.xml\.rels", part)
    if (
        match
        and kind == REL + "customXmlProps"
        and target
        in (f"itemProps{match[1]}.xml", f"/customXml/itemProps{match[1]}.xml")
    ):
        return "customXml/itemProps" + match[1] + ".xml"
    return None


def discard_metadata(files):
    """Project out passive metadata only after scanning all XML, including ignored parts."""
    _isolate_taskpane(files)
    extras = {path for path in files if auxiliary(path)}
    for path in extras:
        if path.endswith(".rels"):
            continue
        node = files[path]
        allowed_root = (
            "{http://schemas.openxmlformats.org/officeDocument/2006/custom-properties}Properties"
            if path == "docProps/custom.xml"
            else "{http://schemas.openxmlformats.org/officeDocument/2006/customXml}datastoreItem"
            if path.startswith("customXml/itemProps")
            else "note"
        )
        check(
            node.tag == allowed_root
            and not node.attrib
            and not len(node)
            and not (node.text or "").strip(),
            "unsupported_metadata",
        )
    linked = set()
    optional_links = set()
    reltag = "{" + PKG + "relationships}"
    for path in (
        "_rels/.rels",
        "xl/_rels/workbook.xml.rels",
        *sorted(p for p in extras if p.endswith(".rels")),
    ):
        root = files[path]
        ids = set()
        for item in list(root):
            rid = item.get("Id")
            check(rid and rid not in ids, "invalid_relationship")
            ids.add(rid)
            target = metadata_target(path, item)
            if target in OPTIONAL_PARTS:
                check(target not in optional_links, "invalid_relationship")
                optional_links.add(target)
                check(
                    item.tag == reltag + "Relationship" and not len(item),
                    "invalid_relationship",
                )
                root.remove(item)
                continue
            if target:
                check(
                    item.tag == reltag + "Relationship"
                    and not len(item)
                    and target in extras - linked,
                    "invalid_relationship",
                )
                linked.add(target)
                root.remove(item)
        if path in extras:
            check(
                root.tag == reltag + "Relationships"
                and not len(root)
                and path.replace("_rels/", "").removesuffix(".rels") in linked
                and path.replace("_rels/item", "itemProps").removesuffix(".rels")
                in linked,
                "invalid_relationship",
            )
            linked.add(path)
    check(extras == linked, "unsupported_part")
    types = files["[Content_Types].xml"]
    seen = set()
    for item in list(types):
        path = item.get("PartName", "").removeprefix("/")
        if path in OPTIONAL_PARTS and item.get("PartName") == "/" + path:
            check(
                item.tag == "{" + PKG + "content-types}Override"
                and not len(item)
                and path not in seen
                and set(item.attrib) == {"ContentType", "PartName"}
                and item.get("ContentType")
                == {
                    "xl/theme/theme1.xml": MIME + "theme+xml",
                    "docProps/app.xml": MIME + "extended-properties+xml",
                    "docProps/core.xml": "application/vnd.openxmlformats-package.core-properties+xml",
                }[path],
                "invalid_content_types",
            )
            seen.add(path)
            types.remove(item)
            continue
        if path not in extras:
            continue
        expected = (
            MIME + "custom-properties+xml"
            if path == "docProps/custom.xml"
            else MIME + "customXmlProperties+xml"
            if path.startswith("customXml/itemProps")
            else "application/xml"
        )
        check(
            item.tag == "{" + PKG + "content-types}Override"
            and not len(item)
            and path not in seen
            and not path.endswith(".rels")
            and item.attrib == {"PartName": "/" + path, "ContentType": expected},
            "invalid_content_types",
        )
        seen.add(path)
        types.remove(item)
    check(
        {
            p
            for p in extras
            if p.startswith("customXml/itemProps") or p == "docProps/custom.xml"
        }
        <= seen,
        "missing_content_type",
    )
    check((files.keys() & OPTIONAL_PARTS) <= optional_links, "invalid_relationship")
    check((files.keys() & OPTIONAL_PARTS) <= seen, "missing_content_type")
    for path in extras:
        del files[path]


_DRAWING = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_APP = "{http://schemas.openxmlformats.org/officeDocument/2006/extended-properties}"
_CORE = "{http://schemas.openxmlformats.org/package/2006/metadata/core-properties}"
OFFICE_ROOTS = {
    "docProps/app.xml": _APP + "Properties",
    "docProps/core.xml": _CORE + "coreProperties",
    "xl/theme/theme1.xml": _DRAWING + "theme",
}
_COMPONENTS = {
    NS
    + "workbook": "fileVersion fileSharing workbookPr workbookProtection bookViews sheets definedNames calcPr extLst",
    NS
    + "worksheet": "sheetPr dimension sheetViews sheetFormatPr cols sheetData sheetCalcPr sheetProtection protectedRanges autoFilter sortState mergeCells phoneticPr conditionalFormatting printOptions pageMargins pageSetup headerFooter rowBreaks colBreaks ignoredErrors extLst",
    NS
    + "styleSheet": "numFmts fonts fills borders cellStyleXfs cellXfs cellStyles dxfs tableStyles colors extLst",
    NS + "sst": "si",
    _DRAWING
    + "theme": "themeElements objectDefaults extraClrSchemeLst custClrLst extLst",
    _APP
    + "Properties": "Template Manager Company Pages Words Characters PresentationFormat Lines Paragraphs Slides Notes TotalTime HiddenSlides MMClips ScaleCrop HeadingPairs TitlesOfParts LinksUpToDate CharactersWithSpaces SharedDoc HyperlinkBase HyperlinksChanged Application AppVersion DocSecurity",
    _CORE
    + "coreProperties": "category contentStatus contentType keywords lastModifiedBy lastPrinted revision version",
}


def known_components(part, root):
    """Keep the accepted top-level vocabulary narrow, including non-financial parts."""
    if part in OPTIONAL_PARTS and root.tag != OFFICE_ROOTS[part]:
        return False
    if part == "xl/sharedStrings.xml" and root.tag != NS + "sst":
        return False
    if root.tag not in _COMPONENTS:
        return True  # OPC roots and auxiliary payloads have separate validators.
    ns = root.tag.split("}")[0] + "}"
    allowed = {ns + key for key in _COMPONENTS[root.tag].split()}
    if root.tag == _CORE + "coreProperties":
        allowed.update(
            "{http://purl.org/dc/elements/1.1/}" + key
            for key in (
                "creator",
                "description",
                "identifier",
                "language",
                "subject",
                "title",
            )
        )
        allowed.update(
            "{http://purl.org/dc/terms/}" + key for key in ("created", "modified")
        )
    for child in root:
        if child.tag not in allowed:
            return False
        if child.tag == ns + "extLst":
            continue  # validated by inert_extensions and the full node scan
        if any(
            not node.tag.startswith(ns)
            and not (
                ns == _APP
                and node.tag.startswith(
                    "{http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes}"
                )
            )
            for node in child.iter()
            if node is not child
        ):
            return False
    return True


def xml_blocks(root, part, names, consolidated, bank_format, findings=None):
    """Import stops at the first yield. Diagnostics exhaust this on detached XML."""
    if (
        bank_format
        and (auxiliary(part) or part in OPTIONAL_PARTS)
        and any(
            x.tag.split("}")[-1].lower()
            in {
                "datamashup",
                "connection",
                "querytable",
                "script",
                "activex",
                "oleobject",
                "ddelink",
                "webextension",
            }
            or any(
                k.split("}")[-1].lower() in {"href", "src", "codebase", "action"}
                for k in x.attrib
            )
            for x in root.iter()
        )
    ):
        yield ValueError("active_content")
    if bank_format:
        # Approved path and revision nodes were consumed only at workbook level.
        if any(node.tag in {_REVISION, _ABS_PATH} for node in root.iter()):
            yield ValueError("unsupported_component")
        versions = list(root.iter(_VERSION))
        if versions and not (
            part == "xl/workbook.xml"
            and root.tag == NS + "workbook"
            and len(versions) == 1
            and len(root.findall(NS + "extLst")) == 1
            and versions == root.findall(NS + "extLst/" + NS + "ext/" + _VERSION)
        ):
            yield ValueError("unsupported_component")
    allowed_names = (
        _static_names(root, bank_format=bank_format, findings=findings)
        if consolidated and part == "xl/workbook.xml"
        else set()
    )
    if consolidated:
        allowed_names.update(empty_extensions(root))
        if bank_format:
            allowed_names.update(inert_extensions(root))
            if part == "xl/theme/theme1.xml":
                drawing = _DRAWING
                for group in root.findall(drawing + "extLst"):
                    if (
                        not group.attrib
                        and not (group.text or "").strip()
                        and all(
                            ext.tag == drawing + "ext"
                            and ext.attrib == {"uri": "unused"}
                            and not (ext.tail or "").strip()
                            and not (ext.text or "").strip()
                            and len(ext) == 1
                            and ext[0].tag == drawing + "palette"
                            and not ext[0].attrib
                            and not len(ext[0])
                            and not (ext[0].text or "").strip()
                            and not (ext[0].tail or "").strip()
                            for ext in group
                        )
                    ):
                        allowed_names.add(group)
    if (
        consolidated
        and part.startswith("xl/worksheets/")
        and root.tag == NS + "worksheet"
    ):
        # Discard only inert predicates directly under worksheet rules.
        # All rules are checked unconditionally. Cell formulas remain forbidden.
        for rule in root.findall(NS + "conditionalFormatting/" + NS + "cfRule"):
            for predicate in rule.findall(NS + "formula"):
                if len(predicate) or predicate.attrib:
                    yield BlockedXML("formula_or_link", part, "formula")
                rule.remove(predicate)
    for node in root.iter():
        if node in allowed_names:
            continue
        tag = node.tag.split("}")[-1]
        if bank_format and tag in {
            "oleObject",
            "ddeLink",
            "externalLink",
            "control",
            "controls",
            "webExtension",
            "connections",
            "queryTable",
            "activeX",
            "script",
            "legacyDrawing",
            "drawing",
            "AlternateContent",
        }:
            yield ValueError("active_content")
        if tag in {
            "f",
            "formula",
            "formula1",
            "formula2",
            "hyperlink",
            "externalReferences",
            "definedName",
            "oleObjects",
            "dataValidations",
            "extLst",
        }:
            if consolidated:
                yield BlockedXML("formula_or_link", part, tag)
            else:
                yield ValueError("formula_or_link")
        if tag == "Relationship":
            if bank_format:
                code = relationship_error(part, node, names)
                if code:
                    yield BlockedXML(code, part, tag)
                continue
            target = node.get("Target", "")
            if not (
                node.get("TargetMode", "Internal") == "Internal"
                and target.lstrip("/") in names | {"styles.xml", "theme/theme1.xml"}
                or (
                    consolidated
                    and node.get("TargetMode", "Internal") == "Internal"
                    and "xl/" + target in names
                )
            ):
                if consolidated:
                    yield BlockedXML("external_link", part, tag)
                else:
                    yield ValueError("external_link")
            if consolidated:
                node.set("Target", package_target(part, target))

    if bank_format and not known_components(part, root):
        yield ValueError("unsupported_component")


def static_parts(raw, *, consolidated=False, bank_format=False):
    check(len(raw) <= 2097152, "size_limit")
    with ZipFile(io.BytesIO(raw)) as z:
        names = set(z.namelist())
        check(len(names) == len(z.infolist()) <= 32, "part_limit")
        check(sum(i.file_size for i in z.infolist()) <= 8388608, "expanded_limit")
        bank_format = bank_format and consolidated
        check((BASE - OPTIONAL_PARTS if bank_format else BASE) <= names)
        for i in z.infolist():
            check(
                i.compress_type in (0, 8) and not i.flag_bits & 1, "unsupported_archive"
            )
            check(
                i.filename in BASE
                or (bank_format and (auxiliary(i.filename) or i.filename in PANE_PARTS))
                or (consolidated and i.filename == "xl/sharedStrings.xml")
                or re.fullmatch(
                    r"xl/worksheets/sheet[1-9][0-9]?\.xml"
                    if consolidated
                    else r"xl/worksheets/sheet[1-5]\.xml",
                    i.filename,
                ),
                "unsupported_part",
            )
            content = z.read(i).decode("utf-8-sig")
            check("<!" not in content and "\x00" not in content, "unsafe_xml")
            check(
                not re.search(
                    r"macroenabled|vbaproject|externallink", content, re.IGNORECASE
                ),
                "active_content",
            )
            root = package_xml(content, i.filename, bank_format)
            for error in xml_blocks(root, i.filename, names, consolidated, bank_format):
                raise error
            yield i.filename, root


def rows(root):
    check(root.tag == NS + "worksheet")
    data = root.findall(NS + "sheetData")
    check(len(data) == 1)
    result = {}
    for row in data[0]:
        n = int(row.attrib["r"])
        check(
            row.tag == NS + "row" and 1 <= n <= 5000 and n not in result,
            "row_limit_or_duplicate",
        )
        values = [None] * 11
        seen = set()
        for cell in row:
            ref = cell.attrib["r"]
            check(
                cell.tag == NS + "c"
                and re.fullmatch("[A-K]" + str(n), ref)
                and ref not in seen,
                "invalid_address",
            )
            seen.add(ref)
            index = ord(ref[0]) - 65
            if cell.get("t") != "inlineStr":
                if len(cell):
                    values[index] = INVALID
                continue
            if not len(cell):
                continue
            check(
                len(cell) == 1
                and cell[0].tag == NS + "is"
                and len(cell[0]) == 1
                and cell[0][0].tag == NS + "t"
                and not len(cell[0][0]),
                "unsupported_text",
            )
            text = cell[0][0].text
            check(len(text or "") <= 256, "text_limit")
            values[index] = text
        result[n] = values
    return result


PKG = "http://schemas.openxmlformats.org/package/2006/"
DOC = "http://schemas.openxmlformats.org/officeDocument/2006/"
REL = DOC + "relationships/"
MIME = "application/vnd.openxmlformats-officedocument."


def validate_types(root, worksheets, shared=False, *, bank_format=False):
    ns = "{" + PKG + "content-types}"
    check(root.tag == ns + "Types" and not root.attrib, "invalid_content_types")
    defaults = {
        "rels": "application/vnd.openxmlformats-package.relationships+xml",
        "xml": "application/xml",
    }
    overrides = {
        "/xl/workbook.xml": MIME + "spreadsheetml.sheet.main+xml",
        "/xl/styles.xml": MIME + "spreadsheetml.styles+xml",
        "/xl/theme/theme1.xml": MIME + "theme+xml",
        "/docProps/app.xml": MIME + "extended-properties+xml",
        "/docProps/core.xml": "application/vnd.openxmlformats-package.core-properties+xml",
        **{"/" + name: MIME + "spreadsheetml.worksheet+xml" for name in worksheets},
    }
    if bank_format:
        for name in OPTIONAL_PARTS:
            del overrides["/" + name]
    if shared:
        overrides["/xl/sharedStrings.xml"] = MIME + "spreadsheetml.sharedStrings+xml"
    for item in root:
        if item.tag == ns + "Default":
            expected, key = defaults, "Extension"
        else:
            check(item.tag == ns + "Override", "invalid_content_types")
            expected, key = overrides, "PartName"
        check(
            not len(item)
            and set(item.attrib) == {key, "ContentType"}
            and expected.pop(item.get(key), None) == item.get("ContentType"),
            "invalid_content_types",
        )
    check(not defaults and not overrides, "missing_content_type")


def relationships(root, expected):
    ns = "{" + PKG + "relationships}"
    check(root.tag == ns + "Relationships", "invalid_relationships")
    lookup = {}
    for item in root:
        rid = item.get("Id", "")
        check(
            item.tag == ns + "Relationship"
            and not len(item)
            and rid
            and rid not in lookup,
            "invalid_relationship",
        )
        target = item.get("Target", "")
        check(
            target in expected and item.get("Type") == expected.pop(target),
            "invalid_relationship",
        )
        lookup[rid] = target.removeprefix("/")
    check(not expected, "missing_relationship")
    return lookup


def validate_package(files, *, bank_format=False):
    shared = "xl/sharedStrings.xml" in files
    worksheets = files.keys() - BASE - {"xl/sharedStrings.xml"}
    validate_types(
        files["[Content_Types].xml"], worksheets, shared, bank_format=bank_format
    )
    roots = {
        "xl/workbook.xml": NS + "workbook",
        "xl/styles.xml": NS + "styleSheet",
        **OFFICE_ROOTS,
    }
    for name, tag in roots.items():
        if bank_format and name in OPTIONAL_PARTS:
            continue
        check(files[name].tag == tag and len(files[name]) > 0, "invalid_component")
    check(
        files["xl/styles.xml"].find(NS + "cellXfs/" + NS + "xf") is not None,
        "invalid_styles",
    )
    check(
        bank_format
        or files["xl/theme/theme1.xml"].find(
            "{http://schemas.openxmlformats.org/drawingml/2006/main}themeElements"
        )
        is not None,
        "invalid_theme",
    )
    relationships(
        files["_rels/.rels"],
        {
            "xl/workbook.xml": REL + "officeDocument",
            **(
                {}
                if bank_format
                else {
                    "docProps/core.xml": PKG + "relationships/metadata/core-properties",
                    "docProps/app.xml": REL + "extended-properties",
                }
            ),
        },
    )
    rels = files["xl/_rels/workbook.xml.rels"]
    for item in rels:
        target = item.get("Target", "")
        if target.startswith("worksheets/"):
            item.set("Target", "/xl/" + target)
    return relationships(
        rels,
        {
            **({"sharedStrings.xml": REL + "sharedStrings"} if shared else {}),
            "styles.xml": REL + "styles",
            **({} if bank_format else {"theme/theme1.xml": REL + "theme"}),
            **{"/" + name: REL + "worksheet" for name in worksheets},
        },
    )


def read(path):
    files = dict(parts(path))
    lookup = validate_package(files)
    groups = files["xl/workbook.xml"].findall(NS + "sheets")
    check(len(groups) == 1 and len(groups[0]) > 0, "invalid_sheets")
    result = {}
    used = set()
    ids = set()
    for sheet in groups[0]:
        sid = sheet.get("sheetId", "")
        check(
            sheet.tag == NS + "sheet"
            and re.fullmatch("[1-9][0-9]*", sid)
            and sid not in ids,
            "invalid_sheet_id",
        )
        ids.add(sid)
        name = sheet.attrib["name"]
        target = lookup[sheet.attrib[RID]]
        check(
            name in SCHEMA["columns"] and name not in result and target not in used,
            "unknown_sheet",
        )
        result[name] = rows(files[target])
        used.add(target)
    check(used == files.keys() - BASE)
    return result
