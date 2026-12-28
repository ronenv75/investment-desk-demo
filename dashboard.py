"""Single-user synthetic Streamlit dashboard."""

import json
import os
import sqlite3
from contextlib import closing
from datetime import date, datetime
from hashlib import sha256
from pathlib import Path

import streamlit as st

import desk_errors
import desk_security
import desk_storage
import uat_paths
from alerts import evaluate
from desk import (
    business,
    coverage,
    e,
    events,
    exposure_table,
    html,
    ltr,
    overview,
    portfolio,
    security,
    table,
)
from desk_history import capture, catalog, digest, issuer_view, restore, submit
from financial.__main__ import demo
from financial.engine import calculate, from_db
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
db = home / "morning.sqlite"
config = home / "config.json"
pages = {
    "overview": "סקירת בוקר",
    "alerts": "מרכז התראות",
    "portfolio": "חקר קרנות",
    "data": "ניהול ובקרה",
}
MANAGE = {
    "data": "נתונים, ייבוא ומדיניות",
    "portfolio": pages["portfolio"],
    "alerts": pages["alerts"],
    "overview": "תמונת בוקר מלאה",
}
periods = {
    "daily": "יום קודם",
    "weekly": "שבוע קודם",
    "mtd": "MTD",
    "ytd": "YTD",
    "selected": "תאריך נבחר",
}


def theme():
    S.mode = "light" if S.mode == "dark" else "dark"
    pref.write_text(S.mode, encoding="utf8")


def reset():
    leave_report()
    S.fund = S.kind = S.priority = "all"
    S.period = "daily"
    S.day, S.version = records[0]
    S.pop("selected", None)


def nav(key):
    S.page = key
    if "manage" in S:
        S.manage = False  # the menu closes once something is chosen


def latest():
    leave_report()
    S.version = next(v for d, v in records if d == S.day)
    S.pop("selected", None)


def select_fund(f):
    S.fund = f
    S.page = "portfolio"


def fund_links():
    for col, f in zip(st.columns(len(funds)), funds):
        col.button(
            "ניתוח הקרן · " + f,
            key="open" + f,
            on_click=select_fund,
            args=(f,),
            width="stretch",
        )


def body(day, version):
    try:
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as con:
            row = con.execute(
                "SELECT body, hash FROM snapshots WHERE day=? AND version=?",
                (day, version),
            ).fetchone()
        if (
            not row
            or not isinstance(row[0], str)
            or sha256(row[0].encode()).hexdigest() != row[1]
        ):
            raise ValueError("invalid_snapshot")
        snapshot = json.loads(row[0])
        if not isinstance(snapshot, dict) or not isinstance(
            snapshot.get("holdings"), dict
        ):
            raise TypeError("invalid_snapshot")
        return snapshot
    except (TypeError, ValueError, sqlite3.Error, RecursionError):
        st.error(
            "לא ניתן להציג את הדוח. נתוני המקור לגרסה שנבחרה חסרים או פגומים. יש לבדוק את הקליטה."
        )
        st.button("חזרה לדוח פעיל", key="source_reset", on_click=reset)
        st.stop()


def labels(snapshot):
    result = {
        h["Security ID"]: h["Security Name"]
        for h in snapshot["holdings"].values()
        if h.get("Security Name")
    }
    result.update(
        {
            k: v["Security Name"]
            for k, v in snapshot["market"].items()
            if v.get("Security Name")
        }
    )
    return result


