# Swissquote transaction import

Export all transactions for one eTrading account through the last day of the tax period. The importer reads the German semicolon-delimited CSV (UTF-8 or Windows-1252). Use local paths outside the public repository for source files and output.

### Import a single tax year

```sh
opensteuerauszug process /path/to/transactions.csv --importer swissquote \
  --tax-year 2025 --phases import --xml-output /path/to/draft.xml
```

This produces an editable transaction draft. Trades, share distributions and redemptions appear as changes in quantity. Opening and closing security quantities remain unknown. The last running cash balance in each active currency supplies its period-end balance, assuming the export covers the full period. A currency or security without activity may be absent. An annual statement PDF is optional for checking the figures. Add `--swissquote-confirmation /path/to/dividend.pdf` for a German CHF dividend notice itemizing Swiss withholding. Repeat the option for additional notices.

### Use a complete account history

If a single export starts with an empty account and contains every transaction through the end of the requested period, add `--swissquote-from-inception`. Earlier share movements supply the opening positions. Earlier cash balances carry forward even for currencies without activity during the tax year. Use the flag only when the complete history is known. Without it, use the import phase alone, since calculations require position balances.

### Review the draft

- Swissquote can book a dividend as one unit at the gross cash amount. The importer reconciles quantity times price with net plus costs and takes the actual share count from a matching confirmation when available.
- A confirmation must match exactly one dividend by ISIN, value date, currency, gross and net. Its itemized Swiss withholding must equal the CSV deduction. Other dividend deductions are recorded separately for review.
- Stock dividends contribute shares. Cash entries labelled `Rückzahlung` or `Capital Gain` are preserved with their original labels for review against the corporate-action notice. The CSV alone does not establish their tax treatment.
- Interest appears on its currency account. Custody fees, card payments, transfers of cash and FX legs affect the running cash balance. The importer makes no expense deduction for custody fees. Security categories start as `OTHER`; check the security master data when valuing the positions.
- An unrecognized booking or inconsistent cash ledger reports its CSV row. Unresolved corporate actions or deductions allow a draft and stop automatic calculation. Check opening positions, closing values and payment classifications before continuing from an edited draft.
