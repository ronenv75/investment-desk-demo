"""One company's debt is one line, however the bank writes its series."""

import pytest

import findings as fx
import findings_ui as fu
import folder_import
import fund_view
import imports
from tools.fruit_demo import start


@pytest.mark.parametrize(
    "name, expected",
    [
        ("אפי נכסים אגח יד", ("אפי נכסים", "יד")),
        ("100פועלים אגח", ("פועלים", "100")),
        ("2בית זיקוק אשדוד אגח", ("בית זיקוק אשדוד", "2")),
        ("חג'ג 'אגח טו", ("חג'ג", "טו")),
        ("יסודות איתנים אג ב", ("יסודות איתנים", "ב")),
        ("אגח בלי מניות", (None, "")),
        ("כמות פדיון אגח", (None, "")),
    ],
)
def test_company_and_series(name, expected):
    assert fx.company(name) == expected


def test_the_window_sums_a_company_across_series(tmp_path, monkeypatch):
    monkeypatch.setenv("DESK_ENV", "UAT")
    path = start.empty(tmp_path / "Home", demo=False)
    folder_import.load(path, sorted(folder_import.DEMO_FOLDER.glob("*.xlsx"))[-1:])
    newest = fu.screens.default_report(imports.catalog(path))
    ctx = fu.load(path, newest, "all", None)
    several = [
        g
        for g in ctx["issuers"]
        if g["scope"]["holders"] and fu.series_cell(ctx, g).count("<br>")
    ]
    assert several
    table = {t.split(" (")[0]: html for t, html in fu.issuer_tabs(ctx)}["קונצרני"]
    assert "סדרות" in table and f"<b>{fu.e(several[0]['name'])}</b>" in table
    shown = [g for g in sorted(ctx["issuers"], key=fu.largest_first)]
    names = [f"<b>{fu.e(g['name'])}</b>" for g in shown]
    places = [table.index(n) for n in names if n in table]
    assert len(places) > 1 and places == sorted(places)
    sizes = [g["scope"]["long"] - g["scope"]["short"] for g in shown]
    assert sizes == sorted(sizes, reverse=True)


def test_a_share_is_not_listed_as_the_companys_debt(tmp_path, monkeypatch):
    monkeypatch.setenv("DESK_ENV", "UAT")
    path = start.empty(tmp_path / "Home", demo=False)
    folder_import.load(path, sorted(folder_import.DEMO_FOLDER.glob("*.xlsx"))[-2:])
    newest = fu.screens.default_report(imports.catalog(path))
    without = with_bonds = 0
    for f in fu.load(path, newest, "all", None)["everyone"]:
        ctx = fu.load(path, newest, "one", f)
        held = ctx["hist"]["snaps"][f, ctx["dates"][f]]["held"]
        bonds = [sid for sid, h in held.items() if h["corporate"] and h["value"]]
        table = fund_view.top_companies(ctx)
        # Listed exactly when this fund itself holds corporate bonds, whatever
        # the other funds hold of the same company.
        assert bool(table) == bool(bonds), f
        without, with_bonds = without + (not bonds), with_bonds + bool(bonds)
    assert without and with_bonds


def test_a_company_row_opens_to_each_series_in_each_fund(tmp_path, monkeypatch):
    monkeypatch.setenv("DESK_ENV", "UAT")
    path = start.empty(tmp_path / "Home", demo=False)
    folder_import.load(path, sorted(folder_import.DEMO_FOLDER.glob("*.xlsx"))[-1:])
    newest = fu.screens.default_report(imports.catalog(path))
    ctx = fu.load(path, newest, "all", None)
    g = next(
        g
        for g in ctx["issuers"]
        if g["scope"]["holders"] and fu.series_cell(ctx, g).count("<br>")
    )
    table = fu.by_fund(ctx, g, True)
    assert all(fu.e(fu.label(ctx, f)) in table for f in ctx["funds"])
    # One row per series held, and the total row carries the company's share.
    assert table.count("<tr>") == fu.series_cell(ctx, g).count("<br>") + 3
    total = table.split("<tr>")[-1]
    for f in ctx["funds"]:
        assert f"<b>{fu.share_cell(g['funds'][f])}</b>" in total
    assert f"<b>{fu.share_cell(g['scope'])}</b>" in total
    opened = dict(fu.issuer_tabs(ctx))
    assert any(table in html for html in opened.values())