def data_center(r, snapshot, names, history):
    table(
        "כיסוי התאמות לפי קרן",
        "קרן|כיסוי|חסרה התאמת שוק",
        [
            [
                ltr(f),
                ltr(coverage(*counts))
                + f'<progress dir="ltr" max="{counts[1]}" value="{counts[0]}"></progress>',
                ", ".join(
                    security(h["Security ID"], names)
                    for h in snapshot["holdings"].values()
                    if h["Fund ID"] == f and h["Security ID"] not in snapshot["market"]
                )
                or "—",
            ]
            for f, counts in r["coverage"].items()
        ],
    )
    with st.expander("תיעוד טכני · חותמות זמן מדויקות וקודי איכות"):
        st.json(
            {
                "audit": history,
                "issues": r["issues"],
                "markets": {
                    s: {k: v for k, v in m.items() if k.endswith("_reason")}
                    for s, m in r["market"].items()
                },
            }
        )
    table(
        "ניסיונות קליטה אחרונים · UTC",
        "מועד|יום|גרסה|מצב|הערות",
        [
            [
                ltr(datetime.fromisoformat(t).strftime("%d/%m/%Y %H:%M:%S UTC")),
                ltr(d),
                ltr(v),
                business(status),
                " · ".join(business(c) for c in json.loads(codes)) or "—",
            ]
            for t, d, v, status, codes in history
        ],
    )
    table(
        "זמינות שוק",
        "נייר|מחיר|תשואה|מרווח|מחזור",
        [
            [
                security(k, names),
                *[
                    (
                        "חסום · "
                        if j == "turnover_reason" and m["turnover_status"] == "BLOCKED"
                        else ""
                    )
                    + business(m[j] or "VALID")
                    for j in (
                        "price_reason",
                        "yield_reason",
                        "spread_reason",
                        "turnover_reason",
                    )
                ],
            ]
            for k, m in r["market"].items()
        ],
    )
    if historical:
        st.info("תיקונים זמינים רק בתצוגה הפעילה. יש לאפס את הבחירה לפני עריכה.")
        return
    html(
        '<div class="strip">תיקון אחזקות סינתטיות · כל הקרנות ביום הנבחר · מקור נשמר ללא שינוי</div>'
    )
    operations = {"modify": "שינוי", "add": "הוספה", "remove": "הסרה"}
    op = S.setdefault("operation", "modify")
    for col, (key, label) in zip(st.columns(3), operations.items()):
        col.button(
            label,
            key=key,
            type="primary" if op == key else "secondary",
            on_click=change_op,
            args=(key,),
            width="stretch",
        )
    rows = snapshot["holdings"]
    if op == "add":
        left, right = st.columns(2)
        f = left.selectbox("קרן להוספה", funds, key="new_fund", on_change=clear_pending)
        sid = right.text_input(
            "מזהה נייר חדש", value="006", key="new_security", on_change=clear_pending
        )
        target = f + "/" + sid
        item = {
            "Fund ID": f,
            "Security ID": sid,
            "Date": S.day,
            "source": "Holdings",
            "Currency": "ILS",
            "Security Name": names.get(sid, "Synthetic"),
            "Fund Name": next(
                h.get("Fund Name") for h in rows.values() if h["Fund ID"] == f
            ),
        }
    else:
        target = st.selectbox(
            "אחזקה · קרן / נייר", sorted(rows), key="holding", on_change=clear_pending
        )
        item = rows[target].copy()
    if op != "remove":
        context = (op, S.day, S.version, target)
        if S.get("edit_context") != context:
            S.edit_context = context
            clear_pending()
            for k in ("qty", "value", "weight", "currency", "fx", "name"):
                S.pop(k, None)
        fields = [
            ("qty", "Quantity", "כמות", "11"),
            ("value", "Market Value in ILS", "שווי ₪", "100"),
            ("weight", "Weight in Total Fund", "משקל %", "1"),
            ("currency", "Currency", "מטבע", "ILS"),
            ("fx", "FX Rate", "שער מט״ח", ""),
            ("name", "Security Name", "שם הנייר", ""),
        ]
        cols = st.columns(3)
        for i, (key, field, label, default) in enumerate(fields):
            initial = (
                default
                if key == "qty" and target == min(rows) and S.version == 1
                else item.get(field, default)
            )
            value = cols[i % 3].text_input(
                label, value=initial or "", key=key, on_change=clear_pending
            )
            item[field] = value or None
    identity = digest([S.day, S.version, op, target, item])
    if S.get("draft") != identity:
        clear_pending()
    if st.button("בדיקת שינוי", key="preview"):
        if op == "add" and (not sid or target in rows):
            st.error("נדרש מזהה ייחודי בקרן.")
            return
        S.pending = submit(db, snapshot, op, target, item)
        S.draft = identity
        st.rerun()
    if p := S.get("pending"):
        st.write(business(p["status"]))
        if p["status"] == "pending":
            table(
                "הבדלים לאישור",
                "מקור|מפתח|שדה / שינוי|לפני|אחרי",
                [[ltr(v) for v in (row + [None] * 5)[:5]] for row in p["changes"]],
            )
            if op != "modify":
                st.json(item)
            if st.button("אישור שינוי זה בלבד", key="approve"):
                result = submit(db, snapshot, op, target, item, p["token"])
                clear_pending()
                if result["status"] in ("saved", "partial"):
                    S.refresh_version = True
                    S.operation = "modify"
                    S.notice = "התיקון אושר · גרסה " + str(result["version"])
                    st.rerun()
                st.error("התיקון לא הופעל. יש לבדוק מחדש את הגרסה והשינוי.")
            st.button("ביטול", key="cancel", on_click=clear_pending)
        elif p.get("issues"):
            st.json(p["issues"])


