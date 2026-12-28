import sqlite3
import subprocess
from datetime import date, timedelta
from time import perf_counter
from zipfile import BadZipFile

import streamlit as st

import bank_policy as bp
import market_mapping as mm
import morning as m
from alerts.engine import exposure_events
from financial.history_view import bond_scope, relative_coverage
from financial.metrics import display

CHANGE = {
    "CloseShr": "price",
    "BrutoYield": "yield_bp",
    "DurationBruto": "duration",
    "InterpolatedCorporationDiff": "spread_bp",
}


def table(b, obj, changes=None):
    data = []
    for k, role in b["ids"].items():
        for j, (f, v) in enumerate(zip(m.FIELDS[role], obj["rows"][k])):
            row = {"נייר": k, "שדה": f, "מקור": v if v is not None else "חסר"}
            if changes:
                row["שינוי"] = changes[k][j] or "אין זוג"
            data.append(row)
    st.caption(
        f"שדות עם ערך · {sum(v is not None for row in obj['rows'].values() for v in row)}/{len(data)}"
    )
    st.dataframe(data, hide_index=True)


def local_access():
    return st.get_option("server.address") in (
        "127.0.0.1",
        "::1",
    ) and st.context.ip_address in (None, "127.0.0.1", "::1", "::ffff:127.0.0.1")


def panel(path, i):
    if not local_access():
        st.caption("תמונת בוקר זמינה רק בחיבור מקומי לשרת מקומי.")
        return
    try:
        show(path, i)
    except subprocess.TimeoutExpired:
        st.error("Excel לא השיב בזמן. בדקו את מופע העבודה לפני ניסיון נוסף.")
    except (ValueError, KeyError, sqlite3.Error, OSError) as exc:
        st.error(
            {
                "decision": "החלטת ההשוואתיות או רשימת ההחרגות שונה מהתצפית השמורה. השינוי נחסם והמקור נשמר.",
                "conflict": "ערכים סותרים לאותו יום. המקור השמור נשמר ללא שינוי.",
                "day": "נדרש יום מסחר קודם בלוח הבורסה המאומת.",
                "pending": "נותרו תאים בהמתנה או בשגיאה בתום הזמן.",
                "excel": "בדקו זמינות Excel וחיבור Terminal.",
                "empty": "כל התאים ריקים.",
                "cell": "שגיאת תא או ערך שאינו תקין במקור.",
                "base": "יש לבחור דוח בנק תקין ועדכני לשמירה.",
            }.get(str(exc), "לא ניתן לאמת את נתוני הבוקר. בדקו את המקור והדוח.")
        )


def identity_choices(path, b, proposal):
    """One explicit decision per unresolved name. Nothing is preselected."""
    reused = mm.reusable(path, b, proposal)
    if reused:
        st.caption(f"אישורי זהות קודמים ללא שינוי בראיות · {len(reused)}")
    open_ids = [k for k in proposal["review"] if k not in reused]
    choices = {}
    for k in open_ids:
        names = " / ".join(mm.evidence(b, proposal, k)["bank_names"])
        choice = st.radio(
            f"{k} · בנק: {names} · Terminal: {proposal['identities'][k]['name']}",
            ["approved", "rejected"],
            index=None,
            format_func={"approved": "אישור זהות", "rejected": "דחייה"}.get,
            horizontal=True,
            key=f"identity_{m.digest(proposal)[:12]}_{k}",
        )
        if choice:
            choices[k] = choice
    if len(choices) < len(open_ids):
        st.caption(f"ממתינים להחלטה · {len(open_ids) - len(choices)} ניירות")
    return choices


UNVERIFIED = (
    "זהות הניירות בתצפית לא אומתה מול מיפוי נעול · קריאה היסטורית בלבד, ללא התראות שוק."
)


