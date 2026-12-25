"""Expenses and income: manual entry, text import, monthly and yearly views."""
from collections import defaultdict
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import delete as sql_delete
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth import require_user
from app.config import settings
from app.db import get_session
from app.models import BankAccount, Transaction, User
from app.security import get_csrf_token, validate_csrf
from app.services.aggregation import (
    INVESTMENT_CATEGORIES,
    consumption,
    invested_in_period,
    monthly_flow,
)
from app.services.amounts import read_amount
from app.services.duplicates import record_in_cash
from app.services.expenses_parse import parse_text
from app.templating import period, templates

router = APIRouter(prefix="/expenses")


def _parse_amount(raw: str) -> Decimal | None:
    """Accepts 1,234.56 / 1.234,56 / 1,234 / 1234.56 / 1234,56. None if it is not one."""
    value = read_amount(raw)
    return value.quantize(Decimal("0.01")) if value is not None else None


def _years(db: Session) -> list[int]:
    ys = db.scalars(select(Transaction.year).distinct().order_by(Transaction.year.desc())).all()
    return list(ys) or [date.today().year]


@router.get("")
def index(
    request: Request,
    year: int | None = None,
    month: int | None = None,
    user: User = Depends(require_user),
    db: Session = Depends(get_session),
):
    today = date.today()
    year, month = period(year, month)

    txs = db.scalars(
        select(Transaction)
        .where(Transaction.year == year, Transaction.month == month)
        .order_by(Transaction.date.desc(), Transaction.id.desc())
    ).all()

    by_cat = defaultdict(lambda: {"expense": Decimal("0"), "income": Decimal("0")})
    total_expense = total_income = total_invested = Decimal("0")
    for t in txs:
        if t.kind not in ("expense", "income"):  # transfers between own accounts
            continue
        if t.kind == "expense" and t.category.lower() in INVESTMENT_CATEGORIES:
            total_invested += t.amount  # investing is not spending
            continue
        by_cat[t.category][t.kind] += t.amount
        if t.kind == "expense":
            total_expense += t.amount
        else:
            total_income += t.amount

    def by_amount(kind):
        return sorted(((k, v[kind]) for k, v in by_cat.items() if v[kind]),
                      key=lambda x: x[1], reverse=True)
    is_current = (year, month) == (today.year, today.month)

    return templates.TemplateResponse(
        "expenses.html",
        {
            "request": request, "user": user, "active": "expenses",
            "csrf_token": get_csrf_token(request),
            "year": year, "month": month, "years": _years(db),
            "txs": txs,
            "total_expense": total_expense, "total_income": total_income,
            "balance": total_income - total_expense, "total_invested": total_invested,
            "expense_categories": by_amount("expense"), "income_categories": by_amount("income"),
            "n_internal": sum(t.kind not in ("expense", "income") for t in txs),
            "is_current_month": is_current, "bank_mode": settings.bank_sync_enabled,
            "has_cash": db.scalar(select(BankAccount.id).where(BankAccount.kind == "cash").limit(1)) is not None,
            "suggested_day": today if is_current else date(year, month, 1),
            "categories": db.scalars(select(Transaction.category).where(
                Transaction.kind.in_(("expense", "income"))).distinct()
                .order_by(Transaction.category)).all(),
        },
    )


@router.post("/add")
def add(
    request: Request,
    kind: str = Form(...),
    category: str = Form(...),
    amount: str = Form(...),
    year: int = Form(...),
    month: int = Form(...),
    day: int = Form(1),
    day_of: str = Form(""),
    cash: str = Form(""),
    note: str = Form(""),
    csrf_token: str = Form(...),
    user: User = Depends(require_user),
    db: Session = Depends(get_session),
):
    if not validate_csrf(request, csrf_token):
        return RedirectResponse(f"/expenses?year={year}&month={month}", status_code=303)
    value = _parse_amount(amount)
    if value is None:
        return RedirectResponse(f"/expenses?year={year}&month={month}&error=amount",
                                status_code=303)
    kind = "income" if kind == "income" else "expense"
    month = max(1, min(12, month))
    year = max(2000, min(2100, year))
    # `day` alone is capped at 28 so that any month accepts it; the page sends `day_of`.
    when = date(year, month, max(1, min(28, day)))
    if day_of:
        try:
            when = date.fromisoformat(day_of)
        except ValueError:
            return RedirectResponse(f"/expenses?year={year}&month={month}&error=amount",
                                    status_code=303)
    year, month = when.year, when.month
    tx = Transaction(
        date=when, year=year, month=month,
        category=category.strip() or "Uncategorised", kind=kind,
        amount=value, note=(note.strip() or None),
    )
    db.add(tx)
    if cash and (year, month) == (date.today().year, date.today().month):
        record_in_cash(db, tx)
    db.commit()
    return RedirectResponse(f"/expenses?year={year}&month={month}", status_code=303)


