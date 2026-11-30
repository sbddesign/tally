# Connector test fixtures

Fixtures are test data. The Origin column is inferred from the evidence beside it, not confirmed by the authors. The
evidence is one of three kinds: a fee formula or other arithmetic the values satisfy, the record (commit) that created
the file, or inspection only. "Inspection" is a judgement about the values, not proof.

| Fixtures | Origin | Evidence |
|---|---|---|
| `simplefin_accounts.json` | Inferred: written by hand when the SimpleFIN connector was written. | **Originating record:** the file was added in the same commit as the SimpleFIN client and sync engine (2026-08-22). No code to fetch SimpleFIN data existed before that commit. **Inspection:** sequential IDs (`TRN-1001`…, `ACT-…-1/-9/-3`), an "Acme Corp" payroll, a `1234.56` balance, and a card balance equal to the sum of its two rows. The brokerage account is "Example Brokerage" with a round `15000.00`. It was renamed from a real institution's name before publication so it can't be read as anyone's account. |
| `simplefin_transactions_only_dividend.json` | Written by hand to reproduce one defect: a dividend posted on the same day as the reported balance. | **Replaced before publication.** An earlier version carried an observed figure. The current `2000.00` / `3.50` figures and the test expectations derived from them were chosen arbitrarily. |
| `stripe_*.json` | Inferred: built by hand from Stripe's API documentation before the connector had run against any Stripe account. Live acceptance against a test-mode key was still an open step when the connector merged. | **Fee formula:** each charge is a round amount (100.00, 250.00, 300.00, 500.00), and its fee is Stripe's published 2.9% + 30¢ (320, 755, 900, 1480 cents). The payout `85165` is exactly the sum of the listed nets, refund, adjustment and fee. IDs are enumerated (`txn_ch1`…`txn_ch4`, `po_1`). |
| `strike_*.json` | Inferred: built by hand from Strike's API documentation, using the response shapes seen in testing. | Inspection: hand-picked amounts and enumerated IDs. |
| `paypal_*.json` | Synthetic saved responses shaped after PayPal's reporting API specification. | Labelled synthetic when added. Live sandbox acceptance is still open. |
| `bitcoin_*.json` | Recorded from a Bitcoin Core node on **regtest**, a private test network with no real coins. | Regtest-only addresses and `tpub` keys. The descriptor test also uses the published BIP84 "abandon … about" test vector. |
| `filedrop/venmo/` | Inferred: written by hand to exercise the CSV parser. | **Originating record:** added with the filedrop connector and its tests (2026-09-04). That commit describes the fixtures as "canonical, Venmo-style with BOM/CRLF, duplicate rows". **Inspection:** three rows, each an edge case: a quoted note with embedded quotes and a comma, a signed amount with a thousands separator, and an explicit zero. The first two rows also appear in the shipped `example-venmo.rules` documentation example. |
| `filedrop/k401/` | Inferred: written by hand to test statement balances and valuation adjustments. | **Originating record:** same commit as above. **Inspection:** a fictional "Acme Retirement" plan with formulaic IDs (`c-<date>-ee/-er`), round contributions (500.00 employee, 250.00 match), a 12.50 fee, and round balances (10000.00, 13050.00). |
| `filedrop/dup/` | Inferred: written by hand for duplicate-row handling. | Inspection: two 4.50 "Coffee" rows and a zero row. |
| `filedrop_phoenix/` | A synthetic Phoenix wallet export. | Labelled synthetic in `csv.rules`. |

When you add a fixture, write it by hand, generate it, or record it against a sandbox or test network. Never copy
amounts, IDs or names from a real account, even ones you have changed slightly. Add a row here that says where the
data came from and what evidence shows it.
