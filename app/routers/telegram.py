"""Telegram webhook. Only mounted when TELEGRAM_BOT_TOKEN is set."""
import logging
import secrets
from collections import OrderedDict

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse, Response

from app.config import settings
from app.services import bot

log = logging.getLogger("bot")
router = APIRouter(prefix="/tg")

_SEEN: "OrderedDict[int, bool]" = OrderedDict()


@router.post("/webhook")
async def webhook(
    request: Request,
    x_telegram_bot_api_secret_token: str | None = Header(default=None),
):
    # Check the webhook secret, so forged POSTs are dropped.
    secret = settings.telegram_webhook_secret
    if secret and not secrets.compare_digest(
        x_telegram_bot_api_secret_token or "", secret
    ):
        return Response(status_code=403)
    try:
        update = await request.json()
    except Exception:
        return JSONResponse({"ok": False}, status_code=400)
    uid = update.get("update_id") if isinstance(update, dict) else None
    if uid is not None:
        if uid in _SEEN:  # Telegram retries when the answer takes too long
            return {"ok": True}
        _SEEN[uid] = True
        while len(_SEEN) > 500:
            _SEEN.popitem(last=False)
    try:
        await bot.handle_update(update)
    except Exception as exc:  # never answer 5xx: Telegram would retry forever
        log.exception("error handling update: %s", exc)
    return {"ok": True}
