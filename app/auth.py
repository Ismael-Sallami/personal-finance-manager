"""Authentication: login, logout and the require_user dependency."""
import hashlib
import hmac

from fastapi import Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_session
from app.models import User
from app.security import verify_password
from app.services import web_access

SESSION_USER_KEY = "uid"
SESSION_PASS_KEY = "pw"


def _fingerprint(db: Session, user: User) -> str:
    """Ties the session to the password and the version: changing either closes them all."""
    return hashlib.sha256(
        (user.password_hash + web_access.version(db)).encode()).hexdigest()[:24]


def authenticate(db: Session, email: str, password: str) -> User | None:
    user = db.scalar(select(User).where(User.email == email))
    if user and verify_password(password, user.password_hash):
        return user
    return None


def login_user(request: Request, user: User, db: Session) -> None:
    request.session.clear()
    request.session[SESSION_USER_KEY] = user.id
    request.session[SESSION_PASS_KEY] = _fingerprint(db, user)


def logout_user(request: Request) -> None:
    request.session.clear()


def current_user(
    request: Request, db: Session = Depends(get_session)
) -> User | None:
    uid = request.session.get(SESSION_USER_KEY)
    if not uid:
        return None
    user = db.get(User, uid)
    if user is None or not hmac.compare_digest(
            str(request.session.get(SESSION_PASS_KEY, "")), _fingerprint(db, user)):
        return None
    return user


def require_user(
    request: Request, db: Session = Depends(get_session)
) -> User:
    """Route guard. Raises so the handler in main.py can redirect to /login."""
    user = current_user(request, db)
    if user is None:
        raise _NotAuthenticated()
    return user


class _NotAuthenticated(Exception):
    pass


def redirect_to_login() -> RedirectResponse:
    return RedirectResponse(url="/login", status_code=303)
