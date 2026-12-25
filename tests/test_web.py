"""The website: home page, session, deleting, amounts and nothing from third parties."""
import re
from datetime import date, datetime
from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.models import BankAccount, BankLink, Transaction, User
from app.security import hash_password
from app.services import bank_sync, bot
from tests.conftest import make_engine
from tests.test_bot import _run, captured  # noqa: F401
from tests.test_bot_banks import _last, _msg


@pytest.fixture
def web():
    from app.db import get_session
    from app.main import app
    s = sessionmaker(bind=make_engine())()
    s.add_all([User(id=1, email="a@b.c", password_hash=hash_password("secret")),
               BankAccount(id=1, name="Revolut", kind="account", balance=D("100")),
               BankAccount(id=2, name="Cash", kind="cash", balance=D("30"),
                           updated_at=datetime(2020, 1, 1))])
    s.commit()
    app.dependency_overrides[get_session] = lambda: s
    base = "https://testserver" if settings.cookie_secure else "http://testserver"
    yield TestClient(app, base_url=base, follow_redirects=False), s
    app.dependency_overrides.clear()
    s.close()


def _token(html):
    return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)


def _login(c):
    r = c.post("/login", data={"email": "a@b.c", "password": "secret",
                               "csrf_token": _token(c.get("/login").text)})
    assert r.headers["location"] == "/"
    return r


def test_30_day_session_that_dies_with_the_password(web):
    c, s = web
    assert c.get("/").headers["location"] == "/login"
    cookie = _login(c).headers["set-cookie"].lower()
    assert "max-age=2592000" in cookie and "httponly" in cookie
    assert c.get("/").status_code == 200
    s.get(User, 1).password_hash = hash_password("other")
    s.commit()
    assert c.get("/").headers["location"] == "/login"


def test_home_has_the_breakdown_and_nothing_external(web):
    c, _ = web
    _login(c)
    r = c.get("/")
    assert ">Banks</span>" in r.text and "130.00" in r.text and "Cash" in r.text
    for url in ("/", "/expenses", "/expenses/yearly", "/investments", "/banks", "/reports"):
        page = c.get(url)
        assert page.status_code == 200
        assert not re.search(r'<(script|link|img)[^>]+(src|href)="https?://', page.text), url
        csp = page.headers["content-security-policy"]
        assert "https://" not in csp and "script-src 'self';" in csp
        assert not re.search(r"\son[a-z]+=|<script(?![^>]*(src=|application/json))", page.text), url
    for f in set(re.findall(r'(?:src|href)="(/static/[^"]+)"', r.text)):
        assert c.get(f).status_code == 200, f
    for icon in c.get("/static/manifest.json").json()["icons"]:
        assert c.get(icon["src"]).status_code == 200


def _delete(c, tx_id):
    t = _token(c.get("/expenses").text)
    c.post(f"/expenses/delete/{tx_id}", data={"year": 2026, "month": 12, "csrf_token": t})


def test_a_deleted_bank_entry_does_not_come_back(web):
    c, s = web
    _login(c)
    link = BankLink(bank="Revolut", session_id="s", uid="u", identification_hash="h", role="main",
                    bank_account_id=1, valid_until=datetime(2030, 1, 1))
    s.add(link)
    s.commit()

    def load():
        entries = [bank_sync.BankEntry(
            external_id=f"Revolut:{i}", date=date.today(), kind="expense", amount=D("9"),
            merchant="BAR", description="", counterparty_iban=None) for i in (1, 2)]
        bank_sync._save_entries(s, link, entries, set(), bank_sync.SyncResult())
        s.commit()
    load()
    _delete(c, s.scalar(select(Transaction.id).where(Transaction.external_id == "Revolut:1")))
    load()
    assert s.scalars(select(Transaction.external_id)).all() == ["Revolut:2"]
    assert not any(k.startswith("deleted:") for k in bank_sync.user_rules(s))


def test_deleting_a_cash_expense_gives_the_money_back(web):
    c, s = web
    _login(c)
    today = date.today()
    base = dict(date=today, year=today.year, month=today.month, kind="expense",
                category="Leisure", amount=D("10"))
    from_bot, from_web = Transaction(**base, note="telegram"), Transaction(**base)
    s.add_all([from_bot, from_web])
    s.commit()

    def cash():
        return s.scalar(select(BankAccount.balance).where(BankAccount.kind == "cash"))
    _delete(c, from_bot.id)
    assert cash() == D("40")
    _delete(c, from_web.id)  # typed on the website: it never left the cash
    assert cash() == D("40") and s.scalars(select(Transaction)).all() == []


def test_the_web_never_saves_a_made_up_zero(web):
    c, s = web
    _login(c)
    t = _token(c.get("/banks").text)
    r = c.post("/banks/1/edit", data={"csrf_token": t, "name": "Revolut", "balance": "a lot"})
    s.expire_all()
    assert "error=amount" in r.headers["location"] and s.get(BankAccount, 1).balance == D("100")
    assert "Nothing was saved" in c.get(r.headers["location"]).text
    c.post("/banks/1/edit", data={"csrf_token": t, "name": "Revolut", "balance": "1,500.50"})
    s.expire_all()
    assert s.get(BankAccount, 1).balance == D("1500.50")
    e = {"csrf_token": t, "kind": "expense", "category": "Investment", "year": 2026, "month": 12}
    assert "error=amount" in c.post("/expenses/add", data={**e, "amount": "x"}).headers["location"]
    c.post("/expenses/add", data={**e, "amount": "1,200"})
    assert s.scalar(select(Transaction)).amount == D("1200")
    for url in ("/expenses?year=2026&month=12", "/expenses/yearly?year=2026", "/?year=2026&month=12"):
        assert re.search(r"1,200\.00[^<]* invested", c.get(url).text), url
    r = c.post("/expenses/import/save", data={
        "csrf_token": t, "year": 2026, "month": 12, "n": 1, "mode": "replace",
        "include_0": "1", "category_0": "A", "amount_0": "??"})
    assert "error=amount" in r.headers["location"] and s.query(Transaction).count() == 1


def test_the_bot_explains_the_website(captured, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "public_base_url", "https://example.test/", raising=False)
    _run(bot.handle_update(_msg("/web")))
    text, kb = _last(captured)
    assert "Safari" in text and kb["inline_keyboard"][1][0]["url"] == "https://example.test/"
    monkeypatch.setattr(settings, "public_base_url", "", raising=False)
    _run(bot.handle_update(_msg("/web")))
    assert _last(captured)[1] is None
