"""Broker statement parser tests (synthetic fixtures, invented values)."""
from datetime import date
from decimal import Decimal as D

import pytest

from app.services.extractos import (
    StatementEvent,
    detect_and_read,
    portfolio_from_events,
    returns_summary,
)

TR_CSV = (
    '"datetime","date","account_type","category","type","asset_class","name","symbol","shares","price",'
    '"amount","fee","tax","currency","original_amount","original_currency","fx_rate","description",'
    '"transaction_id","counterparty_name","counterparty_iban","payment_reference","mcc_code"\n'
    '"2025-01-02T10:00:00Z","2025-01-02","DEFAULT","CASH","CUSTOMER_INPAYMENT","","","","","","1000.00","","","EUR","","","","Top up","a","","","",""\n'
    '"2025-01-03T10:00:00Z","2025-01-03","DEFAULT","TRADING","BUY","STOCK","Acme","US0000000001","10.0","100.00","-1000.00","-1.00","","EUR","","","","Buy","b","","","",""\n'
    '"2025-02-03T10:00:00Z","2025-02-03","DEFAULT","TRADING","SELL","STOCK","Acme","US0000000001","-4.0","150.00","600.00","-1.00","","EUR","","","","Sell","c","","","",""\n'
    '"2025-03-01T10:00:00Z","2025-03-01","DEFAULT","CASH","DIVIDEND","STOCK","Acme","US0000000001","6.0","","3.00","","-0.50","EUR","","","","Div","d","","","",""\n'
    '"2025-03-02T10:00:00Z","2025-03-02","DEFAULT","CASH","INTEREST_PAYMENT","","","","","","2.00","","-0.40","EUR","","","","Int","e","","","",""\n'
    '"2025-03-03T10:00:00Z","2025-03-03","DEFAULT","TRADING","BUY","CRYPTO","Bitcoin","BTC","0.001","50000.00","-50.00","-1.00","","EUR","","","","Buy","f","","","",""\n'
    '"2025-03-04T10:00:00Z","2025-03-04","DEFAULT","DELIVERY","MIGRATION","STOCK","","US0000000001","-6.0","","","","","EUR","","","","M","g","","","",""\n'
    '"2025-03-04T10:00:00Z","2025-03-04","DEFAULT","DELIVERY","MIGRATION","STOCK","","US0000000001","6.0","","","","","EUR","","","","M","h","","","",""\n'
)

MI_ORD = (
    "Fecha de la orden;ISIN;Importe estimado;Nº de participaciones;Estado\n"
    "04/11/2026;IE0000000001;60 EUR;4,25;Finalizada\n"
    "04/10/2026;IE0000000001;60 EUR;4,00;Finalizada\n"
    "04/09/2026;IE0000000002;80 EUR;0,28;Finalizada\n"
    "04/08/2026;IE0000000002;80 EUR;;Rechazada\n"
)

MI_MOV = (
    "Fecha de operación;Fecha de valor;Concepto;Importe;Divisa\r\n"
    "22/04/2026;22/04/2026;Enviada desde Revolut;60;EUR\r\n"
    "22/04/2026;23/04/2026;SYNTHETIC MSCI WORLD INDEX P AC;-30;EUR\r\n"
    "29/03/2026;28/03/2026;PERIODO 28/02/2026 28/03/2026;0,06;EUR\r\n"
    "28/04/2026;29/04/2026;SYNTHETIC; EMERG MARKETS;-8,5;EUR\r\n"
)


def _tr_pdf_text():
    return (
        "TRADE REPUBLIC BANK GMBH\nEXTRACTO DEL PATRIMONIO NETO\na 02.12.2026\n"
        "UNIDADES / NOMINAL NOMBRE DEL VALOR PRECIO POR UNIDAD VALOR EN EUR\n"
        "2,5 unidades Fake Gold USD (Acc) 300,00 750,00\nISIN: IE0000000003 02.12.2026\n"
        "9 unidades Acme Corp. 1.000,50 9.004,50\nRegistered Shares\nISIN: US0000000001\n"
        "EFECTIVO\nCuenta corriente 12,34 EUR\n"
    )


