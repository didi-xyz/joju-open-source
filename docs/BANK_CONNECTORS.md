# Check CAMT statements and Stripe payments

**Check the destination before importing.** If you are reading a source checkout, the links are examples for the hosted service. For a private installation, open `/api-docs/connectors/payments.md` on your own Joju server.

[Download joju_reconcile.py](https://joju.ch/static/api/joju_reconcile.py) from the installation that issued your key. Verify the `JOJU` hostname in the download before running it. The source tree contains an unconfigured template. The [bank guide](https://joju.ch/automation-recipes?lang=en#bank) covers both checks.

Run with Python 3.11 or later. If your system lacks IANA time zones, including a standard Windows setup, run `python -m pip install tzdata` for Stripe. Use the private environment of a local process or scheduler for each secret. Create dedicated Joju keys for the selected company. Keep bank, Joju and Stripe credentials out of command arguments, files, logs and chat. Do not combine data from different businesses. The program uses HTTPS to joju.ch and api.stripe.com only. Never publish its terminal output.

## Bank statements

Create a bank reconciliation key in Joju and provide it as `JOJU_BANK_KEY`. This key can record payments. Keep access to the machine and credentials limited to authorized people. Export a booked CAMT.053 or CAMT.054 statement from your bank. The program does not sign in to your bank.

1. Run `python joju_reconcile.py camt statement.xml`. The file goes to Joju for an import preview. Review matching, partial payments, overpayments and reversals.
2. For an ongoing preview, run `python joju_reconcile.py camt ./CAMT --watch` in an open terminal. The watcher checks a dedicated folder once a minute. It sends every regular XML file up to 5 MiB after its timestamp and size have stabilized for one interval. Write files under a temporary extension and rename when complete. Stop with Ctrl+C. It remembers previewed content in memory until restarted. Originals stay in the folder.
3. To record payments, run `python joju_reconcile.py camt statement.xml --confirm`. This starts a fresh review in an interactive terminal. **Read all rows, including selected reversals.** Confirm only if every selected row is correct. Type the exact displayed phrase to record all selected rows. Any other input cancels. To change the selection or resolve ambiguous transactions, use Payments → Upload statement in Joju.
4. Check Payments → Import history after a timeout. A new preview checks duplicates. A stale token or a concurrent balance change requires another review.

Watching never confirms. The server verifies the file, key, account, currency, document versions and selected entries before committing. See the [bank API](https://joju.ch/api-docs?lang=en#bank-imports).

## Stripe, including TWINT through Stripe

Use a [restricted Stripe key](https://docs.stripe.com/keys) with read access to PaymentIntents and Charges. Set `STRIPE_READ_KEY` to that key and `JOJU_ASSISTANT_KEY` to a Joju assistant key with invoice read access. Test with fictional data and an isolated Joju company.

Have your trusted checkout server supply at least one of these PaymentIntent metadata values. Preserve leading zeros.

| Field | Meaning |
| --- | --- |
| `joju_invoice_id` | Internal Joju invoice ID, recommended |
| `joju_invoice_number` | Exact printed number, including any prefix |
| `joju_order_id` | Exact unique order reference stored in the Joju invoice reference field |

1. Run `python joju_reconcile.py stripe --days 7`. It pages through [PaymentIntents](https://docs.stripe.com/api/payment_intents/list) **created** within the last seven days. Choose 1–90 days, allowing extra time for delayed payments. A scheduled pull can repeat the same interval. Invoice summaries and Stripe charges are matched locally. The Stripe key never goes to Joju.
2. Check the results against the original charges. The tool accepts one unambiguous active invoice with an exact balance and matching currency. All supplied identifiers must resolve to the same open invoice. It excludes failed, disputed, refunded, uncaptured and partial matches. It only handles CHF, EUR, USD, GBP, CAD, CZK, DKK, NOK, PLN, RON and SEK. It uses the gross charge before fees and the charge creation date in Europe/Zurich. Check delayed captures manually. [Charge fields](https://docs.stripe.com/api/charges/object) and [currency rules](https://docs.stripe.com/currencies) describe those inputs.
3. Optional live use requires a restricted live key and extra Joju permissions for payment reads and payment proposals. Run `python joju_reconcile.py stripe --days 7 --submit` to request owner review. This sends the matched Joju ID, version, amount, currency, date, method and PaymentIntent ID. Repeated runs use the same idempotency key for each intent and connection. Only one proposal per invoice is submitted in a run. A 409 means the data needs review.
4. In Automations → Inbox, verify the PaymentIntent, amount, currency, invoice, date and current refund status with the provider again before approval. Approval records a payment in Joju. It never initiates a transfer. If the same receipt appears in a bank file, reconcile it only once.

[TWINT](https://docs.stripe.com/payments/twint) is identified from the Stripe charge. Direct TWINT accounts, payout matching, fee accounting, automatic chargebacks and refund adjustments are outside this program. Reconcile these separately. Use payment history to check reversals.
