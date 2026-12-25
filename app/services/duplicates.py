"""The same thing typed by hand and brought by the bank: ask, and keep only one.

Nothing is ever deleted without your answer. `pair_reviewed` stores what was answered.
"""
from __future__ import annotations

import html
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.format import money
from app.models import BankAccount, Transaction

DAYS = 3        # how long a charge may take to get its date at the bank
WINDOW = 45


def hand_note(moved: Decimal, amount: Decimal) -> str:
    """Mark of what was typed in the bot. When the cash did not move by the whole amount
    (there was not enough, or it was another month) it carries the cents that did:
    "telegram:250"."""
    return "telegram" if abs(moved) == amount else f"telegram:{int(abs(moved) * 100)}"


def is_by_hand(note: str | None) -> bool:
    return (note or "").split(":")[0] == "telegram"


def _moved(m: Transaction) -> Decimal:
    _, sep, cents = (m.note or "").partition(":")
    return Decimal(cents) / 100 if sep and cents.isdigit() else m.amount


def _alike(m: Transaction, b: Transaction) -> bool:
    return (m.kind == b.kind and m.amount == b.amount
            and abs((m.date - b.date).days) <= DAYS)


def _base(origin: str, since: date):
    return select(Transaction).where(
        Transaction.origin == origin, Transaction.kind.in_(("expense", "income")),
        Transaction.amount > 0, Transaction.pair_reviewed.is_(False), Transaction.date >= since)


def detect(db: Session, today: date | None = None, only: int | None = None) -> list[tuple[int, int]]:
    """[(id by hand, id from the bank)]: same kind and amount, <= DAYS apart. Each bank entry
    is proposed once; first the one with your same category and closest in time."""
    since = (today or date.today()) - timedelta(days=WINDOW)
    by_hand = db.scalars(_base("manual", since).order_by(Transaction.date, Transaction.id)).all()
    if not by_hand:
        return []
    bank = db.scalars(_base("bank", since - timedelta(days=DAYS)).where(
        Transaction.amount.in_({m.amount for m in by_hand}))).all()
    used, pairs = set(), []
    for m in by_hand:
        candidates = [b for b in bank if b.id not in used and _alike(m, b)]
        if candidates:
            b = min(candidates, key=lambda x: (x.category != m.category,
                                               abs((x.date - m.date).days), x.id))
            used.add(b.id)
            pairs.append((m.id, b.id))
    return [p for p in pairs if only is None or p[0] == only]


def cash_total(db: Session) -> Decimal:
    return db.scalar(select(func.sum(BankAccount.balance)).where(
        BankAccount.kind == "cash")) or Decimal("0")


def record_in_cash(db: Session, tx: Transaction) -> tuple[BankAccount | None, Decimal]:
    """What is typed by hand leaves (or enters) your cash. Returns (account, what moved)."""
    from app.services.bank_sync import move_cash
    before = cash_total(db)
    wallet = move_cash(db, tx.amount if tx.kind == "income" else -tx.amount)
    moved = (Decimal(wallet.balance) - before) if wallet else Decimal("0")
    tx.note = hand_note(moved, tx.amount)
    return wallet, moved


def give_cash_back(db: Session, m: Transaction) -> Decimal:
    """Typing it moved your cash; if it was the bank's, undo that. Not when you confirmed
    how much you carry afterwards (that figure is already the good one)."""
    from app.services.bank_sync import move_cash
    wallets = db.scalars(select(BankAccount).where(BankAccount.kind == "cash")).all()
    created = m.created_at
    if (not is_by_hand(m.note) or len(wallets) != 1 or created is None
            or (wallets[0].updated_at and created <= wallets[0].updated_at)):
        return Decimal("0")
    delta = _moved(m) if m.kind == "expense" else -_moved(m)
    if delta:
        move_cash(db, delta)
    return delta


def resolve(db: Session, hand_id: int, bank_id: int, same: bool) -> str:
    m, b = db.get(Transaction, hand_id), db.get(Transaction, bank_id)
    if (m is None or b is None or m.origin != "manual" or b.origin != "bank"
            or m.pair_reviewed or b.pair_reviewed or not _alike(m, b)):
        return "👌 That was already settled."
    if not same:
        m.pair_reviewed = True
        db.commit()
        return "👍 They are different: both count. I will not ask again."
    from app.services.bank_sync import UNCATEGORIZED
    if m.category != UNCATEGORIZED:  # the category you chose wins
        b.category, b.review = m.category, False
    b.pair_reviewed = True
    returned = give_cash_back(db, m)
    text = f"✅ It was the same: {html.escape(b.category)}, {money(b.amount)}. It counts once."
    if returned > 0:
        text += f"\n💶 I put {money(returned)} back in your cash."
    db.delete(m)
    db.commit()
    return text


def card(db: Session, pair: tuple[int, int], header: str = "", count: int = 1) -> tuple[str, dict]:
    from app.services.bot import _kb
    m, b = db.get(Transaction, pair[0]), db.get(Transaction, pair[1])
    sign = "−" if m.kind == "expense" else "+"
    text = (header + "👯 <b>Is it the same one?</b>" + (f"  ({count})" if count > 1 else "") + "\n\n"
            f"✍️ By hand · {m.date:%d/%m}: <b>{sign}{money(m.amount)}</b> {html.escape(m.category)}\n"
            f"🏦 {html.escape(b.account or 'Bank')} · {b.date:%d/%m}: <b>{sign}{money(b.amount)}</b> "
            f"{html.escape((b.merchant or b.category)[:30])}\n\n"
            "If it is the same, I keep the one from the bank and it does not count twice.")
    return text, _kb([[("✅ Yes, the same", f"dp:y:{m.id}:{b.id}")],
                      [("❌ No, two different ones", f"dp:n:{m.id}:{b.id}")]])
