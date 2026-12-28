"""Independent public-universe scenario. No holdings or market connector inputs."""

import json
import os
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from html import escape
from pathlib import Path
from tempfile import NamedTemporaryFile

import streamlit as st

from desk_storage import guard_uat

# Illustrative levels only. These names are never retrieval identifiers.
UNIVERSE = (
    ("ארה״ב", "S&P 500", "6000"),
    ("ארה״ב", "Nasdaq 100", "21000"),
    ("ארה״ב", "Dow Jones", "44000"),
    ("אסיה", "Hang Seng", "19000"),
    ("אסיה", "Nikkei 225", "39000"),
    ("אסיה", "Shanghai Composite", "3200"),
    ("אסיה", "KOSPI", "2500"),
    ("אירופה", "DAX", "19500"),
    ("אירופה", "Euro Stoxx 50", "4900"),
    ("מט״ח", "USD/ILS", "3.50"),
    ("מט״ח", "EUR/ILS", "3.85"),
    ("מט״ח", "EUR/USD", "1.10"),
    ("תשואה", "US Treasury 10Y", "4.20"),
    ("תשואה", "US Treasury 2Y", "4.05"),
    ("סחורות", "Brent USD/bbl", "75"),
    ("סחורות", "Gold USD/oz", "2600"),
    ("תנודתיות", "VIX", "18"),
)


def _scenario(d):
    rows = []
    with localcontext() as ctx:
        ctx.prec = 36
        ctx.rounding = ROUND_HALF_EVEN
        for i, (group, name, start) in enumerate(UNIVERSE):
            rate = group == "תשואה"
            ref = Decimal(start)
            step = Decimal((d.toordinal() + 5 * i) % 13 - 6)
            quote = ref + step * (Decimal(".01") if rate else ref / 1000)
            value = quote.quantize(Decimal(".0001" if group == "מט״ח" else ".01"))
            delta = (value - ref) * 100
            if not rate:
                delta /= ref
            rows.append(
                {
                    "group": group,
                    "name": name,
                    "reference": start,
                    "value": str(value),
                    "change": str(delta.quantize(Decimal(".01"))),
                    "unit": "bp" if rate else "%",
                    "indication": f"{-step / 20:+.2f}%" if i < 3 else None,
                }
            )
    return {
        "source": "UAT synthetic v1",
        "asof": f"{d.isoformat()}T12:00:00+00:00",
        "rows": rows,
    }


def snapshot(home, day, save=False):
    if os.getenv("DESK_ENV", "").strip().upper() != "UAT":
        raise ValueError("UAT only")
    root = Path(home).resolve()
    guard_uat(root)
    d = date.fromisoformat(str(day))
    result = _scenario(d)
    path = root / f"global-uat-v1-{d.isoformat()}.json"
    if path.is_symlink():
        raise ValueError("linked snapshot")
    if save and not path.exists():
        with NamedTemporaryFile(dir=root, delete=False) as stream:
            stream.write(json.dumps(result).encode())
        try:
            os.link(stream.name, path)
        except FileExistsError:
            pass
        finally:
            Path(stream.name).unlink()
    if path.exists():
        if not path.is_file() or path.stat().st_size > 32768:
            raise ValueError("snapshot size")
        stored = json.loads(path.read_bytes())
        if stored != result:
            raise ValueError("snapshot conflict")
        return stored
    return result


GROUPS = (
    ("ארה״ב", "ארה״ב · סגירה קודמת וטרום מסחר"),
    ("אסיה", "אסיה"),
    ("אירופה", "אירופה"),
    ("מט״ח", "מט״ח"),
    ("תשואה", "תשואות ממשלתיות ארה״ב"),
    ("סחורות", "סחורות"),
    ("תנודתיות", "תנודתיות"),
)
# Display-only provenance. Real-time, delayed or unknown is never guessed.
STATUS = "סינתטי · אינו נתון חי"


def cell(r):
    level = r["value"] + ("%" if r["unit"] == "bp" else "")
    change = Decimal(r["change"])
    tone = "up" if change > 0 else "down" if change < 0 else ""
    ch = f"{change:+.2f}{'bp' if r['unit'] == 'bp' else '%'}"
    extra = (
        f'<small>טרום מסחר <bdi dir="ltr">{r["indication"]}</bdi></small>'
        if r["indication"]
        else ""
    )
    return (
        f'<div class="r"><span><bdi dir="ltr">{escape(r["name"])}</bdi>{extra}</span>'
        f'<span><bdi dir="ltr"><b>{level}</b></bdi> '
        f'<bdi dir="ltr" class="{tone}">{ch}</bdi></span></div>'
    )


def render(home, day):
    if os.getenv("DESK_ENV", "").strip().upper() != "UAT":
        st.caption("שווקים בעולם · טרם אומת מקור למכשירי השוק הגלובלי")
        return
    try:
        data = snapshot(home, day)
    except (ValueError, OSError, RecursionError):
        st.warning("לא ניתן לאמת את תמונת השווקים השמורה")
        return
    rows = data["rows"]
    st.markdown(
        '<div class="note"><b>שווקים בעולם</b> · '
        f'<span class="chip">{STATUS}</span> · מקור {escape(data["source"])} · '
        f'תצפית <bdi dir="ltr">{escape(data["asof"][:16].replace("T", " "))} UTC</bdi> · '
        "מצב מסחר ורעננות: לא ידוע</div>",
        unsafe_allow_html=True,
    )
    blocks = "".join(
        f'<div class="g"><h5>{title}</h5>'
        + "".join(cell(r) for r in rows if r["group"] == group)
        + "</div>"
        for group, title in GROUPS
    )
    st.markdown(f'<div class="gm">{blocks}</div>', unsafe_allow_html=True)
    with st.expander("מקור, בסיס ורענון תמונת שוק"):
        st.caption(
            "ערכים סינתטיים דטרמיניסטיים בלבד, לצורך פיתוח וקבלה. בארה״ב מוצגים שינוי מול סגירה קודמת מדומה ואינדיקציית טרום מסחר מדומה. תשואות באחוזים ושינויים בנקודות בסיס. אין סימולציית לוח מסחר, סופי שבוע וחגים. אין להתייחס לערכים כנתוני שוק. מזהי הספק לא אומתו ולא נשלח אליו דבר."
        )
        st.caption(" · ".join(f"{r['name']} {r['reference']}" for r in rows))
        if st.button("רענון ושמירת תרחיש סינתטי", key="refresh_global_uat"):
            try:
                snapshot(home, day, save=True)
                st.info("התרחיש נשמר לפי תאריך הדוח. הרענון משחזר את אותם ערכים.")
            except (OSError, ValueError, RecursionError):
                st.warning("לא ניתן לשמור או לאמת את התרחיש")
