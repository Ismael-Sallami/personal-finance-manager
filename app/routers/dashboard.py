"""Home page: total, where the money is, the month and the charts."""
from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.auth import require_user
from app.db import get_session
from app.models import User
from app.security import get_csrf_token
from app.services.aggregation import build_dashboard
from app.services.balances import overview
from app.templating import period, templates

router = APIRouter()


@router.get("/")
def home(
    request: Request,
    year: int | None = None,
    month: int | None = None,
    user: User = Depends(require_user),
    db: Session = Depends(get_session),
):
    year, month = period(year, month)
    data = build_dashboard(db, year, month)
    cats, evo = data["charts"]["categories"], data["charts"]["net_worth"]
    return templates.TemplateResponse(
        "dashboard.html",
        {
            "request": request,
            "user": user,
            "active": "dashboard",
            "csrf_token": get_csrf_token(request),
            "money_overview": overview(db),
            "month_expenses": list(zip(cats["labels"], cats["data"]))[:8],
            "history": list(zip(evo["dates"], evo["data"])),
            **data,
        },
    )
