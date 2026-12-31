"""Single-user synthetic Streamlit dashboard."""

import os
from pathlib import Path

import streamlit as st

import desk_errors
import desk_security
import desk_storage
import uat_paths
from desk import html
from import_ui import workspace

desk_errors.install()
st.set_page_config(
    page_title="Investment Desk | בקרת השקעות",
    layout="wide",
    initial_sidebar_state="collapsed",
)
S = st.session_state
try:
    desk_security.verify()
except ValueError:
    st.error(
        "הגדרות האבטחה של Streamlit אינן מאושרות. ההפעלה נעצרה. יש להפעיל באמצעות desk_start.py"
    )
    st.stop()
prod = desk_storage.production()
if prod:
    from morning_ui import local_access

    try:
        if not local_access():
            raise ValueError("local")
        home = uat_paths.location(desk_storage.prod_home(Path(os.environ["DESK_HOME"])))
    except (ValueError, KeyError, OSError):
        st.error("הפעלת PROD דורשת חיבור מקומי ותיקיית ייצור חיצונית מאושרת ונפרדת")
        st.stop()
else:
    configured = os.getenv("DESK_HOME", "").strip()
    try:
        if configured:
            home = uat_paths.location(configured)
        elif os.getenv("DESK_ENV", "").strip():
            raise ValueError("explicit")
        else:
            home = Path("data/dashboard-synthetic").resolve()
    except ValueError as exc:
        st.error(
            f"תיקיית הנתונים אינה בטוחה · קוד {desk_errors.code(exc)}. הפעלה נעצרה."
        )
        st.stop()
    try:
        desk_storage.guard_uat(home)
    except ValueError:
        st.error("נבחרה תיקיית ייצור ללא מצב PROD")
        st.stop()
home.mkdir(parents=True, exist_ok=True)
if os.getenv("DESK_ENV", "").strip().upper() == "UAT":
    st.warning(
        "הדגמה · כל הנתונים מומצאים"
    )
pref = home / "theme.txt"
pages = {"findings": "בוקר", "fund": "תיק הקרן", "sheet": "דף קרן"}


def theme():
    S.mode = "light" if S.mode == "dark" else "dark"
    pref.write_text(S.mode, encoding="utf8")


def nav(key):
    S.page = key


S.setdefault(
    "mode",
    "light" if pref.exists() and pref.read_text(encoding="utf8") == "light" else "dark",
)
S.setdefault("page", "findings")
css = (
    Path(__file__)
    .with_name("desk.css")
    .read_text(encoding="utf-8-sig")
    .replace("\n", " ")
)
html(f'<style>{css}</style><i class="palette-{S.mode}"></i>')
# The morning's terminal colours on every screen, unless another look was picked.
if S.mode == "dark" and S.get("find_version", "a") == "a":
    html(
        "<style>:root:has(.palette-dark){--bg:#07090b;--head:#0d1114;--panel:#0d1114;"
        "--line:#27313a;--fg:#e6e6e6;--dim:#93a0ab;--accent:#f0a020;--pos:#3fd17a;"
        "--neg:#ff6b6b}</style>"
    )
with st.container(key="mast"):
    cols = st.columns([2.8, 1.1, 1.2, 1.2, 0.8, 1])
    cols[0].markdown(
        '<div class="brand" dir="ltr">◫　INVESTMENT DESK <b>AI</b></div>',
        unsafe_allow_html=True,
    )
    for col, (key, title) in zip(cols[1:4], pages.items()):
        col.button(
            title,
            key=key,
            type="primary" if S.page == key else "secondary",
            on_click=nav,
            args=(key,),
            width="stretch",
        )
    cols[-1].button(
        "☀ בהיר" if S.mode == "dark" else "☾ כהה",
        key="theme",
        on_click=theme,
        width="stretch",
    )
workspace(home, prod=prod)