def completion(path, b, saved):
    """One retrieval per click. Nothing retries by itself."""
    units = m.outstanding(b, saved)
    if not units or saved.get("calendar") != m.calendar()["version"]:
        return False
    day = saved["day"]
    states = [m.status(b["ids"][k], saved["rows"][k]) for k in units]
    st.warning(
        f"תצפית {day} אינה שלמה · חלקי {states.count('partial')} · לא זמין {states.count('unavailable')}"
    )
    token = b["key"] + day + b.get("identity", "")
    ok = st.checkbox(
        "אימתתי חיבור Terminal לשליפת החוסרים בלבד", key="complete_ok" + token
    )
    if st.button("השלמת נתונים חסרים", disabled=not ok):
        st.session_state.pop("morning_preview", None)
        draft = m.complete(b, saved, ok)
        if draft:
            st.session_state.morning_preview = draft
        else:
            st.info("לא התקבלו ערכים חדשים. התצפית השמורה לא שונתה.")
    draft = st.session_state.get("morning_preview")
    if draft and draft.get("parent") == m.digest(saved):
        table(b, draft)
        verified = st.checkbox(
            "אימתתי את הערכים שהושלמו מול Terminal. החרגות ואישור ההשוואתיות נשמרים ללא שינוי",
            key="complete_units" + draft["at"],
        )
        if st.button("שמירת גרסה מושלמת", disabled=not verified):
            m.save(
                path,
                draft,
                verified,
                comparable=saved.get("comparable", False),
                excluded=saved.get("excluded", []),
            )
            st.session_state.market_save_result = f"תצפית {day} נשמרה כגרסה חדשה"
            del st.session_state.morning_preview
            st.rerun()
    return True