def change_op(op):
    clear_pending()
    S.operation = op
    S.pop("edit_context", None)


def leave_report():
    clear_pending()
    S.pop("replay", None)


def pick_report(key):
    leave_report()
    entry = archive[key]
    S.replay = key
    S.day = entry["day"]
    S.version = entry["version"]
    S.fund = entry["fund"]
    S.period = entry["period"]
    if entry["selected"]:
        S.selected = date.fromisoformat(entry["selected"])
    else:
        S.pop("selected", None)
    S.page = "overview"


def clear_pending():
    S.pop("pending", None)


S.setdefault(
    "mode",
    "light" if pref.exists() and pref.read_text(encoding="utf8") == "light" else "dark",
)
# The business entry opens on the findings page.
S.setdefault(
    "page", "findings" if os.getenv("DESK_ENTRY", "") == "business" else "overview"
)
css = (
    Path(__file__)
    .with_name("desk.css")
    .read_text(encoding="utf-8-sig")
    .replace("\n", " ")
)
html(f'<style>{css}</style><i class="palette-{S.mode}"></i>')
# The morning's terminal colours on every screen, unless another look was picked.
if (
    os.getenv("DESK_ENTRY", "") == "business"
    and S.mode == "dark"
    and S.get("find_version", "a") == "a"
):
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
    business_nav = os.getenv("DESK_ENTRY", "") == "business" or S.get("business_entry")
    if business_nav:
        # The morning page is the product. Every technical screen sits under "ניהול".
        cols[1].button(
            "בוקר",
            key="findings",
            type="primary" if S.page == "findings" else "secondary",
            on_click=nav,
            args=("findings",),
            width="stretch",
        )
        cols[2].button(
            "תיק הקרן",
            key="fund",
            type="primary" if S.page == "fund" else "secondary",
            on_click=nav,
            args=("fund",),
            width="stretch",
        )
        cols[3].button(
            "דף קרן",
            key="sheet",
            type="primary" if S.page == "sheet" else "secondary",
            on_click=nav,
            args=("sheet",),
            width="stretch",
        )
        # Hidden: the older technical screens confused more than helped.
        # Delete the next line to bring the menu back.
        html("<style>.st-key-manage{display:none}</style>")
        with cols[4].popover("ניהול", width="stretch", key="manage", on_change="rerun"):
            for key, title in MANAGE.items():
                st.button(
                    title,
                    key=key,
                    type="primary" if S.page == key else "secondary",
                    on_click=nav,
                    args=(key,),
                    width="stretch",
                )
    else:
        for col, (key, title) in zip(cols[1:], pages.items()):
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
workspace(home, periods, labels, prod=prod)
try:
    if not config.exists() and not db.exists():
        if (home / "input.xlsx").exists():
            raise ValueError("existing_source")
        if os.getenv("DESK_ENV", "").strip():
            # Clean Business UAT start: demo data is never written to a named
            # environment. The first bank report is imported through the business entry.
            st.info(
                "התחלה נקייה · אין נתונים. יש לבחור ״יבוא עסקי · פרופיל בנק מאושר״"
                " ולייבא דוח בנק ראשון."
            )
            st.stop()
        _, cfg = demo(home)
        config.write_text(json.dumps(cfg), encoding="utf8")
    archive = catalog(db)
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as con:
        records = con.execute(
            "SELECT day,version FROM snapshots ORDER BY day DESC,version DESC"
        ).fetchall()
        history = con.execute(
            "SELECT time,day,version,status,codes FROM attempts ORDER BY rowid DESC LIMIT 5"
        ).fetchall()
    days = list(dict.fromkeys(d for d, v in records))
    if not days:
        raise ValueError("empty")
