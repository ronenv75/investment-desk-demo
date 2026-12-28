"""Rights to buy shares (bank code 005): recognised without asking, kept out of findings.

The holding stays in the fund's value, so the fund still adds up to its official NAV.
It is handed to the import as an ordinary classification, so no pinned parser changes.
"""

CODE = "005"
LABEL = "נייר זכות"


def review(bank, existing=None):
    """`existing` review plus a Securities classification for each rights row found."""
    found = sorted(
        {
            (v["asset_code"], v["raw"]["C"])
            for v in bank.get("pending", {}).values()
            if v.get("asset_code") == CODE
            and (v["raw"].get("C") or "").strip()
            and (v["raw"].get("E") or "").strip()
            and "E" not in v.get("errors", {})
        }
    )
    base = existing or {"funds": {}, "summary": {}, "currency": {}}
    known = {(code, description) for code, description, _ in base.get("types", [])}
    added = [[c, d, "Securities"] for c, d in found if (c, d) not in known]
    if not added:
        return existing
    return {**base, "types": [*base.get("types", []), *added]}