def show(path, i):
    st.subheader("תמונת בוקר · Terminal היסטורי")
    b = m.base(path, i)
    st.caption(
        f"סל קבוע מדוח #{i} · שיערוך {', '.join(sorted(set(b['bank'].get('fund_dates', {}).values()))) or b['bank']['day']} · {len(b['ids'])} ניירות משויכים"
    )
    if b["excluded"]:
        st.warning(
            "מחוץ לכיסוי עקב היעדר מזהה או שיוך מתאים · " + ", ".join(b["excluded"])
        )
    saved = m.history(path, b)
    if saved:
        current = st.selectbox("יום שוק שמור", list(saved))
        prior = st.selectbox(
            "השוואה ליום קודם",
            [d for d in saved if d < current] + [None],
            format_func=lambda x: x or "ללא השוואה",
        )
        obj = saved[current]
        if not all(
            m.bound_to(b, saved[d]) for d in (current, prior) if d
        ):
            st.warning(UNVERIFIED)
            table(b, obj)
            return
        st.caption(
            "משיכה UTC · " + obj["at"] + (" · " + saved[prior]["at"] if prior else "")
        )
        summary, changes = m.calculate(b, obj, saved.get(prior))
        if prior:
            comparison, _ = m.overview(b, obj, saved[prior])
            for sid, role in b["ids"].items():
                row = comparison.get(sid, {})
                changes[sid] = [
                    display(row.get(CHANGE[field])) if field in CHANGE else None
                    for field in m.FIELDS[role]
                ]
        st.caption(
            "שינוי תשואה ומרווח בנ״ב · מח״מ בשנים · שינוי מחיר באחוזים רק לאחר אימות אירועי חברה. אין להסיק תשואה כוללת או עסקאות."
        )
        table(b, obj, changes)
        metrics = []
        for fund, sides in summary.items():
            matched = {
                sid
                for side in sides.values()
                for sid in side["bonds"].get("all", {}).get("ids", [])
                if any(v is not None for v in obj["rows"][sid])
            }
            full, covered, n, total = bond_scope(b["bank"], fund, matched)
            if total:
                st.caption(
                    f"{fund} · אג״ח לפי K חתום באחוזים · מלא {display(full) or 'חסר'} · עם נתון {display(covered) or 'חסר'} · כיסוי יחסי {relative_coverage(full, covered) or 'חסר'} · {n}/{total}"
                )
            for side, values in sides.items():
                for name, x in values["bonds"].get("all", {}).items():
                    if name in ("yield", "duration", "spread"):
                        metrics.append(
                            {
                                "קרן": fund,
                                "צד": side,
                                "מדד": name,
                                "ערך": x["display"],
                                "יחידה": x["unit"],
                                "כיסוי שווי %": x["coverage_pct"],
                                "ניירות": f"{x['included']}/{x['candidates']}",
                            }
                        )
        if metrics:
            st.caption("אג״ח משויכות בלבד · משקל לפי שווי מוחלט · מרווח לחברות בלבד")
            st.dataframe(metrics, hide_index=True)
    if "mapping" in b:
        st.caption("מיפוי Terminal נעול · " + b["mapping"]["version"])
    elif (
        not saved
        and (path.parent / mm.FILE).is_file()
        and i == m.imports.catalog(path)[0][0]
    ):
        try:
            proposal = mm.candidate(path, b)
            cfg = proposal["profile"]
            st.caption(
                f"מיפוי מוצע · {cfg['version']} · {cfg['from']} – {cfg['until']} · {len(proposal['ids'])} ניירות"
            )
            if proposal["review"]:
                st.warning("שם שונה לגמרי במקור · בדקו זהות לפני נעילה")
                st.dataframe(
                    [
                        {
                            "נייר": k,
                            "בדוח הבנק": next(
                                h.get("Security Name")
                                for h in b["bank"]["holdings"].values()
                                if h["Security ID"] == k
                            ),
                            "ב־Terminal": proposal["identities"][k]["name"],
                        }
                        for k in proposal["review"]
                    ],
                    hide_index=True,
                )
            choices = identity_choices(path, b, proposal)
            pending = len(proposal["review"]) - len(mm.reusable(path, b, proposal))
            if st.button(
                "אימתתי זהות, מקור ישראלי ותחולה היסטורית. נעילת המיפוי לדוח",
                key=m.digest(proposal),
                disabled=len(choices) < pending,
            ):
                mm.bind(path, b, proposal, choices)
                st.rerun()
        except (ValueError, KeyError, TypeError, OSError, StopIteration, IndexError, BadZipFile):
            st.error("מיפוי Terminal לא אומת. בדקו מבנה, תחולה וזהות.")
            return
    if "mapping" not in b:
        st.info("משיכה, השלמה ושמירה זמינות רק לאחר נעילת מיפוי Terminal מאומת לדוח.")
        return
    if not b["ids"] or i != m.imports.catalog(path)[0][0]:
        st.caption("משיכה זמינה בדוח האחרון עם שיוך ניירות בלבד")
        return
    with st.expander("מזהים ושיוך לפני משיכה"):
        st.dataframe(
            [{"נייר": k, "מקור": v} for k, v in b["ids"].items()], hide_index=True
        )
    day = st.date_input(
        "יום שוק למשיכה",
        value=date.today() - timedelta(days=1),
        max_value=date.today() - timedelta(days=1),
    ).isoformat()
    if not b["mapping"]["from"]<=day<=b["mapping"]["until"]:
        st.warning("המיפוי אינו מאומת ליום זה. לא תבוצע משיכה.")
        return
    if day in saved:
        st.info(f"תצפית {day} כבר שמורה בדוח. משיכה חוזרת אינה מחליפה ערכים או החלטות.")
    if message := st.session_state.pop("market_save_result", None):
        st.info(message)
    partial = day in saved and completion(path, b, saved[day])
    if day in saved:
        if not partial:
            st.info("הנתונים המאומתים זמינים בתצפית השמורה. לא תבוצע משיכה כפולה.")
        return
    token = b["key"] + day + b.get("identity", "")
    ok = st.checkbox(
        "אימתתי יום מסחר מול הלוח, מזהים ושיוך ניירות ב־Terminal",
        key="calendar" + token,
    )
    if st.button("משיכת נתונים היסטוריים", disabled=not ok):
        st.session_state.pop("morning_preview", None)
        start=perf_counter()
        st.session_state.morning_preview = m.preview(b, day, ok)
        elapsed=perf_counter()-start
        st.caption(f"שליפה ואימות עד תצוגה מקדימה · {elapsed:.2f} שניות · {sum(len(m.FIELDS[v]) for v in b['ids'].values())} נוסחאות")
    draft = st.session_state.get("morning_preview")
    if (
        ok
        and draft
        and "parent" not in draft
        and draft["key"] + draft["day"] + draft.get("identity", "") == token
    ):
        st.caption("לפני שמירה · " + draft["at"])
        table(b, draft)
        verified = st.checkbox(
            "אימתתי מול Terminal את היום, השלמת הטעינה והחוסרים, סגירה ביחידות מקור, מח״מ בשנים ותשואה ומרווח בנקודות אחוז",
            key="units" + draft["at"],
        )
        priced = list(b["ids"])
        names = {
            h["Security ID"]: h.get("Security Name") or ""
            for h in b["bank"]["holdings"].values()
        }
        excluded = (
            st.multiselect(
                "החרגה ממחיר · אקס־דיבידנד, פדיון חלקי, אירוע חברה או השוואתיות לא מאומתת",
                priced,
                format_func=lambda k: f"{k} · {names[k]}",
                key="excluded" + draft["at"],
            )
            if priced
            else []
        )
        comparable = st.checkbox(
            "אימתתי שהסגירות שלא הוחרגו בנות השוואה · מניות וקרנות סל (דיבידנד ואירועי חברה), אג״ח (פדיון חלקי) ויחידות מחיר",
            key="comparable" + draft["at"] + m.digest(sorted(excluded)),
        )
        if st.button("שמירת יום מאומת", disabled=not verified):
            created = m.save(
                path, draft, verified, comparable=comparable, excluded=excluded
            )
            st.session_state.market_save_result = (
                f"תצפית {day} נשמרה"
                if created
                else f"כפילות · תצפית {day} כבר שמורה, לא נוצר עותק נוסף"
            )
            del st.session_state.morning_preview
            st.rerun()


