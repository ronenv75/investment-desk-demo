"""Any security can be found on the morning screen, also when it is not a finding."""

from decimal import Decimal as D

from streamlit.testing.v1 import AppTest

import findings_ui as fu
import folder_import
import imports
from tools.fruit_demo import start


def _loaded(tmp_path, monkeypatch):
    monkeypatch.setenv("DESK_ENV", "UAT")
    path = start.empty(tmp_path / "Home", demo=False)
    for file in sorted(folder_import.DEMO_FOLDER.glob("*.xlsx"))[-6:]:
        folder_import.load(path, [file])
    newest = fu.screens.default_report(imports.catalog(path))
    return path, fu.load(path, newest, "all", None)


def test_the_total_covers_every_fund_also_outside_the_findings(tmp_path, monkeypatch):
    _, ctx = _loaded(tmp_path, monkeypatch)
    parts = fu._parts(ctx, ctx["funds"], 0)
    shown = {sid for g in fu.found(ctx) for sid in g["securities"]}
    quiet = [s for s in fu.lookup_options(ctx) if s not in shown]
    sid = max(
        quiet, key=lambda s: len(fu.fx.total(parts, ctx["funds"], [s])["holders"])
    )
    holders = [f for f in ctx["funds"] if sid in parts[f]["held"]]
    assert len(holders) > 1
    quantity = sum(parts[f]["held"][sid]["qty"] for f in holders)
    value = sum(parts[f]["held"][sid]["value"] for f in holders)
    assert quantity > 0 and value > 0

    card = fu.lookup_card(ctx, sid, fu.lookup_options(ctx)[sid])
    assert f"מוחזק ב־{len(holders)} קרנות" in card
    total = card[card.index("<b>כל הקרנות</b>") :]
    assert fu.amount(quantity) in total
    assert fu.fx.money(value) in total
    assert all(fu.e(fu.label(ctx, f)) in card for f in holders)


def test_long_and_short_are_not_netted(tmp_path, monkeypatch):
    _, ctx = _loaded(tmp_path, monkeypatch)
    parts = fu._parts(ctx, ctx["funds"], 0)
    sid, holders = next(
        (s, h)
        for s in fu.lookup_options(ctx)
        if len(h := [f for f in ctx["funds"] if s in parts[f]["held"]]) > 1
    )
    held = parts[holders[0]]["held"][sid]
    held.update(qty=D(-7), value=D(-7000))
    card = fu.lookup_card(ctx, sid, held["name"])
    total = card[card.index("<b>כל הקרנות</b>") :]
    long = sum(parts[f]["held"][sid]["qty"] for f in holders[1:])
    assert fu.amount(long) in total
    assert "שורט" in total and "-7" in total


def test_the_screen_offers_the_search(tmp_path, monkeypatch):
    path, ctx = _loaded(tmp_path, monkeypatch)
    script = f"""
from datetime import date
from pathlib import Path
import findings_ui, imports
path = Path({str(path)!r})
findings_ui.render(path, imports.catalog(path), date(2026, 12, 14))
"""
    app = AppTest.from_string(script, default_timeout=60).run()
    assert not app.exception
    sid, name = next(iter(fu.lookup_options(ctx).items()))
    app.selectbox(key="find_security").set_value(sid).run()
    assert not app.exception
    assert f"<h5>{fu.e(name)} · " in "".join(x.value for x in app.markdown)
