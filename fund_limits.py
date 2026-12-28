"""Min and max exposure per fund, as the manager types them, against the bank's figures.

Stored in the report database itself, so they sit in the folder `uat_paths.location`
already approved and go into its backup. An empty side means "no limit there".
"""

from contextlib import closing
from decimal import Decimal as D
from decimal import InvalidOperation

import imports

# The bank's reported exposure rows, the same codes the fund card shows.
KINDS = (("319", "מניות"), ("326", "אג״ח"), ("320", "מט״ח"))
TABLE = (
    "CREATE TABLE IF NOT EXISTS fund_limits("
    "fund TEXT, code TEXT, low TEXT, high TEXT, PRIMARY KEY(fund,code))"
)


def load(path):
    """{(fund, code): (low or None, high or None)}."""
    with closing(imports.connect(path)) as db:
        db.execute(TABLE)
        rows = db.execute("SELECT fund,code,low,high FROM fund_limits").fetchall()
    return {
        (fund, code): tuple(None if x is None else D(x) for x in (low, high))
        for fund, code, low, high in rows
    }


def parse(text):
    """A percent as typed: '', '47', '47%', '-13.5'. ValueError on anything else."""
    text = str(text or "").strip().removesuffix("%").strip().replace("−", "-")
    if not text:
        return None
    try:
        value = D(text)
    except InvalidOperation:
        raise ValueError("number") from None
    if not value.is_finite():
        raise ValueError("number")
    return value


def save(path, fund, typed):
    """typed: {code: (low text, high text)}. All or nothing."""
    rows = []
    for code, sides in typed.items():
        low, high = (parse(x) for x in sides)
        if low is not None and high is not None and low > high:
            raise ValueError("order")
        rows.append((code, low, high))
    with closing(imports.connect(path)) as db, db:
        db.execute(TABLE)
        for code, low, high in rows:
            db.execute("DELETE FROM fund_limits WHERE fund=? AND code=?", (fund, code))
            if low is not None or high is not None:
                db.execute(
                    "INSERT INTO fund_limits VALUES(?,?,?,?)",
                    (fund, code, *(None if x is None else str(x) for x in (low, high))),
                )


def check(actual, limit):
    """('breach', points outside) | ('ok', None) | ('unknown', None) | ('none', None).

    Sitting exactly on a limit is not a breach. A missing exposure is never "ok".
    """
    if not limit or limit == (None, None):
        return "none", None
    if actual is None:
        return "unknown", None
    low, high = limit
    if high is not None and actual > high:
        return "breach", actual - high
    if low is not None and actual < low:
        return "breach", actual - low
    return "ok", None