def test_tr_pdf():
    from app.services import extractos
    r = extractos._read_tr_pdf(b"", _tr_pdf_text())
    assert r.file_type == "tr_net_worth" and r.date == date(2026, 12, 2)
    assert r.cash == D("12.34")
    assert [(p.isin, p.units, p.price, p.value) for p in r.positions] == [
        ("IE0000000003", D("2.5"), D("300.00"), D("750.00")),
        ("US0000000001", D("9"), D("1000.50"), D("9004.50")),
    ]


def test_tr_csv_holdings_and_events():
    r = detect_and_read("whatever.csv", TR_CSV.encode())
    assert r.platform == "Trade Republic" and r.file_type == "tr_transactions"
    h = {p.isin: p.units for p in r.positions}
    assert h == {"US0000000001": D("6.0"), "BTC": D("0.001")}  # zero-net migration ignored
    # cash: 1000 -1000-1 +600-1 +3-0.5 +2-0.4 -50-1 = 551.10
    assert r.cash == D("551.10")
    kinds = [e.kind for e in r.events]
    assert kinds.count("tax") == 2 and "dividend" in kinds and "interest" in kinds


def test_portfolio_average_cost_and_realised():
    r = detect_and_read("x.csv", TR_CSV.encode())
    c = portfolio_from_events(r.events)["US0000000001"]
    # buy: cost 1000+1=1001 (100.1/unit). Sell 4u: cost 400.4; proceeds 600-1=599 -> +198.6
    assert c["realised"] == D("198.6")
    assert c["units"] == D("6.0") and c["cost"] == D("600.6")
    assert c["dividends"] == D("3.00") and c["fees"] == D("2.00")
    assert portfolio_from_events(r.events)["BTC"]["cost"] == D("51.00")


def test_returns_summary():
    r = detect_and_read("x.csv", TR_CSV.encode())
    s = returns_summary(r.events)
    assert s["dividends"] == D("3.00") and s["interest"] == D("2.00")
    assert s["realised"] == D("198.6") and s["taxes"] == D("-0.90")
    assert s["fees"] == D("-3.00")
    assert s["by_year"][2025]["realised"] == D("198.6")


def test_returns_summary_multi_year():
    ev = [
        StatementEvent(date(2024, 1, 1), "buy", "X", "X", D(2), D(10), D(-20)),
        StatementEvent(date(2024, 6, 1), "sell", "X", "X", D(1), D(15), D(15)),
        StatementEvent(date(2025, 6, 1), "sell", "X", "X", D(1), D(5), D(5)),
    ]
    s = returns_summary(ev)
    assert s["by_year"][2024]["realised"] == D(5) and s["by_year"][2025]["realised"] == D(-5)
    assert s["realised"] == D(0)


def test_mi_orders():
    r = detect_and_read("ord.csv", MI_ORD.encode())
    assert r.file_type == "mi_orders"
    h = {p.isin: (p.units, p.value) for p in r.positions}
    assert h == {"IE0000000001": (D("8.25"), D("120")), "IE0000000002": (D("0.28"), D("80"))}
    assert len(r.events) == 3 and r.events[0].amount == D("-60")
    assert len(r.warnings) == 1  # the rejected one


def test_mi_movements():
    r = detect_and_read("mov.csv", MI_MOV.encode())
    assert r.file_type == "mi_movements"
    assert [e.kind for e in r.events] == ["deposit", "buy", "interest", "buy"]
    assert r.events[1].units is None and r.events[3].name == "SYNTHETIC;EMERG MARKETS"
    assert r.cash == D("60") - D("30") + D("0.06") - D("8.5")


def test_unknown_format():
    with pytest.raises(ValueError, match="unrecognised format"):
        detect_and_read("a.csv", b"a,b,c\n1,2,3\n")
    with pytest.raises(ValueError, match="unrecognised format"):
        detect_and_read("a.pdf", b"%PDF-1.4 garbage")