METRICS = {
    "price": "מחיר %",
    "yield_bp": "תשואה נ״ב",
    "spread_bp": "מרווח נ״ב",
    "duration": "מח״מ שנים",
}


def select(label, key, options, fmt=str):
    if key in st.session_state and st.session_state[key] not in options:
        del st.session_state[key]
    return st.selectbox(label, options, format_func=fmt, key=key)


def policy(path, i, bank, r, a):
    cfg = bp.bound(path, i)
    if cfg or (path.parent / bp.FILE).is_file():
        try:
            bank = m.base(path, i)["bank"]
        except (ValueError, KeyError, TypeError):
            st.warning("לא ניתן לאמת את הדוח מול המדיניות. אין קביעת עמידה.")
            return False
    if cfg:
        try:
            bp.isolated(cfg, path)
        except (ValueError, KeyError, OSError):
            st.warning(
                "סיווג המדיניות או תיקיית העבודה אינם תואמים לסביבה (DESK_ENV). אין קביעת עמידה."
            )
            return False
        try:
            bp.applicable(bank, cfg)
        except (ValueError, KeyError, TypeError):
            st.warning("המדיניות אינה מכסה את כל הקרנות והמגבלות. אין קביעת עמידה.")
            return False
    if not cfg:
        if (path.parent / bp.FILE).is_file() and local_access():
            st.info(
                "קיימת מדיניות מקומית שטרם נעולה לדוח זה. מסך זה לקריאה בלבד. השיוך והנעילה מתבצעים בזרימה המורשית במרכז הנתונים, בלשונית תקינות המערכת."
            )
        return False
    st.caption(
        ("מדיניות UAT-ONLY · אינה מדיניות אמיתית · " if cfg["environment"] == "UAT" else "מדיניות ")
        + f"{cfg['version']} · דוח #{i} · חשיפות בנק מדווחות באחוזים לפי תאריך הקרן"
    )
    xs = {f: bp.measure(bank, f, cfg) for f in r["exposures"]}
    r["exposures"] = a["exposures"] = xs
    a["events"] = [
        dict(ev, day=bank["fund_dates"][ev["fund"]]) for ev in exposure_events(r)
    ] + [ev for ev in a["events"] if ev["type"] != "exposure"]
    return True


def policy_binding(path, i):
    """Authorized workflow: verify a local policy file and lock it to one report.

    The only place that calls bp.bind. Viewing a policy never reaches this function.
    """
    if bp.bound(path, i):
        st.caption("המדיניות כבר נעולה לדוח זה. אין פעולה זמינה.")
        return False
    if not ((path.parent / bp.FILE).is_file() and local_access()):
        st.caption("אין קובץ מדיניות מקומי לשיוך או שהגישה אינה מקומית.")
        return False
    try:
        bank = m.base(path, i)["bank"]
        candidate = bp.local(path)
        bp.isolated(candidate, path)
        bp.applicable(bank, candidate)
    except (ValueError, KeyError, TypeError, OSError, ArithmeticError, AttributeError):
        st.error("מדיניות לא תקינה או אינה תואמת לדוח. בדיקת מגבלות חסומה.")
        return False
    env = candidate.get("environment", "UAT")
    st.warning(
        f"פעולה מורשית ובלתי הפיכה · סביבה {env}"
        + (" · מדיניות סינתטית UAT-ONLY, אינה מדיניות אמיתית" if env == "UAT" else "")
    )
    with st.expander("שיוך מדיניות מקומית לדוח"):
        st.json(candidate)
        if st.button(
            "אימות קודי המקור ויחידות K באחוזים ונעילת המדיניות לדוח",
            key=f"bind{i}_{m.digest(candidate)}",
        ):
            bp.bind(path, i, candidate)
            st.rerun()
    return True


def market_dates(i, saved):
    current = select("יום שוק", "morning_day", list(saved))
    earlier = [x for x in saved if x < current]
    if st.session_state.get("previous_market_selection") != (i, current):
        st.session_state.pop("morning_prior", None)
        st.session_state.previous_market_selection = (i, current)
    prior = select(
        "יום בסיס בשוק", "morning_prior", earlier + [None], lambda d: d or "ללא בסיס"
    )
    return current, prior


