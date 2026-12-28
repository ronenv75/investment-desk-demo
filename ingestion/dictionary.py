"""Approved v0.2 codes only. Descriptions are not security identifiers."""

import re
from decimal import Decimal

LABELS = {
    "001": "מניות",
    "003": "יחידות השתתפות",
    "006": "כתבי אופציה",
    "009": "אג״ח – תת סוג פתוח",
    "010": "אג״ח קונצרניות",
    "012": "אג״ח ממשלתיות",
    "013": "מק״מ",
    "014": "אופציות Call בחו״ל",
    "015": "אופציות Put בחו״ל",
    "018": "קרן נאמנות – תת סוג פתוח",
    "043": "ETF בחו״ל",
    "051": "קרנות סל בישראל",
    "100": "פיקדון בבנק מסוים",
    "201": "התחייבויות למס הכנסה",
    "202": "התחייבויות בקשר עם אשראי לנכס",
    "203": "התחייבויות אחרות",
    "204": "הפרשות למס רווחי הון",
    "205": "הפרשה לתשלום שכר מנהל הקרן דמי ניהול קבו",
    "206": "הפרשה לתשלום שכר הנאמן",
    "207": "זקיפת הוצאות מכירה- ניירות ערך בארץ",
    "208": "זקיפת הוצאות מכירה- ניירות ערך חוץ",
    "209": "זקיפת הוצאות מכירה-נגזרים בארץ",
    "210": 'זקיפת הוצאות מכירה-נגזרים בחו"ל',
    "211": "התחייבויות בקשר לסליקת יחידות הקרן",
    "212": "ריבית לקבל",
    "213": "דיבידנד לקבל",
    "214": "הפרשה לתשלום שכר מנהל הקרן דמי ניהול משת",
    "215": "הפרשה לשכר כחלק יחסי מהרווח שצמח לקרן טכ",
    "217": 'סך התחייבויות בקשר לאג"ח בפדיון מלא או ח',
    "300": "שווי נקי של נכסי הקרן",
    "301": "מספר יחידות הקרן",
    "302": 'הפסד הון נצבר לצורכי מס ממימוש ני"ע ליום',
    "303": "בטוחות נדרשות בשל פעילות בנגזרים בארץ",
    "304": 'בטוחות נדרשות בשל פעילות בנגזרים בחו"ל',
    "305": "סך חודשי עמלות רכישה - ניירות ערך בארץ",
    "306": "סך חודשי עמלות מכירה - ניירות ערך בארץ",
    "307": "סך חודשי עמלות רכישה - ניירות ערך חוץ",
    "308": "סך חודשי עמלות מכירה - ניירות ערך חוץ",
    "309": "סך חודשי עמלות - נגזרים בארץ",
    "310": 'סך חודשי עמלות - נגזרים בחו"ל',
    "311": 'שווי עסקאות רכישת ני"ע/נגזרים במהלך החוד',
    "312": 'שווי עסקאות מכירת ני"ע/נגזרים במהלך החוד',
    "313": "מספר היחידות שהונפקו במהלך החודש",
    "314": "שווי היחידות שהונפקו במהלך החודש",
    "315": "מספר היחידות שנפדו במהלך החודש",
    "316": "שווי היחידות שנפדו במהלך החודש",
    "317": "מספר היחידות שהונפקו ביום המסחר האחרון",
    "318": "מספר היחידות שנפדו ביום המסחר האחרון",
    "319": "חשיפה למניות ביום המסחר האחרון",
    "320": 'חשיפה למט"ח ביום המסחר האחרון',
    "321": "סך חודשי עמלות - אחר",
    "322": "סך חודשי עמלות צ יחידות של קרנות  לרבות",
    "323": "סך חודשי עמלות - ששולמו לגופים קשורים למ",
    "324": "סך חודשי עמלות - ששולמו לגופים קשורים לנ",
    "325": 'מח"מ תיק האג"ח',
    "326": 'חשיפה חיובית לאג"ח ביום המסחר האחרון',
    "327": 'חשיפה שלילית לאג"ח ביום המסחר האחרון',
    "328": "סך חודשי הכנסות מהשאלות",
    "329": "סך חודשי דמי שאילה",
    "330": "הפסד הון תיאורטי נצבר ליום המסחר האחרון",
    "331": "דמי ניהול משתנים מיום הבסיס",
    "332": "חשיפה לסיכון אשראי - צד שלישי",
    "334": 'שווי אחזקה בני"ע חסומים',
    "335": "זכאות לדמי הצלחה בקרן גידור בנאמנות",
    "336": "תשלום בפועל עבור דמי הצלחה שבוצע בחודש ה",
    "337": "מס' יחידות שנפדו בקרן גידור בנאמנות ברמת",
    "401": "מספר יחידות רדומות",
    "402": "מחיר מכירה עבור קרן גידור בנאמנות",
    "403": "שינוי במספר היחידות עבור קרן גידור בנאמנ",
}
SECURITIES = frozenset(
    ["001", "003", "006", "009", "010", "012", "013", "014", "015", "018", "043", "051"]
)
ACCOUNT_CODES = frozenset(
    [
        "100",
        "201",
        "202",
        "203",
        "204",
        "205",
        "206",
        "207",
        "208",
        "209",
        "210",
        "211",
        "212",
        "213",
        "214",
        "215",
        "217",
    ]
)
PROVISIONAL = frozenset(["335", "336", "337", "402", "403"])
REPORT_CODES = frozenset(["300", "301", "319", "320", "325", "326", "327", "332"])
SECURITY = "Securities"
PENDING = "Unclassified"


