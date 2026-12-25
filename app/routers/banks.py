"""Bank accounts, savings and cash.

Add as many accounts as you want with their balance; the page shows the total
and the breakdown. Together with the investments they make up net worth, so
every balance change writes today's snapshot for the evolution chart.
"""
from datetime import datetime, timezone
from decimal import Decimal

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import require_user
from app.db import get_session
from app.models import BankAccount, User
from app.security import get_csrf_token, validate_csrf
from app.services.aggregation import INVESTMENT_KIND, snapshot_today
from app.services.amounts import read_amount
from app.templating import templates

router = APIRouter(prefix="/banks")

KINDS = ["account", "savings", "cash", "investment"]


ERROR = "/banks?error=amount"


def _num(raw) -> Decimal | None:
    """Amount from a form; empty is 0 and None when it is not understood."""
    return read_amount(raw) if (raw or "").strip() else Decimal("0")


@router.get("")
def index(
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_session),
):
    accounts = db.scalars(select(BankAccount).order_by(BankAccount.balance.desc())).all()
    banks = [a for a in accounts if a.kind != INVESTMENT_KIND]  # investing is not a balance
    total = sum((a.balance for a in banks), Decimal("0"))
    return templates.TemplateResponse(
        "banks.html",
        {
            "request": request, "user": user, "active": "banks",
            "csrf_token": get_csrf_token(request),
            "accounts": accounts, "total": total, "kinds": KINDS,
            "n_banks": len(banks),
        },
    )


@router.post("/add")
def add(
    request: Request,
    name: str = Form(...),
    kind: str = Form("account"),
    balance: str = Form("0"),
    csrf_token: str = Form(...),
    user: User = Depends(require_user),
    db: Session = Depends(get_session),
):
    if validate_csrf(request, csrf_token) and name.strip():
        if _num(balance) is None:
            return RedirectResponse(ERROR, status_code=303)
        db.add(BankAccount(
            name=name.strip(),
            kind=(kind if kind in KINDS else "account"),
            balance=_num(balance),
        ))
        db.commit()
        snapshot_today(db)
    return RedirectResponse("/banks", status_code=303)


@router.post("/{account_id}/edit")
def edit(
    account_id: int,
    request: Request,
    name: str = Form(...),
    kind: str = Form("account"),
    balance: str = Form("0"),
    csrf_token: str = Form(...),
    user: User = Depends(require_user),
    db: Session = Depends(get_session),
):
    if validate_csrf(request, csrf_token):
        if _num(balance) is None:
            return RedirectResponse(ERROR, status_code=303)
        account = db.get(BankAccount, account_id)
        if account:
            account.name = name.strip() or account.name
            account.kind = kind if kind in KINDS else account.kind
            account.balance = _num(balance)
            account.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
            db.commit()
            snapshot_today(db)
    return RedirectResponse("/banks", status_code=303)


@router.post("/{account_id}/delete")
def delete(
    account_id: int,
    request: Request,
    csrf_token: str = Form(...),
    user: User = Depends(require_user),
    db: Session = Depends(get_session),
):
    if validate_csrf(request, csrf_token):
        account = db.get(BankAccount, account_id)
        if account:
            db.delete(account)
            db.commit()
            snapshot_today(db)
    return RedirectResponse("/banks", status_code=303)
