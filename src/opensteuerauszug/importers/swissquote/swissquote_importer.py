"""Import the German Swissquote eTrading transaction CSV for one account."""

import csv
import io
import logging
import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from opensteuerauszug.importers.common.payments import build_security_payment
from opensteuerauszug.importers.common.postprocess import (
    CashAccountEntry,
    augment_list_of_bank_accounts,
)
from opensteuerauszug.model.ech0196 import (
    BankAccountPayment,
    Depot,
    DepotNumber,
    Institution,
    ISINType,
    ListOfSecurities,
    Security,
    SecurityStock,
    TaxStatement,
)

from .dividend_confirmation import DividendConfirmation, read_confirmation

logger = logging.getLogger(__name__)
_COLUMNS = {
    "Datum",
    "Auftrag #",
    "Transaktionen",
    "Symbol",
    "Name",
    "ISIN",
    "Anzahl",
    "Stückpreis",
    "Kosten",
    "Aufgelaufene Zinsen",
    "Nettobetrag",
    "Saldo",
    "Währung",
}
_CASH_ONLY = {
    "Zahlung",
    "Depotgebühren",
    "Kartentransaktion",
    "Forex-Gutschrift",
    "Forex-Belastung",
    "Fx-Gutschrift Comp.",
    "Fx-Belastung Comp.",
}
_SECURITY_EVENTS = {"Kauf", "Verkauf", "Stockdividende", "Dividende", "Rückzahlung", "Capital Gain"}
_CENT = Decimal("0.01")


def _number(field: str, row: dict[str, str]) -> Decimal:
    value = row[field].strip().replace("’", "").replace("'", "")
    try:
        result = Decimal(value.replace(",", "."))
    except InvalidOperation:
        raise ValueError(f"invalid number in {field}") from None
    if not result.is_finite():
        raise ValueError(f"invalid number in {field}")
    return result


def _rows(path: Path):
    raw = path.read_bytes()
    try:
        contents = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        contents = raw.decode("cp1252")
    reader = csv.DictReader(io.StringIO(contents, newline=""), delimiter=";", strict=True)
    headers = reader.fieldnames or []
    if not _COLUMNS.issubset(headers) or len(headers) != len(set(headers)):
        raise ValueError("Expected the German Swissquote transaction CSV header")
    rows = []
    for row in reader:
        if None in row or None in row.values():
            raise ValueError(f"Swissquote row {reader.line_num}: incorrect number of fields")
        try:
            timestamp = datetime.strptime(row["Datum"].strip(), "%d-%m-%Y %H:%M:%S")
        except ValueError:
            raise ValueError(f"Swissquote row {reader.line_num}: invalid Datum") from None
        # A dash is the export's placeholder for the cash leg of a share-only event.
        for field in ("Nettobetrag", "Saldo"):
            if row[field].strip() == "-":
                row[field] = ""
        rows.append((timestamp, reader.line_num, row))
    if not rows:
        raise ValueError("Swissquote CSV contains no transactions")
    # Swissquote exports newest first, including bookings with identical timestamps.
    rows.sort(key=lambda item: (item[0], -item[1]))
    return rows


def _security_event(
    security: Security, row: dict[str, str], day: date, confirmation: DividendConfirmation | None
) -> bool:
    """Append share movements and payments. Return True for a payment needing review."""
    kind = row["Transaktionen"].strip()
    currency = row["Währung"].strip()
    quantity = _number("Anzahl", row)
    price = _number("Stückpreis", row)
    if kind in {"Kauf", "Verkauf", "Stockdividende"} or (
        kind == "Rückzahlung" and not row["Nettobetrag"].strip()
    ):
        if kind == "Verkauf":
            quantity = -abs(quantity)
        if quantity == 0 or (kind == "Kauf" and quantity < 0):
            raise ValueError("unexpected share quantity")
        security.stock.append(
            SecurityStock(
                referenceDate=day,
                mutation=True,
                quantity=quantity,
                quotationType="PIECE",
                balanceCurrency=currency,
                unitPrice=price,
                name=kind,
                orderId=row["Auftrag #"] or None,
            )
        )
        return kind == "Stockdividende"

    net = _number("Nettobetrag", row)
    costs = _number("Kosten", row)
    gross = quantity * price if kind == "Dividende" else net
    if kind == "Dividende" and abs(gross - costs - net) > _CENT / 2:
        raise ValueError("dividend gross, costs and net do not reconcile")
    payment = build_security_payment(
        payment_date=day,
        description=kind,
        currency=currency,
        amount=gross,
        broker_label=kind,
    )
    security.payment.append(payment)
    if kind != "Dividende":
        payment.undefined = True
        return True

    # Kosten can include fees. Claim tax only when the PDF itemizes the deduction.
    swiss_tax = confirmation is not None
    if confirmation:
        if confirmation.tax != costs:
            raise ValueError("confirmation withholding differs from CSV costs")
        payment.quantity = confirmation.shares
        payment.amountPerUnit = confirmation.rate
    if not costs:
        return False
    deduction = build_security_payment(
        payment_date=day,
        description="Verrechnungssteuer" if swiss_tax else "Kosten",
        currency=currency,
        amount=-costs,
        broker_label="Kosten",
        is_withholding=swiss_tax,
    )
    if not swiss_tax:
        deduction.undefined = True
    security.payment.append(deduction)
    return not swiss_tax


