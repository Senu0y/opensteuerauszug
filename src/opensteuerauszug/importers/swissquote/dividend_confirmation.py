"""Read the German Swissquote cash dividend confirmation with Swiss withholding."""

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from pypdf import PdfReader


@dataclass(frozen=True)
class DividendConfirmation:
    isin: str
    value_date: date
    gross: Decimal
    net: Decimal
    tax: Decimal
    shares: Decimal
    rate: Decimal


def read_confirmation(path: Path) -> DividendConfirmation:
    pages = PdfReader(path).pages
    if len(pages) != 1:
        raise ValueError("Expected one Swissquote dividend confirmation per PDF")
    text = pages[0].extract_text(extraction_mode="layout")

    def match(pattern: str) -> str:
        matches = re.findall(pattern, text, re.MULTILINE)
        if len(matches) != 1:
            raise ValueError("Unrecognized or ambiguous Swissquote dividend confirmation")
        return matches[0]

    def amount(label: str) -> Decimal:
        value = match(r"^[ \t]*" + label + r"[ \t]+([\d'’]+(?:[.,]\d+)?)[ \t]*$")
        return Decimal(value.replace("'", "").replace("’", "").replace(",", "."))

    currency = r"[ \t]+CHF"
    confirmation = DividendConfirmation(
        isin=match(r"\bISIN:[ \t]*([A-Z]{2}[A-Z0-9]{9}[0-9])"),
        value_date=datetime.strptime(
            match(r"^[ \t]*Valutadatum[ \t]+(\d{2}\.\d{2}\.\d{4})[ \t]*$"), "%d.%m.%Y"
        ).date(),
        gross=amount("Betrag" + currency),
        net=amount("Total" + currency),
        tax=amount(r"Verrechnungssteuer[ \t]+35[ \t]*%[ \t]+\(CH\)" + currency),
        shares=amount("Anzahl"),
        rate=amount("Dividende pro Aktie" + currency),
    )
    if confirmation.gross - confirmation.tax != confirmation.net or abs(
        confirmation.shares * confirmation.rate - confirmation.gross
    ) > Decimal("0.005"):
        raise ValueError("Swissquote confirmation amounts do not reconcile")
    return confirmation