def code_of(value):
    text = (value or "").strip()
    return text.zfill(3) if re.fullmatch("[0-9]{1,3}", text) else text


def uses_dictionary(records):
    return any(
        len((row.get("D") or "").strip()) == 3
        and (row.get("D") or "").strip().isascii()
        and (row.get("D") or "").strip().isdigit()
        or code_of(row.get("D")) in LABELS
        for _, row, _ in records
    )


def nav_status(difference, official):
    if not official or difference is None:
        return "blocked"
    scaled = abs(difference) * 100000
    return (
        "ok"
        if scaled <= abs(official)
        else "warning"
        if scaled <= abs(official) * 10
        else "blocked"
    )


def allocation(bank, controls):
    for group in ("holdings", "accounting"):
        for row in bank.get(group, {}).values():
            code = row["asset_code"]
            c = controls[row["Fund ID"]]
            bucket = c.setdefault("allocation", {}).setdefault(
                code, {"count": 0, "covered": 0, "weight": None, "amount": "0"}
            )
            bucket["count"] += 1
            amount = Decimal(row["Market Value in ILS"])
            bucket["amount"] = format(Decimal(bucket["amount"]) + amount, "f")
            k = row.get("Weight in Total Fund")
            if k is not None:
                bucket["covered"] += 1
                bucket["weight"] = format(
                    Decimal(bucket["weight"] or "0") + Decimal(k), "f"
                )
            nav = Decimal(c["nav"]) if c["nav"] is not None else None
            row["control_weight"] = format(amount * 100 / nav, "f") if nav else None
    for c in controls.values():
        nav = Decimal(c["nav"]) if c["nav"] is not None else None
        diff = Decimal(c["difference"]) if c["difference"] is not None else None
        c["nav_status"] = nav_status(diff, nav)
        c["blocked"] = c["nav_status"] == "blocked" or bool(c.get("pending"))
        c["gap_percent"] = (
            format(abs(diff) * 100 / abs(nav), "f")
            if nav and diff is not None
            else None
        )
        for b in c.get("allocation", {}).values():
            b["control"] = (
                format(Decimal(b["amount"]) * 100 / nav, "f") if nav else None
            )