def import_transactions(
    path: Path,
    period_from: date,
    period_to: date,
    *,
    from_inception: bool = False,
    draft: bool = True,
    confirmation_paths: tuple[Path, ...] = (),
) -> TaxStatement:
    """With full history, reconstruct share balances from an initially empty depot."""
    if not path.is_file():
        raise ValueError("Swissquote input must be a transaction CSV file")
    if not draft and not from_inception:
        raise ValueError(
            "Use --phases import --xml-output draft.xml for a transaction-only draft, "
            "or --swissquote-from-inception for a complete account history."
        )
    confirmations = {}
    for pdf in confirmation_paths:
        notice = read_confirmation(pdf)
        key = (notice.isin, notice.value_date, "CHF", notice.gross, notice.net)
        if key in confirmations:
            raise ValueError("Duplicate Swissquote dividend confirmation")
        confirmations[key] = notice
    matched = set()
    securities: dict[str, Security] = {}
    opening: dict[str, Decimal] = defaultdict(Decimal)
    balances: dict[str, Decimal] = {}
    interest: dict[str, list[BankAccountPayment]] = defaultdict(list)
    review_lines = []
    period_activity = False
    for timestamp, line, row in _rows(path):
        day = timestamp.date()
        if day > period_to or (day < period_from and not from_inception):
            continue
        in_period = day >= period_from
        period_activity |= in_period
        kind = row["Transaktionen"].strip()
        currency = row["Währung"].strip()
        try:
            if not re.fullmatch("[A-Z]{3}", currency):
                raise ValueError("invalid currency")
            if bool(row["Saldo"].strip()) != bool(row["Nettobetrag"].strip()):
                raise ValueError("incomplete cash booking")
            if row["Saldo"].strip():
                balance = _number("Saldo", row)
                net = _number("Nettobetrag", row)
                previous = balances.get(currency, Decimal(0) if from_inception else None)
                if previous is not None and previous + net != balance:
                    raise ValueError("cash balance differs from previous Saldo plus Nettobetrag")
                balances[currency] = balance
            elif kind not in {"Stockdividende", "Rückzahlung"}:
                raise ValueError("missing cash booking")
            if kind in _CASH_ONLY:
                continue
            if kind == "Zinsen auf Einlagen":
                if in_period:
                    if _number("Kosten", row):
                        review_lines.append(line)
                    interest[currency].append(
                        BankAccountPayment(
                            paymentDate=day,
                            name=kind,
                            amountCurrency=currency,
                            amount=_number("Nettobetrag", row),
                        )
                    )
                continue
            if kind not in _SECURITY_EVENTS:
                raise ValueError(f"unsupported transaction type {kind!r}")
            isin = row["ISIN"].strip()
            if not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", isin):
                raise ValueError("missing or invalid ISIN")
            if isin not in securities:
                securities[isin] = Security(
                    positionId=len(securities) + 1,
                    country=isin[:2],
                    currency=currency,
                    quotationType="PIECE",
                    securityCategory="OTHER",
                    securityName=(row["Name"].strip() or isin)[:60],
                    symbol=row["Symbol"].strip() or None,
                    isin=ISINType(isin),
                )
            security = securities[isin]
            notice = None
            if confirmations and kind == "Dividende" and in_period:
                gross = _number("Anzahl", row) * _number("Stückpreis", row)
                key = (isin, day, currency, gross, _number("Nettobetrag", row))
                notice = confirmations.get(key)
                if notice:
                    if key in matched:
                        raise ValueError("confirmation matches more than one CSV row")
                    matched.add(key)
            needs_review = _security_event(security, row, day, notice)
            if in_period and (needs_review or _number("Aufgelaufene Zinsen", row)):
                review_lines.append(line)
            if not in_period:
                opening[isin] += sum((stock.quantity for stock in security.stock), Decimal(0))
                security.stock.clear()
                security.payment.clear()
        except ValueError as exc:
            raise ValueError(f"Swissquote row {line}: {exc}") from exc

    if confirmations.keys() - matched:
        raise ValueError(
            "A Swissquote dividend confirmation did not match a dividend in this period"
        )
    if not period_activity and not (from_inception and (balances or securities)):
        raise ValueError("No Swissquote transactions in the requested period")
    if review_lines:
        message = "Review corporate actions or deductions on Swissquote CSV rows " + ", ".join(
            str(line) for line in sorted(review_lines)
        )
        if not draft:
            raise ValueError(message + ". Use --phases import to inspect the draft.")
        logger.warning(message)
    if not from_inception:
        logger.warning(
            "Transaction-only draft: opening and closing security quantities are unknown. "
            "Securities and currencies without activity may be absent."
        )
    positions = []
    for isin, security in securities.items():
        if from_inception:
            start = opening[isin]
            if not start and not security.stock and not security.payment:
                continue
            end = start + sum((stock.quantity for stock in security.stock), Decimal(0))
            if min(start, end) < 0:
                raise ValueError(
                    "Negative share balance: check the completeness of the account history"
                )
            for boundary, quantity in [(period_from, start), (period_to + timedelta(days=1), end)]:
                security.stock.append(
                    SecurityStock(
                        referenceDate=boundary,
                        mutation=False,
                        quantity=quantity,
                        quotationType="PIECE",
                        balanceCurrency=security.currency,
                    )
                )
            security.stock.sort(key=lambda stock: (stock.referenceDate, stock.mutation))
        positions.append(security)
    statement = TaxStatement(
        minorVersion=1,
        periodFrom=period_from,
        periodTo=period_to,
        taxPeriod=period_from.year,
        institution=Institution(name="Swissquote"),
        listOfSecurities=(
            ListOfSecurities(depot=[Depot(depotNumber=DepotNumber("SQ"), security=positions)])
            if positions
            else None
        ),
    )
    augment_list_of_bank_accounts(
        statement,
        [
            CashAccountEntry("Swissquote", currency, balance, interest[currency], country="CH")
            for currency, balance in balances.items()
        ],
    )
    return statement
