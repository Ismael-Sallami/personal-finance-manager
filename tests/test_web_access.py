"""Signing in with the bot's code: single use, expiry, notices and closing everything."""
import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.models import CategoryRule, User
from app.security import hash_password, login_limiter
from app.services import web_access, bank_sync, bot
from tests.test_bot import _run, captured  # noqa: F401
from tests.test_bot_banks import _button, _cb, _msg, _last


@pytest.fixture
def web(captured, monkeypatch):  # noqa: F811
    from app.db import get_session
    from app.main import app
    monkeypatch.setattr(settings, "telegram_bot_token", "tok", raising=False)
    monkeypatch.setattr(settings, "public_base_url", "https://example.test", raising=False)
    web_access._current.clear()
    login_limiter.reset("testclient")
    s = sessionmaker(bind=captured["engine"])()
    s.add(User(id=1, email="a@b.c", password_hash=hash_password("secret")))
    s.commit()
    app.dependency_overrides[get_session] = lambda: s
    base = "https://testserver" if settings.cookie_secure else "http://testserver"
    yield lambda: TestClient(app, base_url=base, follow_redirects=False)
    app.dependency_overrides.clear()
    login_limiter.reset("testclient")
    s.close()


def _post(c, url="/login/code", **data):
    t = re.search(r'name="csrf_token" value="([^"]+)"', c.get("/login").text).group(1)
    return c.post(url, data={**data, "csrf_token": t}, headers={"User-Agent": "Mozilla (iPhone; <b>x)"})


def _ask(captured):  # noqa: F811
    _run(bot.handle_update(_msg("/web")))
    _run(bot.handle_update(_cb(_button(captured, "🔑 Sign-in code"))))
    return re.search(r"<code>(\d{4} \d{4})</code>", _last(captured)[0]).group(1)


def _inside(c):
    return c.get("/").status_code == 200


def test_signs_in_once_and_notifies(captured, web):  # noqa: F811
    code = _ask(captured)
    assert "two-step verification" in _last(captured)[0] and "Do not give it to anyone" in _last(captured)[0]
    assert code.replace(" ", "") not in str(web_access._current)
    a, b = web(), web()
    assert _post(a, code=code).headers["location"] == "/" and _inside(a)
    assert "Code used" in captured["edits"][-1][2]
    notice = _last(captured)[0]
    assert "Someone signed in" in notice and "iPhone" in notice and "<b>x" not in notice
    assert _post(b, code=code).status_code == 401 and not _inside(b)


def test_expires_and_a_new_code_cancels_the_old(captured, web, monkeypatch):  # noqa: F811
    old, new = _ask(captured), _ask(captured)
    if old != new:
        assert _post(web(), code=old).status_code == 401
    web_access._current["x"].expires = 0
    assert _post(web(), code=new).status_code == 401
    assert _post(web(), code="").status_code in (401, 422)


def test_five_wrong_attempts_cancel_it_and_notify(captured, web):  # noqa: F811
    code = _ask(captured)
    wrong = "00000000" if code != "0000 0000" else "11111111"
    for _ in range(5):
        assert _post(web(), code=wrong).status_code == 401
    assert "I cancelled the website code" in _last(captured)[0]
    c = web()
    assert _post(c, code=code).status_code == 401 and not _inside(c)


def test_not_me_closes_everything_and_turns_the_password_off(captured, web):  # noqa: F811
    c, password_form = web(), dict(url="/login", email="a@b.c", password="secret")
    _post(c, **password_form)
    assert _inside(c) and "with the password" in _last(captured)[0]
    _run(bot.handle_update(_cb(_button(captured, "🚫 It was not me: close everything"))))
    again = _button(captured, "Allow the password again")
    assert not _inside(c)
    assert _post(web(), **password_form).status_code == 403 and 'name="password"' not in c.get("/login").text
    assert _post(c, code=_ask(captured)).status_code == 303 and _inside(c)
    _run(bot.handle_update(_cb(again)))
    d = web()
    assert _post(d, **password_form).status_code == 303 and _inside(d)
    s = sessionmaker(bind=captured["engine"])()
    assert s.scalar(select(CategoryRule)) and bank_sync.user_rules(s) == {}


def test_no_code_without_csrf_in_a_group_or_without_the_bot(captured, web, monkeypatch):  # noqa: F811
    code = _ask(captured)
    assert web().post("/login/code", data={"code": code, "csrf_token": "x"}).status_code == 400
    web_access._current.clear()
    text, _ = web_access.answer("wl:code", -100, 1)
    assert "private chat" in text and not web_access._current
    _run(bot.handle_update({"callback_query": {"id": "x", "data": "wl:code", "message": {
        "message_id": 1, "chat": {"id": 111}}}}))
    assert not web_access._current  # another chat
    monkeypatch.setattr(settings, "telegram_bot_token", "", raising=False)
    html = web().get("/login").text
    assert 'name="code"' not in html and 'name="password"' in html
