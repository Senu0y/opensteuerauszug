# Run Swissquote locally and create an eTax prefill

**Already have a prepared folder with `prefill.xml` and `kursliste/`?** Unzip it on your computer, do the setup below, set `TAX_DIR` to the extracted folder, and skip straight to [Generate the eTax PDF](#generate-the-etax-pdf). The reconciled XML already contains the account holder, canton, holdings and cash balances.

## Set up the CLI

Install Git and [uv](https://docs.astral.sh/uv/getting-started/installation/). The commands below use a macOS, Linux or Git Bash terminal. Run them from the same terminal session. The project requires Python 3.11 or newer.

```sh
git clone --branch swissquote-importer https://github.com/Senu0y/opensteuerauszug.git
cd opensteuerauszug
uv sync --locked
```

If you already cloned this fork, switch to the current importer with `git fetch origin`, `git switch swissquote-importer` and `git pull --ff-only`. Run the remaining commands from the repository root so the CLI can find its validation schemas. Keep your personal files in a separate directory. Adjust the path and year to match your files.

```sh
YEAR=2025
TAX_DIR="$HOME/Documents/Tax/Swissquote-$YEAR"
mkdir -p "$TAX_DIR/kursliste"
```

## What to provide when starting from Swissquote

| Input | Where it comes from and what it supplies |
|---|---|
| Transaction CSV | Export all transactions for **one account** through 31 December. Save the original German, semicolon-delimited eTrading export as `transactions.csv` in `TAX_DIR`. It supplies dates, ISINs, trades, dividends, deductions and running cash balances. |
| Year-end security quantities | For a single-year CSV, use the **Portfolio-Wertentwicklung** as of 31 December. In Swissquote, look under **Mein Konto → Dokumente** for the report issued the following January. Use its holdings table, including securities without trades during the year. A complete CSV from an initially empty account can supply these quantities instead. |
| Cash and interest | The **Kontoauszug** gives closing cash by currency. The **Zinsabrechnung** gives interest for the tax year. Use these to check the draft, particularly for a booking on 1 January that may already be in the opening balance. |
| Account holder | For a newly imported CSV, supply your full name and tax canton in a local `config.toml` as shown below. The year-end and interest statements also give your account identifiers for matching in eTax. |
| Dividend confirmation, optional | A German **Corporate-Action-Abrechnung** itemizing Swiss withholding on a CHF dividend can confirm the share count and deduction. Add `--swissquote-confirmation "$TAX_DIR/dividend.pdf"` to the CSV import command, once per PDF. The notice must match exactly one dividend by ISIN, value date, currency, gross and net amount. |
| Official tax price list | Use the ESTV **Kursliste** for the same tax year. The CLI uses it to look up securities by identifier and calculate tax values, investment income and currency conversions. |

The CSV importer uses the last running balance for each active currency. Custody fees, payments and foreign-exchange bookings feed into that balance. Custody fees are not claimed as a tax deduction.

The CLI reads the transaction CSV and supported dividend confirmations. The portfolio, account and interest PDFs are references for reconciling a single-year draft. Their tables currently require a manual step.

For a new CSV import, save the following as `config.toml` **in your private tax directory** and replace the example values.

```toml
[general]
full_name = "Example Person"
canton = "ZH"
language = "de"
```

### Import one year of transactions

```sh
uv run --locked opensteuerauszug process "$TAX_DIR/transactions.csv" \
  --importer swissquote --tax-year "$YEAR" --phases import \
  --xml-output "$TAX_DIR/draft.xml"
```

This produces an editable XML draft. A transaction records a change in shares. The CSV alone cannot establish how many shares you already owned on 1 January.

To prepare this draft for calculation, save a copy as `prefill.xml`. For each ISIN, take the closing quantity from the portfolio report. Subtract the year's signed share movements from that quantity to obtain the opening balance. Add both balances as `stock` elements on the security, keeping the existing mutations. The closing checkpoint uses **1 January of the following year** because the model measures a balance at the start of its reference date. For example, an opening balance of 4 units and purchases of 6 units yield these checkpoints for 2025:

```xml
<stock referenceDate="2025-01-01" mutation="false" quantity="4" quotationType="PIECE" balanceCurrency="CHF"/>
<stock referenceDate="2026-01-01" mutation="false" quantity="10" quotationType="PIECE" balanceCurrency="CHF"/>
```

Include holdings and currency accounts with no activity, check each closing cash balance and the annual interest, and review any corporate actions or `Kosten` deductions. Swissquote can book a dividend as one unit representing the total payment. Use the actual holding or a matching notice for its share count. Some cash movements can be capital repayments. Preserve the broker labels for review. For the calculation command below, pass `--config "$TAX_DIR/config.toml"` if the XML needs your name and canton.

### Alternative for complete account history

If the CSV covers **all activity from an empty account** through the end of the tax period, add `--swissquote-from-inception` to the import command. Write its output to `"$TAX_DIR/prefill.xml"`. The importer then reconstructs opening and closing holdings, including positions bought in earlier years. Review any listed bookings before calculating the PDF.

## Get the tax year's Kursliste

Skip this step if your prepared folder already contains `kursliste/kursliste_2025.xml` or `kursliste/kursliste_2025.sqlite` for the example year. A price list supplied with a personal prefill may contain only the securities in that portfolio. For a new account or year, download the latest **Initial** export for the tax year at [ESTV ICTax downloads](https://www.ictax.admin.ch/extern/en.html#/xml). Unzip the archive and put `kursliste_YYYY.xml` inside `"$TAX_DIR/kursliste/"`. For a full-size export, convert it once for faster lookups:

```sh
uv run --locked opensteuerauszug kursliste convert "$TAX_DIR/kursliste/kursliste_$YEAR.xml"
```

## Generate the eTax PDF

With a reconciled `prefill.xml` and matching Kursliste, run:

```sh
uv run --locked opensteuerauszug process "$TAX_DIR/prefill.xml" \
  --raw-import --importer swissquote --tax-year "$YEAR" \
  --phases calculate --phases validate --phases render \
  --kursliste-dir "$TAX_DIR/kursliste" --tax-calculation-level kursliste \
  --output "$TAX_DIR/Swissquote-$YEAR-eTax.pdf"
```

Import **`Swissquote-YYYY-eTax.pdf`** using the electronic tax statement import in your canton's tax software. Check the imported securities, cash, income and withholding before submitting. Generating the PDF runs locally. The command does not send your records to Swissquote, GitHub or the tax office.
