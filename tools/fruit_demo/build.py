"""Invented daily holdings files for six fruit funds.

The tests build ten of them. The nine of demo/showcase (1.12 to 11.12) are the ones
in the repository and the ones the demo loads.

Every fund, company, number and price is made up. Holdings tab only, in the shape of
the bank's file. Prices are in agorot per unit.

    .\\.venv\\Scripts\\python.exe -B tools\\fruit_demo\\build.py --showcase
"""

import random
import sys
from decimal import ROUND_HALF_UP
from decimal import Decimal as D
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT)]
from ingestion.dictionary import LABELS

BANK_HEADERS = [
    "מספר קרן", "שם קרן", "שם נכס", "מזהה נכס", "מספר נייר", "מזהה סוג מספר", "כמות",
    "שווי שקלים", "שער", "שווי במטבע", "אחוז מקרן", "כמות השאלה", "סוג מחיר", "מקום מסחר",
    "שוק מסחר", "מטבע", "שער מטבע", "כמות פדיון אגח", "ריבית שנצברה", "סימבול טיקר",
    "התחייבות לאחזקה 50 אחוז לפחות", "דרגת איגרת", "חברה מדרגת", "בנק פיקדון",
    "תאריך דוח לקרן", "מספר רשומה סודר", "רשומות בקובץ", "מספר מנהל אצל רשם",
]  # fmt: skip

OUT = ROOT / "demo" / "fruit"
DAYS = [f"2026-12-{d}" for d in (11, 14, 15, 16, 17, 18, 21, 22, 23, 24)]
LAST = len(DAYS) - 1
SHOWCASE = ROOT / "demo" / "showcase"
# One day more than is written: the planned moves and trades are counted by position.
SHOWCASE_DAYS = ["2026-11-30"] + [
    f"2026-12-{d:02}" for d in (1, 2, 3, 4, 7, 8, 9, 10, 11)
]

# number: (name, NAV target in ILS)
FUNDS = {
    "09999901": ("קרן פלאפל מניות", 120_000_000),
    "09999902": ("קרן חצי בננה חצי משמש", 80_000_000),
    "09999903": ("קרן רק אננס", 200_000_000),
    "09999904": ("קרן קיווי", 150_000_000),
    "09999905": ("קרן אבטיח וקצת ענבים", 100_000_000),
    "09999906": ("קרן טיפה ענבים הרבה תותים", 90_000_000),
}

# security number: (asset code, name, first price)
SECURITIES = {
    "9100001": ("001", "מנגו נדלן", 2400),
    "9100002": ("001", "נענע אנרגיה", 1850),
    "9100003": ("001", "תפוז תקשורת", 960),
    "9100004": ("001", "רימון מזון", 3100),
    "9100005": ("001", "שסק טכנולוגיות", 5200),
    "9100006": ("001", "אפרסק ביטוח", 1420),
    "9100007": ("001", "דובדבן בנקאות", 2750),
    "9200001": ("010", "מנגו נדלן אגח א", 104),
    "9200002": ("010", "מנגו נדלן אגח ב", 98),
    "9200003": ("010", "נענע אנרגיה אגח ג", 112),
    "9200004": ("010", "תפוז תקשורת אגח ד", 101),
    "9200005": ("010", "רימון מזון אגח א", 107),
    "9200006": ("010", "רימון מזון אגח ב", 95),
    "9200007": ("010", "אפרסק ביטוח אגח ה", 116),
    "9200008": ("010", "ליצ׳י תחבורה אגח א", 100),
    "9300001": ("012", "ממשלתית שקלית 0930", 99),
    "9300002": ("012", "ממשלתית שקלית 0535", 93),
    "9300003": ("012", "ממשלתית צמודה 0732", 108),
    "9300004": ("012", "מקמ 1217", 97),
    "9400001": ("051", "סל תל אביב מאה", 1980),
    "9400002": ("051", "סל תל בונד", 410),
}

# percent of NAV held on the first day; the rest is cash
TARGETS = {
    "09999901": {
        "9100001": 12, "9100002": 14, "9100003": 10, "9100004": 13, "9100005": 9,
        "9100006": 11, "9100007": 12, "9400001": 10,
    },
    "09999902": {
        "9100001": 9, "9100002": 8, "9100004": 10, "9100007": 11, "9400001": 7,
        "9200001": 10, "9200004": 9, "9200005": 10, "9300001": 12, "9300003": 9,
    },
    "09999903": {"9300001": 30, "9300002": 22, "9300003": 25, "9300004": 18},
    "09999904": {
        "9200001": 12, "9200002": 10, "9200003": 12, "9200004": 8, "9200005": 13,
        "9200006": 9, "9200007": 11, "9400002": 7,
    },
    "09999905": {
        "9200001": 8, "9200002": 7, "9200003": 9, "9200007": 10, "9300001": 22,
        "9300002": 15, "9300003": 17, "9100002": 4, "9100007": 3,
    },
    "09999906": {
        "9100002": 3, "9100005": 2, "9200001": 14, "9200003": 16, "9200006": 13,
        "9200007": 12, "9400001": 9, "9400002": 15, "9300004": 9,
    },
}  # fmt: skip

# Planned price moves: (security, day index): percent
MOVES = {
    ("9200006", 4): "-1.6",
    ("9100003", 6): "-4.2",
    ("9200003", 7): "1.3",
    ("9200001", LAST): "-3.1",
    ("9200002", LAST): "-2.4",
    ("9100001", LAST): "-6.5",
    ("9100002", LAST): "4.8",
}

