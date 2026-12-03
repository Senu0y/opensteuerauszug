"""Synthetic bookings for a fictional security and account."""

import csv
from datetime import date
from decimal import Decimal

import pytest
from typer.testing import CliRunner

from opensteuerauszug.calculate.payment_reconciliation_calculator import (
    PaymentReconciliationCalculator,
)
from opensteuerauszug.calculate.withholding_cap_calculator import WithholdingCapCalculator
from opensteuerauszug.importers.swissquote.swissquote_importer import import_transactions
from opensteuerauszug.model.ech0196 import TaxStatement
from opensteuerauszug.steuerauszug import app

HEADER = "Datum;Auftrag #;Transaktionen;Symbol;Name;ISIN;Anzahl;Stückpreis;Kosten;Aufgelaufene Zinsen;Nettobetrag;Saldo;Währung"
YEAR = (date(2030, 1, 1), date(2030, 12, 31))


def row(kind, net, balance, *, day="08-06-2030", currency="CHF", qty="1", price="0", cost="0"):
    return [
        day + " 09:30:00",
        "",
        kind,
        "TEST",
        "Example; holding",
        "CHTESTASSET7",
        qty,
        price,
        cost,
        "0",
        net,
        balance,
        currency,
    ]


def write_csv(tmp_path, *rows, encoding="cp1252"):
    path = tmp_path / "transactions.csv"
    with path.open("w", encoding=encoding, newline="") as stream:
        writer = csv.writer(stream, delimiter=";")
        writer.writerow(HEADER.split(";"))
        writer.writerows(rows)
    return path


def test_cli_draft_preserves_payments_and_never_invents_holdings(tmp_path):
    path = write_csv(
        tmp_path,
        row("Dividende", "13", "213", price="20", cost="7"),
        row("Stockdividende", "-", "", qty="0.5"),
        row("Zinsen auf Einlagen", "2", "200"),
        row("Fx-Belastung Comp.", "-4", "198"),
        row("Forex-Gutschrift", "5", "17", currency="EUR"),
    )
    output = tmp_path / "draft.xml"
    result = CliRunner().invoke(
        app,
        [
            "process",
            str(path),
            "--importer",
            "swissquote",
            "--tax-year",
            "2030",
            "--phases",
            "import",
            "--xml-output",
            str(output),
        ],
    )
    assert result.exit_code == 0, result.output
    draft = TaxStatement.from_xml_file(str(output))
    (sec,) = draft.listOfSecurities.depot[0].security
    assert sec.securityName == "Example; holding"
    assert [(s.quantity, s.mutation) for s in sec.stock] == [(Decimal("0.5"), True)]
    dividend, deduction = sec.payment
    assert dividend.amount == 20 and dividend.quantity is None
    assert deduction.amount == -7 and deduction.undefined and deduction.withHoldingTaxClaim is None
    accounts = {a.bankAccountCurrency: a for a in draft.listOfBankAccounts.bankAccount}
    assert accounts["CHF"].taxValue.balance == 213
    assert accounts["CHF"].payment[0].amount == 2
    assert accounts["EUR"].taxValue.balance == 17


def test_complete_history_carries_inactive_holdings_and_cash_across_period(tmp_path):
    path = write_csv(
        tmp_path,
        row("Zahlung", "9", "9", day="01-01-2031", currency="USD"),
        row("Verkauf", "30", "60", qty="1.5", price="20"),
        row("Kauf", "-70", "30", qty="3.5", price="20", day="03-01-2029"),
        row("Zahlung", "100", "100", day="02-01-2029"),
        row("Zahlung", "11", "11", currency="EUR", day="01-01-2029"),
        encoding="utf-8-sig",
    )
    statement = import_transactions(path, *YEAR, from_inception=True, draft=False)
    stocks = statement.listOfSecurities.depot[0].security[0].stock
    assert [(s.referenceDate, s.quantity) for s in stocks] == [
        (YEAR[0], Decimal("3.5")),
        (date(2030, 6, 8), Decimal("-1.5")),
        (date(2031, 1, 1), 2),
    ]
    assert {
        a.bankAccountCurrency: a.taxValue.balance for a in statement.listOfBankAccounts.bankAccount
    } == {"CHF": 60, "EUR": 11}


