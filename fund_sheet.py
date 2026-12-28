"""One fund on one page, for reading and showing. Same figures as the fund page."""

import findings_ui as fu
import fund_limits
import fund_view
from desk import e, html, ltr


def big(title, value):
    return f'<div class="alloc"><span>{e(title)}</span><b>{value}</b></div>'


def render(path, records):
    ctx, fund = fund_view.choose(path, records)
    data = fund_view.facts(ctx, fund)
    html('<i class="fx-a"></i>')
    now = fu.exposure(ctx, [fund])
    cards = [
        big(
            "שווי נכסים (מ׳ ₪)",
            fund_view.missing()
            if data["nav"] is None
            else ltr(format(data["nav"] / 1_000_000, ",.2f")),
        )
    ]
    cards += [
        big(f"חשיפה ל{title}", fund_view.percent(now[code]))
        for code, title in fund_limits.KINDS
    ]
    drawn = [
        (r["name"], r["weight"])
        for r in data["rows"]
        if r["weight"] is not None and r["weight"] > 0
    ][: fund_view.TOP]
    companies = fund_view.top_companies(ctx)
    debt = f"<h5>חברות · חוב קונצרני</h5>{companies}" if companies else ""
    html(
        f'<div class="fx sheet"><h3>{e(fu.label(ctx, fund))}</h3>'
        f"<p class='muted'>קרן {ltr(fund)} · נתונים ליום {ltr(data['day'] or 'חסר')} · "
        f"{ltr(str(len(data['rows'])))} ניירות</p>"
        f'<div class="alloc-row">{"".join(cards)}</div>'
        f"<h5>אחזקות לפי סוג נייר</h5>{fu.cards_block(ctx)}"
        f"<h5>{fund_view.TOP} האחזקות הגדולות · % מהקרן</h5>"
        f'<div class="bars">{fund_view.bars(drawn)}</div>'
        f"{debt}"
        "<p class='muted'>לפי קובץ הבנק בלבד.</p>"
        "</div>"
    )
