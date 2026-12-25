"""/month: how the month is going, in a card you can browse month by month.

callback_data `ms:<yyyymm>:<view>`; s=summary c=expenses i=income t=merchants
p=pace d=entries f=PDF.
"""
from __future__ import annotations

import html
from datetime import date

from app.format import money
from app.templating import MONTHS

TOP = 5


def _db():
    from app.services import bot
    return bot.SessionLocal()


def _today() -> date:
    from app.services import bot
    return bot._today()


def _shift(y: int, m: int, n: int) -> tuple[int, int]:
    o = y * 12 + m - 1 + n
    return o // 12, o % 12 + 1


def summary(y: int, m: int) -> str:
    from app.services import insights
    from app.services.aggregation import (
        expense_categories_in_range,
        invested_in_period,
        investment_note,
        period_totals,
    )
    from app.services.bot_banks import _icon
    today = _today()
    db = _db()
    try:
        spent, income = period_totals(db, y, m)
        invested = invested_in_period(db, y, m)
        cats = [c for c in expense_categories_in_range(db, y, m, y, m) if c[1]]
        pace = insights.pace(db, today) if (y, m) == (today.year, today.month) and spent else None
    finally:
        db.close()
    saved = income - spent
    lines = [f"📊 <b>{MONTHS[m]} {y}</b>", "",
             f"Came in: {money(income)}", f"Spent: {money(spent)}",
             f"{'🟢' if saved >= 0 else '🔴'} <b>Saved: {money(saved)}</b>"
             + investment_note(saved, invested)]
    if pace:
        average = ""
        if pace.average:
            average = f" (your average: {money(pace.average)}) " + (
                "🔴" if pace.projection > pace.average * 11 / 10 else "🟢")
        lines += ["", f"⏱ At this pace you will spend {money(pace.projection)}{average}"]
    if cats:
        lines += ["", "<b>Where it goes</b>"]
        lines += [f"{_icon(c)} {html.escape(c)}: {money(v)}" for c, v in cats[:TOP]]
        if len(cats) > TOP:
            lines.append(f"<i>and {len(cats) - TOP} more categories: "
                         f"{money(sum(v for _, v in cats[TOP:]))}</i>")
    return "\n".join(lines)


def _nav(y: int, m: int) -> list:
    today = _today()
    prev, nxt = _shift(y, m, -1), _shift(y, m, 1)
    row = [(f"◀ {MONTHS[prev[1]]}", f"ms:{prev[0]}{prev[1]:02d}:s")]
    if nxt <= (today.year, today.month):
        row.append((f"{MONTHS[nxt[1]]} ▶", f"ms:{nxt[0]}{nxt[1]:02d}:s"))
    return row


def keyboard(y: int, m: int) -> dict:
    from app.services.bot import _kb
    p, today = f"ms:{y}{m:02d}", _today()
    rows = [[("🧾 All expenses", f"{p}:c"), ("💶 Income", f"{p}:i")],
            [("📋 Entries", f"{p}:d"), ("🏪 Merchants", f"{p}:t")]]
    last = [("📄 PDF", f"{p}:f")]
    if (y, m) == (today.year, today.month):
        last.insert(0, ("⏱ Versus last month", f"{p}:p"))
    return _kb(rows + [last, _nav(y, m)])


def card(y: int, m: int) -> tuple[str, dict]:
    return summary(y, m), keyboard(y, m)


def view(data: str) -> tuple[str, dict]:
    """Text and keyboard of a view (all but the PDF), with a button to go back."""
    from app.services import bot
    from app.services import bot_banks as bb
    _, period, v = data.split(":")
    y, m = int(period[:4]), int(period[4:])
    back = {"text": f"◀ Back to {MONTHS[m]}", "callback_data": f"ms:{period}:s"}
    if v == "d":
        text, kb = bb.breakdown_menu(y, m)
        rows = list((kb or {}).get("inline_keyboard", []))
        return text, {"inline_keyboard": rows + [[back]]}
    texts = {"c": lambda: bot._expenses_txt(y, m), "i": lambda: bb.income_txt(y, m),
             "t": lambda: bb.merchants_txt(y, m), "p": bb.pace_txt}
    if v not in texts:
        return card(y, m)
    return texts[v](), {"inline_keyboard": [[back]]}
