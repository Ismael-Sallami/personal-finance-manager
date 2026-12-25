"""Login and logout routes."""
from fastapi import APIRouter, BackgroundTasks, Depends, Form, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from app.auth import authenticate, current_user, login_user, logout_user
from app.config import settings
from app.db import get_session
from app.models import User
from app.security import (
    client_ip,
    get_csrf_token,
    login_limiter,
    validate_csrf,
)
from app.services import web_access
from app.templating import templates

router = APIRouter()


def _page(request: Request, db: Session, error: str | None = None, status: int = 200):
    return templates.TemplateResponse(
        "login.html",
        {"request": request, "csrf_token": get_csrf_token(request), "error": error,
         "with_code": settings.telegram_enabled, "with_password": web_access.password_allowed(db)},
        status_code=status, headers={"Cache-Control": "no-store"},
    )


def _refusal(request: Request, csrf_token: str, db: Session):
    if login_limiter.is_blocked(client_ip(request)):
        return _page(request, db, "Too many attempts. Wait a few minutes.", 429)
    if not validate_csrf(request, csrf_token):
        return _page(request, db, "Invalid security token. Try again.", 400)
    return None


@router.get("/login")
def login_form(request: Request, db: Session = Depends(get_session)):
    if current_user(request, db):
        return RedirectResponse("/", status_code=303)
    return _page(request, db)


def _enter(request: Request, db: Session, user: User, tasks: BackgroundTasks, code=None):
    login_limiter.reset(client_ip(request))
    login_user(request, user, db)
    tasks.add_task(web_access.notify_sign_in, request.headers.get("user-agent", ""), code)
    return RedirectResponse("/", status_code=303)


@router.post("/login")
def login_submit(
    request: Request,
    tasks: BackgroundTasks,
    email: str = Form(...),
    password: str = Form(...),
    csrf_token: str = Form(...),
    db: Session = Depends(get_session),
):
    if (r := _refusal(request, csrf_token, db)) is not None:
        return r
    if not web_access.password_allowed(db):
        return _page(request, db, "The password is turned off. Sign in with a code.", 403)
    user = authenticate(db, email.strip().lower(), password)
    if not user:
        login_limiter.record_fail(client_ip(request))
        return _page(request, db, "Wrong credentials.", 401)
    return _enter(request, db, user, tasks)


@router.post("/login/code")
def login_code(
    request: Request,
    tasks: BackgroundTasks,
    code: str = Form(..., max_length=20),
    csrf_token: str = Form(...),
    db: Session = Depends(get_session),
):
    if not settings.telegram_enabled:
        return RedirectResponse("/login", status_code=303)
    if (r := _refusal(request, csrf_token, db)) is not None:
        return r
    result, used = web_access.use(code)
    user = db.scalar(select(User).order_by(User.id)) if result == "ok" else None
    if user is None:
        login_limiter.record_fail(client_ip(request))
        resp = _page(request, db, "Wrong or expired code. Ask the bot for another with /web.", 401)
        if result == "cancelled":
            resp.background = BackgroundTask(web_access.notify_cancelled)
        return resp
    return _enter(request, db, user, tasks, used)


@router.post("/logout")
def logout(request: Request, csrf_token: str = Form("")):
    if not validate_csrf(request, csrf_token):
        return Response("Invalid CSRF token.", status_code=403)
    logout_user(request)
    return RedirectResponse("/login", status_code=303)