# Planned trades: day index, fund, security, factor on the quantity held
# (0 sells all; a security not held yet is bought at that percent of the fund)
TRADES = [
    (3, "09999904", "9200005", "1.15"),
    (5, "09999905", "9300001", "0.90"),
    (8, "09999901", "9100007", "1.001"),  # too small to be a finding
    (LAST, "09999901", "9100005", "0"),
    (LAST, "09999906", "9100005", "0"),
    (LAST, "09999904", "9200008", "buy 6"),
    (LAST, "09999902", "9200008", "buy 4"),
    (LAST, "09999904", "9200005", "1.20"),
    (LAST, "09999905", "9200001", "0.60"),
]

ACCOUNTING = D("-0.0005")  # accrued management fee, share of the first NAV


def money(x):
    return x.quantize(D("0.01"), ROUND_HALF_UP)


def six(x):
    return str(x.quantize(D("0.000001"), ROUND_HALF_UP))


def prices():
    """One price per security per day: a small seeded walk, plus the planned moves."""
    walk = random.Random(20261224)
    out = {}
    for sid, (code, _, first) in SECURITIES.items():
        series = [D(first)]
        limit = {"001": 180, "051": 90, "010": 45, "012": 20}[code]
        for i in range(1, len(DAYS)):
            pct = MOVES.get((sid, i))
            pct = D(pct) if pct else D(walk.randint(-limit, limit)) / 100
            step = D("0.001") if first < 200 else D("0.1")
            series.append((series[-1] * (1 + pct / 100)).quantize(step))
        out[sid] = series
    return out


def quantities(price):
    """Holdings and cash per fund per day. Trades are paid from cash."""
    held, cash = {}, {}
    for fund, targets in TARGETS.items():
        nav = D(FUNDS[fund][1])
        book = {
            sid: (nav * pct / 100 * 100 / price[sid][0]).to_integral_value()
            for sid, pct in targets.items()
        }
        spare = nav - sum(q * price[s][0] / 100 for s, q in book.items())
        held[fund], cash[fund] = [dict(book)], [spare]
        for i in range(1, len(DAYS)):
            for day, who, sid, action in TRADES:
                if day != i or who != fund:
                    continue
                before = book.get(sid, D(0))
                if action.startswith("buy"):
                    value = nav * D(action.split()[1]) / 100
                    after = (value * 100 / price[sid][i]).to_integral_value()
                else:
                    after = (before * D(action)).to_integral_value()
                spare -= (after - before) * price[sid][i] / 100
                book.pop(sid, None)
                if after:
                    book[sid] = after
            held[fund].append(dict(book))
            cash[fund].append(spare)
    return held, cash


def rows(i, price, held, cash, days=DAYS):
    out = []
    for fund, (name, target) in FUNDS.items():
        fee = money(D(target) * ACCOUNTING)
        values = {s: money(q * price[s][i] / 100) for s, q in held[fund][i].items()}
        spare = money(cash[fund][i])
        nav = sum(values.values()) + spare + fee

        def row(fund=fund, name=name, **cells):
            out.append({"A": fund, "B": name, "Y": days[i], **cells})

        for sid, amount in values.items():
            code, title, _ = SECURITIES[sid]
            row(
                C=title, D=code, E=sid, F="001", G=str(held[fund][i][sid]),
                H=str(amount), I=str(price[sid][i]), J=str(amount),
                K=six(amount * 100 / nav), N="TASE", O="IL", P="01", Q="1", T=sid,
            )  # fmt: skip
        row(C=LABELS["100"], D="100", H=str(spare), K=six(spare * 100 / nav),
            P="01", X="בנק לדוגמה")  # fmt: skip
        row(C=LABELS["205"], D="205", H=str(fee), K=six(fee * 100 / nav), P="01")
        row(C=LABELS["300"], D="300", H=str(nav))
        for code, codes in (("319", ("001", "051")), ("326", ("010", "012"))):
            part = sum(v for s, v in values.items() if SECURITIES[s][0] in codes)
            row(C=LABELS[code], D=code, K=six(part * 100 / nav))
        row(C=LABELS["320"], D="320", K=six(D(0)))
    return out


def build(folder=OUT, days=DAYS, skip=0):
    price = prices()
    held, cash = quantities(price)
    folder.mkdir(parents=True, exist_ok=True)
    columns = [openpyxl.utils.get_column_letter(n) for n in range(1, 29)]
    for i, day in enumerate(days[skip:], skip):
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.title = "אחזקות"
        sheet.append(BANK_HEADERS)
        lines = rows(i, price, held, cash, days)
        for n, cells in enumerate(lines, 1):
            cells.update(Z=str(n), AA=str(len(lines)))
            sheet.append([cells.get(c) for c in columns])
        sheet.sheet_view.rightToLeft = True
        sheet.freeze_panes = "A2"
        for column in columns:
            sheet.column_dimensions[column].width = 14
        sheet.column_dimensions["B"].width = sheet.column_dimensions["C"].width = 28
        book.save(folder / f"holdings-{day}.xlsx")
    return folder


if __name__ == "__main__":
    if "--showcase" in sys.argv:
        print(build(SHOWCASE, SHOWCASE_DAYS, skip=1))
    else:
        print(build())
