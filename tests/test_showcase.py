"""The demo files in the repository: invented, loadable, and compared day to day."""

import openpyxl

import findings_ui as fu
import folder_import
import imports
from tools.fruit_demo import build, start

DATES = [f"2026-12-{d:02}" for d in (1, 2, 3, 4, 7, 8, 9, 10, 11)]


def cells(path):
    book = openpyxl.load_workbook(path, read_only=True)
    try:
        return [list(r) for r in book.worksheets[0].iter_rows(values_only=True)]
    finally:
        book.close()


def test_the_committed_files_are_exactly_what_the_invented_generator_writes(
    tmp_path,
):
    fresh = build.build(tmp_path, build.SHOWCASE_DAYS, skip=1)
    committed = sorted(build.SHOWCASE.glob("*.xlsx"))
    assert [f.name for f in committed] == [f"holdings-{d}.xlsx" for d in DATES]
    for file in committed:
        assert cells(file) == cells(fresh / file.name), file.name


def test_the_demo_loads_and_compares_a_day_and_a_week(tmp_path, monkeypatch):
    monkeypatch.setenv("DESK_ENV", "UAT")
    path = start.empty(tmp_path / "Home", demo=False)
    folder_import.load(path, sorted(build.SHOWCASE.glob("*.xlsx")))
    catalog = imports.catalog(path, valuation_labels=True)
    assert sorted(d for _, d, _ in catalog) == DATES
    ctx = fu.load(path, fu.screens.default_report(imports.catalog(path)), "all", None)
    assert fu.compared(ctx, path) == (True, "השינויים: 2026-12-11 מול 2026-12-10")
    for f in ctx["funds"]:
        assert (f, "2026-12-04") in ctx["hist"]["snaps"]  # five trading days back
    assert fu.found(ctx)
    assert not any("חסר הדוח" in x for x in fu.not_checked(ctx))
    assert dict(fu.issuer_tabs(ctx))
