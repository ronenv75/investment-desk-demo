"""The manager's min and max per fund against the bank's exposure."""

from decimal import Decimal as D

import pytest

import folder_import
import fund_limits
from tools.fruit_demo import start


def test_breach_only_outside_and_missing_is_never_ok():
    limit = (D(-13), D(47))
    assert fund_limits.check(D(47), limit) == ("ok", None)
    assert fund_limits.check(D("47.01"), limit) == ("breach", D("0.01"))
    assert fund_limits.check(D(-14), limit) == ("breach", D(-1))
    assert fund_limits.check(None, limit) == ("unknown", None)
    assert fund_limits.check(D(5), None) == ("none", None)
    assert fund_limits.check(D(500), (D(0), None)) == ("ok", None)


def test_typed_limits_are_validated_and_saved(tmp_path):
    path = tmp_path / "morning.sqlite"
    fund_limits.save(path, "1", {"319": ("-13", "47%"), "326": ("", "113")})
    assert fund_limits.load(path) == {
        ("1", "319"): (D(-13), D(47)),
        ("1", "326"): (None, D(113)),
    }
    for bad in (("50", "10"), ("abc", ""), ("NaN", "")):
        with pytest.raises(ValueError):
            fund_limits.save(path, "1", {"319": ("0", "1"), "320": bad})
    assert fund_limits.load(path)["1", "319"] == (D(-13), D(47))  # nothing changed
    fund_limits.save(path, "1", {"319": ("", "")})
    assert ("1", "319") not in fund_limits.load(path)


def test_the_morning_screen_marks_a_breach(tmp_path, monkeypatch):
    import findings_ui as fu

    monkeypatch.setenv("DESK_ENV", "UAT")
    path = start.empty(tmp_path / "Home", demo=False)
    files = sorted(folder_import.DEMO_FOLDER.glob("*.xlsx"))
    for file in files[-2:]:
        folder_import.load(path, [file])
    newest = fu.screens.default_report(fu.imports.catalog(path))
    ctx = fu.load(path, newest, "all", None)
    fund = ctx["funds"][0]
    actual = fu.exposure(ctx, [fund])["319"]
    assert actual is not None
    fund_limits.save(path, fund, {"319": ("", str(actual - 1))})
    limits = fund_limits.load(path)
    [row] = fu.breaches(ctx, limits)
    assert row[0] == fund and row[4] == 1
    assert "חריגה" in fu.breach_line(ctx, row) and "מעל המקסימום" in fu.breach_line(
        ctx, row
    )
    assert "חריגה ב־1 קרנות" in fu.exposure_block(ctx, limits)
    assert "חריגה" in fu.funds_table(ctx, limits)
    one = fu.load(path, newest, "one", fund)
    assert "מקסימום" in fu.exposure_block(one, limits)
    assert "לא הוזנה מגבלה" in fu.exposure_block(one, limits)