@router.post("/delete/{tx_id}")
def delete(
    tx_id: int,
    request: Request,
    year: int = Form(...),
    month: int = Form(...),
    csrf_token: str = Form(...),
    user: User = Depends(require_user),
    db: Session = Depends(get_session),
):
    if validate_csrf(request, csrf_token):
        tx = db.get(Transaction, tx_id)
        if tx:
            from app.services.bank_sync import remember_deleted
            from app.services.duplicates import give_cash_back
            if tx.external_id:
                remember_deleted(db, tx.external_id)
            elif tx.origin == "manual":
                give_cash_back(db, tx)
            db.delete(tx)
            db.commit()
    return RedirectResponse(f"/expenses?year={year}&month={month}", status_code=303)


@router.post("/import/preview")
def import_preview(
    request: Request,
    text: str = Form(...),
    year: int = Form(...),
    month: int = Form(0),
    csrf_token: str = Form(...),
    user: User = Depends(require_user),
    db: Session = Depends(get_session),
):
    if not validate_csrf(request, csrf_token):
        return RedirectResponse(f"/expenses?year={year}&month={month}", status_code=303)
    parsed = parse_text(text)
    month = parsed.month or month or date.today().month
    year = parsed.year or year
    return templates.TemplateResponse(
        "expenses_import_preview.html",
        {
            "request": request, "user": user, "active": "expenses",
            "csrf_token": get_csrf_token(request),
            "year": year, "month": month,
            "rows": parsed.items, "ignored": parsed.ignored,
        },
    )


@router.post("/import/save")
async def import_save(
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_session),
):
    form = await request.form()
    if not validate_csrf(request, form.get("csrf_token")):
        return RedirectResponse("/expenses", status_code=303)
    year = int(form.get("year") or date.today().year)
    month = max(1, min(12, int(form.get("month") or date.today().month)))
    mode = form.get("mode") or "append"
    n = int(form.get("n") or 0)

    # An unreadable amount is reported BEFORE deleting or saving anything.
    if any(form.get(f"include_{i}") and _parse_amount(form.get(f"amount_{i}")) is None
           for i in range(n)):
        return RedirectResponse(f"/expenses?year={year}&month={month}&error=amount",
                                status_code=303)

    # Replace mode: wipe the entries typed by hand in that month before inserting,
    # so re-importing a corrected list does not duplicate every row. Entries that
    # came from the bank are left alone (they would be duplicated again).
    if mode == "replace":
        db.execute(
            sql_delete(Transaction).where(
                Transaction.year == year, Transaction.month == month,
                Transaction.origin == "manual",
            )
        )

    saved = 0
    for i in range(n):
        if not form.get(f"include_{i}"):
            continue
        category = (form.get(f"category_{i}") or "").strip() or "Uncategorised"
        kind = "income" if form.get(f"kind_{i}") == "income" else "expense"
        amount = _parse_amount(form.get(f"amount_{i}"))
        db.add(Transaction(
            date=date(year, month, 1), year=year, month=month,
            category=category, kind=kind, amount=amount, note="imported",
        ))
        saved += 1
    db.commit()
    return RedirectResponse(f"/expenses?year={year}&month={month}", status_code=303)


@router.get("/yearly")
def yearly(
    request: Request,
    year: int | None = None,
    user: User = Depends(require_user),
    db: Session = Depends(get_session),
):
    year = year or date.today().year
    months_e, months_i = monthly_flow(db, year)

    cat_rows = db.execute(
        select(Transaction.category, func.sum(Transaction.amount))
        .where(Transaction.year == year, *consumption())
        .group_by(Transaction.category)
        .order_by(func.sum(Transaction.amount).desc())
    ).all()

    return templates.TemplateResponse(
        "expenses_yearly.html",
        {
            "request": request, "user": user, "active": "expenses",
            "csrf_token": get_csrf_token(request),
            "year": year, "years": _years(db),
            "months_expenses": months_e, "months_incomes": months_i,
            "total_expenses": round(sum(months_e), 2),
            "total_incomes": round(sum(months_i), 2),
            "balance": round(sum(months_i) - sum(months_e), 2),
            "total_invested": invested_in_period(db, year, None),
            "categories": [(c, s) for c, s in cat_rows if s],
        },
    )
