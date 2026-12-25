"""Classifies Trade Republic's internal cash movements on its own.

Over PSD2 the bank only gives amount, sign and date (never "Cash Dividend"), so the kind is
deduced; whatever is not clear is still asked in /pending:
  - small money in: interest on day 1, otherwise a dividend;
  - money out already recorded as a buy, or going back to another account of yours: not
    repeated;
  - other money out: a buy of the asset you have been buying (the last N are the same).
"""
from __future__ import annotations

import logging
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.format import money
from app.models import BankLink, InvestmentEvent
from app.services import portfolio

log = logging.getLogger("tr_auto")

BROKER = "traderepublic"
MAX_RETURN = Decimal("5")   # above this it may be a sale or a deposit of yours: ask
SAME_BUYS = 3               # buys in a row of the same asset to consider it learned
MARGIN = Decimal("5")       # what was recorded may carry a fee or an uninvested remainder
DAYS = 3                    # how long the other half of a transfer takes to show up


def usual_asset(db: Session) -> str | None:
    """Name of the asset of the latest buys, when they are all of the same one."""
    last = db.scalars(select(InvestmentEvent).where(
        InvestmentEvent.broker == BROKER, InvestmentEvent.kind == "buy")
        .order_by(InvestmentEvent.date.desc(), InvestmentEvent.id.desc()).limit(SAME_BUYS)).all()
    if len(last) < SAME_BUYS:
        return None
    ids = set()
    for e in last:
        inv = next((i for i in portfolio.positions(db, BROKER) if e.isin and i.isin == e.isin),
                   None) or (portfolio.resolve_asset(db, BROKER, e.name) if e.name else None)
        if inv is None:
            return None
        ids.add(inv.isin or inv.asset)
    return ids.pop() if len(ids) == 1 else None


def _recorded_buy(db: Session, ev: InvestmentEvent) -> InvestmentEvent | None:
    """A buy recorded by hand or by a contribution that corresponds to this money out."""
    used = set(db.scalars(select(InvestmentEvent.name).where(
        InvestmentEvent.broker == BROKER, InvestmentEvent.kind == "resolved",
        InvestmentEvent.name.like("buy:%"))).all())
    paid = abs(Decimal(ev.amount))
    for b in db.scalars(select(InvestmentEvent).where(
            InvestmentEvent.broker == BROKER, InvestmentEvent.kind == "buy",
            InvestmentEvent.origin.in_(("manual", "bank")),
            InvestmentEvent.date >= ev.date - timedelta(days=DAYS),
            InvestmentEvent.date <= ev.date + timedelta(days=DAYS))).all():
        if f"buy:{b.id}" not in used and abs(abs(Decimal(b.amount)) - paid) <= MARGIN:
            return b
    return None


def classify(db: Session, today: date | None = None) -> list[str]:
    """Settle what is clear. Returns one line per thing recorded."""
    today = today or date.today()
    if not db.scalar(select(BankLink.id).where(BankLink.bank == "Trade Republic")):
        return []
    done = []
    for ev in portfolio.pending_tr_moves(db):
        try:
            text = _one(db, ev, today)
        except Exception as exc:  # no price, etc.: it stays for /pending
            db.rollback()
            log.warning("tr_auto: %s", type(exc).__name__)
            continue
        if text:
            done.append(text)
    return done


def _one(db: Session, ev: InvestmentEvent, today: date) -> str | None:
    from app.services.bank_sync import has_mirror
    amount, day = Decimal(ev.amount), ev.date
    if has_mirror(db, "income" if amount > 0 else "expense", abs(amount), day,
                  "Trade Republic", "Trade Republic"):
        portfolio.classify_tr_move(db, ev.id, "ignored")
        return None
    if amount > 0:
        if amount >= MAX_RETURN:
            return None
        kind = "interest" if day.day == 1 else "dividend"
        portfolio.classify_tr_move(db, ev.id, kind)
        ev.origin = "bank"
        db.commit()
        return f"{'🏦 Interest' if kind == 'interest' else '💵 Dividend'} of {money(amount)}"

    bought = _recorded_buy(db, ev)
    if bought:
        ev.kind, ev.name, ev.amount = "resolved", f"buy:{bought.id}", Decimal("0")
        db.commit()
        return None
    # The contribution that paid for this buy: a single question about the same money.
    contrib = next((p for p in portfolio.pending_contributions(db) if p.broker == BROKER
                    and timedelta(0) <= day - p.date <= timedelta(days=7)
                    and Decimal(p.amount) + Decimal("0.01") >= -amount), None)
    if contrib is None and (today - day).days < DAYS:
        return None  # it could be a withdrawal that has not reached your bank yet
    asset = usual_asset(db)
    done = portfolio.assign_pending(db, ev.id, [(asset, None)]) if asset else None
    if contrib is not None:
        db.delete(contrib)
        db.commit()
    return f"🛒 Buy · {done[0]}" if done else None
