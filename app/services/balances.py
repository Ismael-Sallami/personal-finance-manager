"""«My money»: all the money grouped, and the monthly confirmation of balances.

  - overview(): banks, savings, investments and cash, with the date of each figure.
  - to_confirm(): what no bank can read (savings, cash and the total of each investment
    platform); asked on day 1 or with /update.

Only ONE total is asked per platform, the one its app shows (cash included). The difference
with the estimate is stored as a factor (portfolio.set_total) without touching the positions:
the daily estimate keeps working from that total.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.format import money
from app.models import BankAccount, BankLink
from app.services import portfolio
from app.services.aggregation import INVESTMENT_KIND

ZERO = Decimal("0")


@dataclass
class Balance:
    key: str                   # "c<id>" (account) | "p<platform>"
    name: str
    group: str                 # banks | savings | investments | cash
    value: Decimal
    date: date | None          # bank: last reading; the rest: last confirmation
    automatic: bool            # read from the bank; nothing to confirm
    cash: Decimal | None = None  # platform: uninvested part, when the bank reads it


GROUPS = (("banks", "🏦 Banks"), ("savings", "🐷 Savings"),
          ("investments", "📈 Investments"), ("cash", "💶 Cash"))
_GROUP_OF_KIND = {"savings": "savings", "cash": "cash"}


def _key(name: str) -> str:
    return portfolio._norm(name).replace(" ", "")


def balances(db: Session) -> list[Balance]:
    linked = set(db.scalars(select(BankLink.bank_account_id)).all())
    parts = portfolio.investment_values(db)
    platforms = {_key(p["platform"]) for p in parts}
    cash: dict[str, Decimal] = {}
    read: set[str] = set()
    out, capital = [], {}
    for a in db.scalars(select(BankAccount).order_by(BankAccount.balance.desc())).all():
        k = _key(a.name)
        if a.kind == INVESTMENT_KIND:
            capital[k] = a
        elif a.kind not in _GROUP_OF_KIND and k in platforms:
            cash[k] = cash.get(k, ZERO) + Decimal(a.balance or 0)
            if a.id in linked:
                read.add(k)
        else:
            out.append(Balance(f"c{a.id}", a.name, _GROUP_OF_KIND.get(a.kind, "banks"),
                               Decimal(a.balance or 0),
                               a.updated_at.date() if a.updated_at else None, a.id in linked))
    for p in parts:
        k = _key(p["platform"])
        day = p.get("confirmed")
        if p["mode"] == "capital" and k in capital and capital[k].updated_at:
            day = capital[k].updated_at.date()
        out.append(Balance(f"p{k}"[:30], p["platform"], "investments",
                           p["value"] + cash.get(k, ZERO), day, False,
                           cash[k] if k in read else None))
    return out


def to_confirm(db: Session) -> list[Balance]:
    order = [g for g, _ in GROUPS]
    return sorted((b for b in balances(db) if not b.automatic),
                  key=lambda b: (order.index(b.group), b.key))


def confirm(db: Session, key: str, amount: Decimal) -> Balance:
    """Set today's real balance. ValueError when it cannot be done."""
    b = next((x for x in to_confirm(db) if x.key == key), None)
    if b is None:
        raise ValueError("That account no longer exists.")
    if not amount.is_finite() or amount < 0 or amount >= Decimal("1e9"):
        raise ValueError("That amount is not valid.")
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if key.startswith("c"):
        acc = db.get(BankAccount, int(key[1:]))
        acc.balance, acc.updated_at = amount, now
    else:
        part = next(p for p in portfolio.investment_values(db) if p["platform"] == b.name)
        invested = amount - (b.value - part["value"])  # the total of the app includes the cash
        if invested < 0:
            raise ValueError("That total is lower than the uninvested cash you have there.")
        if part["mode"] == "capital":
            from app.services.bank_sync import investment_account
            acc = investment_account(db, b.name)
            acc.balance, acc.updated_at = invested, now
        else:
            portfolio.set_total(db, b.name, invested, date.today())
    db.commit()
    from app.services.aggregation import snapshot_today
    snapshot_today(db)
    return next(x for x in to_confirm(db) if x.key == key)


def overview(db: Session, today: date | None = None) -> dict:
    """Data of the screen. Amounts as text (exact Decimal); no IBAN."""
    today = today or date.today()
    everything = balances(db)
    groups = []
    for g, title in GROUPS:
        rows = sorted((b for b in everything if b.group == g), key=lambda b: b.value, reverse=True)
        if not rows:
            continue
        groups.append({
            "key": g, "title": title, "total": str(sum((b.value for b in rows), ZERO)),
            "rows": [{"key": b.key, "automatic": b.automatic,
                      "name": b.name, "value": str(b.value), "status": _status(b, today),
                      "note": _note(b, today), "detail": breakdown(b)} for b in rows]})
    return {"total": str(sum((b.value for b in everything), ZERO)), "groups": groups,
            "symbol": settings.currency_symbol}


def month(db: Session, today: date | None = None) -> dict:
    """The current month for the screen: totals and the five biggest categories."""
    from app.services.aggregation import (
        expense_categories_in_range,
        invested_in_period,
        period_totals,
    )
    from app.templating import MONTHS
    today = today or date.today()
    y, m = today.year, today.month
    spent, income = period_totals(db, y, m)
    cats = [(c, v) for c, v in expense_categories_in_range(db, y, m, y, m) if v > 0]
    top = [{"name": c, "value": v} for c, v in cats[:5]]
    if len(cats) > 5:
        top.append({"name": "The rest", "value": round(sum(v for _, v in cats[5:]), 2)})
    return {"name": MONTHS[m], "income": round(income, 2), "expenses": round(spent, 2),
            "saved": round(income - spent, 2), "invested": round(invested_in_period(db, y, m), 2),
            "categories": top}


def breakdown(b: Balance) -> str | None:
    if b.cash is None:
        return None
    return f"{money(b.value - b.cash)} invested · {money(b.cash)} in cash"


def _note(b: Balance, today: date) -> str | None:
    """Only what is worth knowing: old or unconfirmed figures. None when it is up to date."""
    if b.automatic:
        return (f"⚠ not read since {b.date:%d/%m}"
                if b.date and (today - b.date).days > 2 else None)
    if b.date and (today - b.date).days <= 35:
        return None
    return f"estimate, confirmed on {b.date:%d/%m}" if b.date else "not confirmed"


def _status(b: Balance, today: date) -> str:
    day = f"{b.date:%d/%m}" if b.date else None
    if b.automatic:
        return f"Read from the bank on {day}" if day else "Read from the bank"
    if b.date and (today - b.date).days <= 1:
        return f"Confirmed on {day}"
    if b.group == "cash":
        return f"Recorded on {day}" if day else "Not confirmed"
    return f"Estimate · confirmed on {day}" if day else "Estimate · not confirmed"
