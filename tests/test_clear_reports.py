"""Start over with no files, keep the limits, keep a copy."""

import sqlite3
from contextlib import closing

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

import clear_reports
import folder_import
import fund_limits
import imports
from tools.fruit_demo import start


def loaded(tmp_path, monkeypatch, *, demo):
    monkeypatch.setenv("DESK_ENV", "UAT")
    path = start.empty(tmp_path / "Home", demo=demo)
    files = sorted(folder_import.DEMO_FOLDER.glob("*.xlsx"))
    for file in files[-2:]:
        folder_import.load(path, [file])
    fund_limits.save(path, "09999901", {"319": ("0", "47")})
    return path, files


def reports(path):
    with closing(sqlite3.connect(path)) as db:
        return db.execute("SELECT count(*) FROM reports").fetchone()[0]


def test_clearing_keeps_limits_and_a_copy_and_files_load_again(tmp_path, monkeypatch):
    path, files = loaded(tmp_path, monkeypatch, demo=False)
    limits = fund_limits.load(path)
    copy = clear_reports.clear(path)
    assert imports.catalog(path) == [] and fund_limits.load(path) == limits
    assert reports(copy) == 2 and copy.parent == path.parent / "cleared"
    folder_import.load(path, [files[-1]])  # the same file is new again
    assert reports(path) == 1


def test_a_failed_copy_clears_nothing(tmp_path, monkeypatch):
    path, _ = loaded(tmp_path, monkeypatch, demo=False)
    (path.parent / "cleared").write_text("a file where the folder should be")
    with pytest.raises(OSError):
        clear_reports.clear(path)
    assert reports(path) == 2


def test_the_button_needs_the_tick_and_leaves_an_empty_screen(tmp_path, monkeypatch):
    path, _ = loaded(tmp_path, monkeypatch, demo=True)
    monkeypatch.setenv("DESK_ENTRY", "business")
    monkeypatch.setenv("DESK_HOME", str(path.parent))
    monkeypatch.setattr(type(st.context), "ip_address", property(lambda _: "127.0.0.1"))
    st.config.set_option("server.address", "127.0.0.1")
    app = AppTest.from_file("../dashboard.py", default_timeout=120).run()
    app.button(key="clear_files").click().run()
    assert reports(path) == 2  # no tick, nothing happens
    app.checkbox(key="clear_sure").check().run()
    app.button(key="clear_files").click().run()
    assert not app.exception and reports(path) == 0
    assert app.file_uploader(key="workbook")
    assert fund_limits.load(path)