def morning_view(path, i, f, a, selection=None):
    if not local_access():
        return False
    b = m.base(path, i)
    saved = m.history(path, b)
    if not saved:
        st.caption("אין תצפית Terminal היסטורית שמורה לדוח זה")
        return False
    st.subheader("תמונת בוקר · שוק היסטורי")
    current, prior = selection if selection is not None else market_dates(i, saved)
    obj = saved[current]
    rows, events = m.overview(b, obj, saved.get(prior), None if f == "all" else f)
    if not all(m.bound_to(b, saved[d]) for d in (current, prior) if d):
        st.warning(UNVERIFIED)
        return False
    a["events"].extend(events)
    st.caption(
        f"שוק {current} · בסיס {prior or 'חסר'} · משיכה UTC {obj['at']} · לוח {obj.get('calendar', 'ישן')} · סל קבוע מדוח #{i}"
    )
    if (
        not prior
        or not m.adjacent(prior, current)
        or any(
            saved[d].get("calendar") != m.calendar()["version"]
            for d in (current, prior)
        )
    ):
        st.warning("אין זוג ימים עוקבים מאומת בלוח הנוכחי. התראות שוק יומיות חסומות.")
    elif obj.get("basis") != prior and any(v in m.LEGACY for v in b["ids"].values()):
        st.warning(
            "מחיר מניות ואג״ח · שני הימים לא נשלפו באותה שליפה. שינוי והתראת מחיר חסומים."
        )
    if not rows:
        st.info("אין ניירות בכמות שאינה אפס")
        return True
    complete = sum(not x["missing"] for x in rows.values())
    covered = sum(
        any(v is not None for v in x["values"].values()) for x in rows.values()
    )
    st.write(
        f"כיסוי נתון נוכחי {covered}/{len(rows)} · השוואה מלאה {complete}/{len(rows)} · {len(events)} ניירות בהתראה"
    )
    stocks = [x for x in rows.values() if x["kind"] == "equity"]
    if stocks:
        st.caption(
            f"כיסוי שינוי מחיר מניות {sum(x['price'] is not None for x in stocks)}/{len(stocks)} · חריגי השוואתיות מפורטים בטבלה"
        )
    if st.session_state.page == "alerts":
        return True
    if events:
        st.caption(
            "ספי שוק לפי " + str(events[0]["rules"]) + " · כל ההתראות במרכז ההתראות"
        )
    sort = select("מיון לפי שינוי", "morning_sort", list(METRICS), METRICS.get)
    scope = st.radio("כיסוי השוואה", ["הכול", "מלא", "חסר"], horizontal=True)
    shown = [
        k
        for k, x in rows.items()
        if scope == "הכול" or bool(x["missing"]) == (scope == "חסר")
    ]
    shown.sort(
        key=lambda k: (
            rows[k][sort] is None,
            rows[k][sort].copy_negate() if rows[k][sort] is not None else 0,
            k,
        )
    )
    flagged = {ev["security"] for ev in events}
    for col, side, title in zip(
        st.columns(2), (1, -1), ("עליות", "ירידות"), strict=True
    ):
        ids = [
            k
            for k in (shown if side == 1 else reversed(shown))
            if rows[k][sort] is not None and rows[k][sort] * side > 0
        ][: b["config"]["count"]]
        col.caption(title + " · " + METRICS[sort])
        for k in ids:
            col.text(f"{rows[k]['name']} ({k})  {display(rows[k][sort])}")
    st.caption("שינוי מחיר בסל קבוע אינו תשואה כוללת או תשואת הקרן. אין הסקת עסקאות.")
    if not shown:
        st.info("אין תוצאות לסינון")
        return True
    st.dataframe(
        [
            {
                "נייר": k,
                "שם": rows[k]["name"],
                "התראה": "כן" if k in flagged else "—",
                **{label: display(rows[k][key]) for key, label in METRICS.items()},
                "כיסוי": " · ".join(rows[k]["missing"]) or "מלא",
            }
            for k in shown
        ],
        hide_index=True,
    )
    k = select(
        "פירוט נייר",
        "morning_detail",
        shown,
        lambda sid: f"{sid} · {rows[sid]['name']}",
    )
    st.write(
        "קרנות ומשקלים באחוזים",
        {fund: display(weight) for fund, weight in rows[k]["funds"].items()},
    )
    if k in b["ids"]:
        st.dataframe(
            [
                {
                    "שדה מקור": field,
                    "נוכחי": value,
                    # A stored close belongs to another capture. Not comparable.
                    "בסיס": saved[prior]["rows"][k][j]
                    if prior
                    and j < len(saved[prior]["rows"][k])
                    and not (b["ids"][k] in m.LEGACY and field in m.CLOSES)
                    else None,
                }
                for j, (field, value) in enumerate(
                    zip(m.FIELDS[b["ids"][k]], obj["rows"][k])
                )
            ],
            hide_index=True,
        )
    return True