except (OSError, ValueError, sqlite3.Error):
    st.error("ניהול ובקרה · אין תמונה תקינה זמינה. נדרשת בדיקת הקליטה.")
    st.stop()
with st.expander("ארכיון דוחות · שחזור תצורה וכל ימי הבסיס"):
    for key, entry in reversed(archive.items()):
        st.button(
            f"שחזור #{key} · {entry['day']} · גרסה {entry['version']} · {entry['fund']} · {periods[entry['period']]} · {entry['created'][:19]} UTC",
            key=f"restore{key}",
            on_click=pick_report,
            args=(key,),
        )
if "notice" in S:
    st.success(S.pop("notice"))
if S.get("replay") and (S.replay not in archive or (S.day, S.version) not in records):
    st.error("שחזור חסום · גרסת המקור חסרה")
    st.button("חזרה לדוח פעיל", on_click=reset)
    st.stop()
with st.container(key="filters"):
    cols = st.columns([1.45, 1.3, 1.35, 1, 1.35, 1], vertical_alignment="bottom")
    day = cols[0].selectbox("יום דוח", days, key="day", on_change=latest)
    versions = [v for d, v in records if d == day]
    if S.pop("refresh_version", False):
        S.version = versions[0]
    version = cols[3].selectbox("גרסה", versions, key="version", on_change=leave_report)
    snapshot = body(day, version)
    funds = sorted({h["Fund ID"] for h in snapshot["holdings"].values()})
    fund = cols[1].selectbox(
        "קרן",
        ["all", *funds],
        format_func=lambda f: "כל הקרנות" if f == "all" else f,
        key="fund",
    )
    period = cols[2].selectbox(
        "השוואה", list(periods), format_func=periods.get, key="period"
    )
    selected = None
    if period == "selected":
        selected = (
            cols[4]
            .date_input(
                "בסיס נבחר",
                date.fromisoformat(day),
                max_value=date.fromisoformat(day),
                key="selected",
                disabled=bool(S.get("replay")),
            )
            .isoformat()
        )
    else:
        cols[4].markdown(
            '<div class="demo">●　סביבה סינתטית</div>', unsafe_allow_html=True
        )
    cols[5].button("איפוס", key="reset", on_click=reset, width="stretch")
try:
    replay = S.get("replay")
    historical = version != versions[0] or replay is not None
    if historical:
        if replay and (archive[replay]["day"], archive[replay]["version"]) != (
            day,
            version,
        ):
            raise ValueError("wrong_report")
        if replay is None:
            replay = next(
                (
                    key
                    for key, entry in archive.items()
                    if entry["day"] == day
                    and entry["version"] == version
                    and entry["selected"] == selected
                ),
                None,
            )
        if not replay or (
            period == "selected" and archive[replay]["selected"] != selected
        ):
            st.error("אין מפת שחזור מתאימה · יש לבחור דוח שמור בארכיון או לאפס.")
            st.stop()
        r, a = restore(db, replay, fund)
        cfg = r["config"]
        # restore verifies the archived calculation before applying a fund filter.
        # Period selection is a display choice and is not in the engine result hash.
        saved = archive[replay]
        exact_view = (fund, period, selected) == (
            saved["fund"],
            saved["period"],
            saved["selected"],
        )
        report_id = replay if exact_view else None
    else:
        cfg = json.loads(config.read_text(encoding="utf8"))
        r = from_db(
            db,
            cfg,
            day=day,
            versions={day: version},
            fund=None if fund == "all" else fund,
            selected=selected,
        )
        a = evaluate(r)
        report_id = capture(db, r, a, period, selected, fund)
    if S.page == "portfolio" and fund != "all":
        issuer_groups = issuer_view(
            snapshot, saved if historical else catalog(db)[report_id]
        )
