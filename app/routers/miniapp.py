""""My money" screen inside Telegram (Mini App). Read-only.

GET /app carries no data. The balances are requested from POST /app/data with the initData
signed by Telegram, which is validated on every request (no cookies, no session).
"""
from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.config import settings
from app.db import get_session
from app.services.balances import month, overview
from app.services.telegram_auth import valid_user
from app.templating import templates

router = APIRouter(prefix="/app")
NO_CACHE = {"Cache-Control": "no-store"}
CSP = ("default-src 'none'; script-src 'self' https://telegram.org; style-src 'self'; "
       "img-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; "
       "frame-ancestors 'none'")


@router.get("")
def screen(request: Request):
    return templates.TemplateResponse("miniapp.html", {"request": request}, headers=NO_CACHE)


@router.post("/data")
def data(x_telegram_init_data: str = Header(default=""), db: Session = Depends(get_session)):
    if valid_user(x_telegram_init_data, settings.telegram_bot_token.strip(),
                  settings.allowed_chat_ids) is None:
        return JSONResponse({"error": "not authorised"}, status_code=403, headers=NO_CACHE)
    return JSONResponse({**overview(db), "month": month(db)}, headers=NO_CACHE)