def test_cash_and_share_legs_of_redemption_are_distinct(tmp_path):
    path = write_csv(
        tmp_path,
        row("Rückzahlung", "8", "24", price="8"),
        row("Rückzahlung", "-", "", qty="-0.4", price="20"),
        row("Capital Gain", "16", "16", price="16"),
    )
    sec = import_transactions(path, *YEAR).listOfSecurities.depot[0].security[0]
    assert [(s.name, s.quantity) for s in sec.stock] == [("Rückzahlung", Decimal("-0.4"))]
    assert [(p.name, p.amount, p.undefined) for p in sec.payment] == [
        ("Capital Gain", 16, True),
        ("Rückzahlung", 8, True),
    ]
    with pytest.raises(ValueError, match="Review corporate actions"):
        import_transactions(path, *YEAR, from_inception=True, draft=False)


def test_other_dividend_charges_are_preserved_for_review(tmp_path):
    path = write_csv(tmp_path, row("Dividende", "18", "18", price="20", cost="2"))
    p = import_transactions(path, *YEAR).listOfSecurities.depot[0].security[0].payment[1]
    assert p.amount == -2 and p.undefined and p.withHoldingTaxClaim is None


@pytest.mark.parametrize(
    "rows,error",
    [
        ([row("Unrecognized", "20", "20")], "row 2: unsupported"),
        ([row("Zahlung", "1", "70"), row("Zahlung", "1", "10")], "row 2: cash balance"),
        ([row("Dividende", "3", "3", price="7")], "row 2: dividend gross"),
    ],
)
def test_bad_bookings_identify_the_source_row(tmp_path, rows, error):
    with pytest.raises(ValueError, match=error):
        import_transactions(write_csv(tmp_path, *rows), *YEAR)


def test_partial_history_cannot_be_used_for_automatic_valuation(tmp_path):
    path = write_csv(tmp_path, row("Kauf", "-7", "20", price="7"))
    with pytest.raises(ValueError, match="transaction-only draft"):
        import_transactions(path, *YEAR, draft=False)
    with pytest.raises(ValueError, match="cash balance"):
        import_transactions(path, *YEAR, from_inception=True)


def test_only_a_unique_reconciled_notice_supplies_shares_and_tax(tmp_path):
    from reportlab.pdfgen.canvas import Canvas

    pdf = tmp_path / "notice.pdf"
    canvas = Canvas(str(pdf))
    for index, label in enumerate(
        [
            "ISIN: CHTESTASSET7",
            "Valutadatum 08.06.2030",
            "Anzahl 4",
            "Dividende pro Aktie CHF 5",
            "Betrag CHF 20",
            "Verrechnungssteuer 35% (CH) CHF 7",
            "Total CHF 13",
        ]
    ):
        canvas.drawString(50, 750 - 20 * index, label)
    canvas.save()
    path = write_csv(tmp_path, row("Dividende", "13", "13", price="20", cost="7"))
    stmt = import_transactions(path, *YEAR, confirmation_paths=(pdf,))
    payment, deduction = stmt.listOfSecurities.depot[0].security[0].payment
    assert (payment.quantity, payment.amountPerUnit, payment.amount) == (4, 5, 20)
    assert deduction.withHoldingTaxClaim == 7
    path = write_csv(
        tmp_path,
        row("Dividende", "13", "26", price="20", cost="7"),
        row("Dividende", "13", "13", price="20", cost="7"),
    )
    with pytest.raises(ValueError, match="more than one CSV row"):
        import_transactions(path, *YEAR, confirmation_paths=(pdf,))
    path = write_csv(tmp_path, row("Dividende", "15", "15", price="20", cost="5"))
    with pytest.raises(ValueError, match="did not match"):
        import_transactions(path, *YEAR, confirmation_paths=(pdf,))


def test_unclassified_charge_cannot_reverse_official_withholding(tmp_path):
    path = write_csv(tmp_path, row("Dividende", "18", "18", price="20", cost="2"))
    statement = import_transactions(path, *YEAR)
    security = statement.listOfSecurities.depot[0].security[0]
    security.broker_payments = security.payment.copy()
    official = security.payment[0].model_copy(
        update={
            "kursliste": True,
            "grossRevenueA": Decimal("20"),
            "withHoldingTaxClaim": Decimal("7"),
            "exchangeRate": Decimal("1"),
        }
    )
    security.payment = [official]
    WithholdingCapCalculator().calculate(statement)
    assert official.withHoldingTaxClaim == 7 and official.grossRevenueA == 20
    PaymentReconciliationCalculator().calculate(statement)
    report = statement.payment_reconciliation_report
    assert report.mismatch_count == 1
    assert report.rows[0].broker_dividend_amount == 20
    assert report.rows[0].broker_withholding_amount is None