except (OSError, ValueError, sqlite3.Error, KeyError, ArithmeticError):
    st.error(
        "שחזור או חישוב חסום · לא ניתן לאמת את נתוני המקור, הגרסאות או כללי החישוב."
    )
    st.stop()
names = labels(snapshot)
b = r["comparisons"][period]
if (
    period == "daily"
    and b["status"] != "VALID"
    and "last_available" in r["comparisons"]
):
    b = r["comparisons"]["last_available"]
n, total = map(sum, zip(*r["coverage"].values()))
warning = "כשל קליטה · נשמרה תמונה קודמת" if r["warning"] else ""
quality = "warn" if r["quality"] != "VALID" else "up"
base_label = ltr(b["day"] or "—") + " " + e(business(b["reason"]))
html(
    f'<div class="summary"><strong>{pages[S.page]}</strong><span>בסיס　{base_label}</span><span>כיסוי בבחירה　{ltr(coverage(n, total))}</span><b class="{quality}">● כלל הדוח · {business(r["quality"])}　{warning} {e(" · ".join(business(c) for c in r["issues"]))}</b></div>'
)
if b["reason"]:
    with st.expander("סיבה טכנית להשוואה"):
        html(ltr(b["reason"]))
if historical:
    if report_id is None:
        st.warning(
            f"תצוגה נגזרת לא מאומתת · מסננים שונים מהדוח השמור · גרסאות המקור נעולות · תצורה {cfg['version']}"
        )
        st.button(
            "פתיחה מחדש של הדוח המקורי",
            key="reopen",
            on_click=pick_report,
            args=(replay,),
        )
    else:
        st.info(
            f"שחזור מאומת #{report_id} · תצורה {cfg['version']} · גרסאות מקור נעולות · איפוס לחזרה לדוח הפעיל"
        )
    if history and history[0][3] == "failed":
        st.warning("כשל קליטה בניסיון האחרון · הדוח המשוחזר נשמר")
caption = f"דוח #{report_id}" if report_id is not None else "תצוגה נגזרת"
with st.expander(f"{caption} · גרסאות מקור וכללי חישוב"):
    st.json(
        {
            "versions": r["versions"],
            "hashes": r["hashes"],
            "configuration": cfg,
            "rules_version": a["rules_version"],
            "engine": r["engine"],
            "alerts_engine": a["alerts_engine"],
        }
    )
if S.page == "overview":
    overview(r, a, names)
    fund_links()
    st.button("לכל פרטי ההתראות", on_click=nav, args=("alerts",))
elif S.page == "alerts":
    x, y = st.columns(2)
    pr = x.selectbox(
        "עדיפות",
        ["all", "HIGH", "NORMAL"],
        key="priority",
        format_func={"all": "כל העדיפויות", "HIGH": "גבוהה", "NORMAL": "רגילה"}.get,
    )
    kind = y.selectbox(
        "סוג",
        ["all", "exposure", "market", "holding"],
        key="kind",
        format_func={
            "all": "כל הסוגים",
            "exposure": "חשיפה",
            "market": "שוק",
            "holding": "אחזקה",
        }.get,
    )
    events(a, names, priority=pr, kind=kind)
    with st.expander("מקורות, גרסאות וסיבות לחסימה"):
        st.json(
            {
                k: a[k]
                for k in (
                    "day",
                    "daily",
                    "rules_version",
                    "mapping",
                    "engine",
                    "alerts_engine",
                    "versions",
                    "hashes",
                    "market_status",
                    "missing_positions",
                )
            }
        )
        st.json(json.dumps(a["events"], default=str, ensure_ascii=False))
elif S.page == "portfolio":
    if fund == "all":
        st.info("יש לבחור קרן בסרגל העליון כדי להציג את התיק.")
        fund_links()
    else:
        base = None
        if b["version"]:
            base = calculate({b["day"]: body(b["day"], b["version"])}, cfg)
            names = {**labels(body(b["day"], b["version"])), **names}
        portfolio(r, base, b, names, issuer_groups)
        with st.expander("חשיפות ומגבלות הקרן"):
            exposure_table([(fund, k, x) for k, x in r["exposures"][fund].items()])
else:
    data_center(r, snapshot, names, history)
