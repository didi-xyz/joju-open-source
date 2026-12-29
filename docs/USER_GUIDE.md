# Using Joju

Links below assume the [local Compose installation](../SELF_HOSTING.md) on port 8000. For another installation, use your own server address and its `/api-docs` portal.

**Try the demo** opens a private sample company for up to 30 minutes in the current browser session. Try a monthly payslip for Anna Muster or enter hours for Luca Rossi. Explore recurring expenses, reports and invoice archiving. Use sample data only. Uploads, OCR, bank imports, sending mail, public links, team access and API keys require a real account.

Exiting the demo or choosing **Create account** removes the sample company. Abandoned sessions lose access at expiry. Each new demo clears up to 20 expired workspaces. To clear all expired demos immediately, run `python -m flask --app app demo purge`. The public trial works with `DEMO_MODE=false`. Keep the shared development seed disabled in production.

## Make a free, one-off invoice

The [free editor](http://127.0.0.1:8000/free) opens a blank invoice even when you are signed in. Enter the sender and customer, check the invoice number, add your items and choose **Download PDF**. Use **Add details** for addresses and **Design** for a logo. **Start over** resets the form. Guest numbering starts at 0001 every time.

Guest previews and PDFs are processed in memory on the server. These requests do not query the account database or create saved customers, drafts, catalog entries or uploads. The editor does not put invoice data in browser storage. A selected guest logo stays in the browser until download. Keep the downloaded file before leaving the page. A session cookie supports form protection, and rate limits apply. If you operate the server, disable request body logging and disk buffering for the guest endpoints in proxies and monitoring tools.

## Choose a language and format

The free editor starts in a supported browser language. Use the header selector for English, German, French or Italian. Switch languages without resetting a guest invoice. In a saved workspace, **Settings → Business profile** puts country, language, currency and date format together. Switzerland is listed first, followed by country names in the selected language. Registration suggests a supported currency based on the business location. Only Swiss businesses with a Swiss sender address can enable QR-bills. A change of country affects drafts and preserves existing issued documents. Billing dates and report periods use Europe/Zurich.

The homepage shows general information by default. To highlight Swiss QR invoices for visitors in Switzerland, enable `TRUST_PROXY` and set `TRUSTED_COUNTRY_HEADER` to a country header that your reverse proxy overwrites on every request. Keep the app behind that proxy. The location hint does not change permissions or an existing company profile.

Each invoice and quote has its own language, currency and date format controls. Choose among 15 currencies and DD.MM.YYYY, DD/MM/YYYY, MM/DD/YYYY or YYYY-MM-DD. Check prices when changing currency. Joju does not convert amounts. A native date picker may follow the device language while editing.

## Start a workspace

After you verify your email, **Invoice setup** lets you confirm your company name, address, currency and optional IBAN. Swiss businesses can also enable the QR payment section. **Save** opens your dashboard. **Save and create invoice** opens your first draft. If you choose **Skip for now**, you can return to setup from the empty dashboard or change your details in **Settings**.

For a forgotten workspace password, select **Forgot password?** at sign-in. Enter the emailed code in the same browser within ten minutes and choose a new password. A reset signs you out of previous sessions. Accounts created exclusively through a sign-in provider use that provider for recovery. The separate Joju owner panel has its own credentials and MFA.

## Create an invoice in your workspace

When billing a returning customer, open **Customers**, choose the customer and select **New invoice** or **New quote**. The draft starts with the saved billing details and currency. Invoices use the customer's payment terms and quotes use the company's validity period.

1. Choose **New invoice**, then search by customer name, contact or email. **New customer** creates a reusable record. The pencil edits only the current billing snapshot.
2. Choose **Add item**, then type a name. Use the arrow keys and Enter to select a saved item. You can also type a custom line or choose **Create product or service**. Enter in the price field adds the next line.
3. The trash button removes a line immediately. Use **Undo** within 12 seconds to bring it back. The sliders open description, unit, discount, tax, catalog save, move and copy controls. Select **More options** beside the dates for the title, payment terms and PO reference.
4. The editor and the live preview sit side by side. On mobile, switch between **Details**, **Design** and **Preview**. The company name opens sender details for this document. Under **Design**, choose Swiss, Modern or Classic, an accent or exact hex color, typography, paper size, logo placement and width, footer and visible fields.
5. Edits save automatically. Ctrl+S or Cmd+S saves immediately. Open any draft in **Invoices** to continue. **Download PDF** also works for incomplete drafts. **Finalize** locks the financial details and opens the document for delivery, sharing, payment and correction.
6. To reuse prior work, choose the copy icon in the invoice list or **Duplicate** on a document. Issuing a correction cancels its original and preserves the audit history. Documents with recorded payments cannot be cancelled or corrected without a separate reconciliation process.

On phones, the main tabs are **Invoices**, **Receipts**, **Statistics** and **More**. The new invoice button is at the top. The tabs adapt to granted areas. Open **More** to reach projects, quotes, customers, products, payments, the dashboard and settings, or to switch companies.

Under **Settings**, Business profile controls sender details and regional preferences. Invoicing holds numbering, terms, payment defaults and optional Swiss QR. **Quotes** has its own prefix, next number, validity, notes and conditions. Both series start at 0001. Changing a prefix keeps the counter. Advancing a number skips the intervening values permanently. Branding controls document appearance. Administrators can also invite the team and manage API keys. Existing document snapshots stay unchanged.

Switch light and dark mode with the sun or moon in the header. Joju follows the device setting until you make a choice, which this browser remembers. PDF previews stay on white paper.

With Swiss QR enabled, every design uses a full-size 105 mm payment section. When the notes and payment details are short, joju places them beside the totals. If a second page is needed, joju checks whether tighter spacing will fit the invoice on one page. Longer invoices can still span several pages. Use the downloaded PDF to check pagination.

## Archive or delete an invoice or quote

Choose **Archive** to clear a document from the active list. Use **Restore** to bring it back. Archiving leaves shared links active.

**Delete** permanently removes a draft created in the app, including its attachments, and releases linked time entries. API drafts, issued documents and cancelled documents go to **Trash**. This revokes public links and preserves accounting history. Issued totals and payments stay in reports. In the app, only administrators can move issued or cancelled documents to or from Trash.

## Apply more than one tax

In **Settings → Tax rates**, give each rate a name and percentage. Check the rates to use together by default. The first rate starts selected. In **Products & services**, keep the company defaults or select the taxes for that product. In an invoice or quote, open the sliders beside an item to change its selection. You can also enter a custom rate or use 0 to remove all taxes. Each chosen tax is calculated on the same amount after discounts and listed separately on the document. Saved lines keep their names and rates even if a default is removed.

## Create a payment reminder

On an issued invoice with a balance, select **Create reminder** or the bell in the invoice list. Review the deadline, edit the letter and enter an optional fee. The suggested deadlines allow 10, 7 and 5 days respectively, counted from today or the later existing deadline. These are editable defaults. Joju sends nothing automatically.

Each stage saves one letter in the invoice language, with the original number and a snapshot of the balance. Fees accumulate separately from the original sale. Payments reduce the principal first, then fees. The invoice PDF keeps the original charges. A later payment leaves the earlier reminder PDF unchanged. Statistics group fees with the associated invoice by issue date. The CSV lists fees separately and the ZIP includes a reminders folder.

## Find and correct payments

Select **Outstanding**, **Overdue** or **Received** on the dashboard to see the invoices behind each total in the selected currency. These views include issued invoices in all folders. **Payments → Unpaid invoices** lists open balances across currencies with the earliest due date first. Partially paid invoices appear in both the outstanding and received views.

If a manual payment was recorded in error, a workspace administrator can open the invoice and select **Correct entry**, enter a reason and confirm **Reverse entry**. The original payment stays in the history. Joju adds an offset for the full amount dated today in Zurich and recalculates the balance. Record the right payment separately if needed. This action does not send money or make a refund. Bank imports follow the bank reconciliation workflow.

## Reconcile bank payments

1. Use a company account you are authorised to reconcile. You need write access to **Payments** and **Invoices**. The public demo cannot import statements. For automation, create a dedicated reconciliation key and follow the [API guide](../API.md).
2. Check **Settings → Invoicing → Bank details**. If your invoices use a QR-IBAN, ask the bank for its linked regular IBAN and enter it under **Statement IBAN**.
3. Export a detailed CAMT.053 statement or CAMT.054 credit notification from your bank. In **Payments → Upload statement**, choose the original XML file. You can preview the [synthetic example](../app/static/api/camt-example.xml) in a test workspace using its example IBAN. It represents CHF 100 for invoice 0001. Never post test entries in live accounts.
4. Review the matches, partial payments, possible duplicates and unmatched credits. Joju uses structured QR or ISO creditor references. Use **Choose invoice** to assign a payment manually in the same currency. For an overpayment, explicitly select the row to apply only the balance due. Handle the excess separately.
5. Choose **Confirm selected** to post the payments together. A reversal must link to the full original bank credit. Use **Import history** to review confirmed imports. Joju saves the reconciliation details at confirmation and excludes the XML file, payer names and free-text bank notes from history.

Joju reads booked credits and reversals following the [SIX Swiss Payment Standards for cash management](https://www.six-group.com/dam/download/banking-services/standardization/sps/ig-cash-management-sps-2026-en.pdf). It supports the current `.001.08` and legacy `.001.04` layouts and compatible CAMT.053/.054 namespaces. Use one UTF-8 XML file of up to 5 MiB and 2,000 eligible transactions. Several statements may share a file if the IBAN and currency match. For collective bookings, include individual amounts or use the separate CAMT.054 breakdown. Pending entries and ordinary debits are skipped. Currency conversion, archives, external entities and DTDs are unsupported.

## Include a contract or timesheet in the PDF

Open **Attachments** on a saved invoice or quote draft. Select PDFs or photos in the order you want them included. New files have **Append to PDF** enabled. Choose **Preview** next to a file or tap the paperclip in the preview toolbar. The editor and document detail view show the included pages in order, loading as you scroll. Choose **Preview full PDF** to check the final page breaks before finalizing. Each selected attachment starts on a new page after the main document, including any Swiss payment section. Existing attachments from earlier versions stay separate unless you enable them on a draft.

Included pages always use portrait A4, even if the main document uses US Letter. Landscape and square content is centered and scaled proportionally. PDF text remains searchable when the source contains a text layer. The file link on the draft downloads the stored attachment separately.

The same PDF is used for downloads, printing, shared links, invoice ZIPs, API downloads and local email drafts. Anyone with the shared link can see all included pages. Unchecked files remain separate attachments in the downloadable email draft and the device share sheet. Remove confidential files before sharing. Receipts for payments stay separate.

**Send through your company mailbox.** Choose **Send email** on an active issued invoice or quote, or use the email button in the document list or customer history. For the latest unpaid reminder, use **Email reminder**. Joju fills in **To** when the document has a customer email. Otherwise the cursor starts in the empty field. Type one address for this message only, or choose **Use saved address** to restore the original. Check **From**, **To**, the subject, message and attachments, then select **Send now**. In the editor, **Share → Prepare email** opens the composer after finalizing. Finalizing by itself sends nothing.

**Share another way.** With no mailbox, **Share** opens the device’s app picker where supported. Use the arrow beside the main button or **Other sharing options** for alternatives. An unsent **.eml** draft includes the PDF and separate files. Open it in a compatible mail app to send. On saved documents you can edit the subject and message in Joju first. The email-app shortcut opens a message without attachments, so attach the files yourself. Local sharing never marks a document sent or creates a public link. Use **Mark as sent** after sending outside Joju.

Use static PDFs or JPEG, PNG, HEIC or WebP photos. Up to 10 files are allowed, 15 MB each, 40 MB combined after processing and 32 megapixels per photo. PDFs may have up to 250 pages each and 500 attachment pages in total. For forms and signed documents, export a print-ready copy with all required markings visible. Retain the signed original separately. Merged pages do not carry digital signature verification. Email has a separate 17 MB limit on the combined files before encoding.

## File your purchase receipts

1. Open **Receipts** in a signed-in company. Choose **Upload** for one or more files, drop them into the page or use the camera button on a touch device. Use one receipt per file. Supported formats include JPG, PNG, HEIC, WebP and unlocked PDFs of up to 12 pages. The limit is 12 MB per file and 32 megapixels per photo.
2. joju reads the merchant, purchase date, currency, total and VAT amount and suggests a category. The purchase date determines the year and month automatically. Files with incomplete or conflicting information go to **Unfiled**. Open a row to compare the scan with the proposed values and make changes. Year and month are enough for manual filing. Leave the exact day blank if unknown.
3. **Export** downloads an Excel index or a ZIP with the index and the unchanged originals in year/month folders. Select a year, a custom date range, all years or just unfiled documents. A month-only record is included whenever the dates overlap its month. Unfiled documents are included in all years and excluded from date ranges. Archived receipts are excluded. Download an original at any time from its detail view.

The original uploader appears in receipt details and the Excel index for administrators and bookkeepers. With multiple uploaders, the **Employee** filter narrows the list, counts and exports. Limited staff can see only their own uploads.

A readable **Purchase date** appears even if other details need review. For an older unfiled receipt that lacks a date, open it and choose **Look for the date again**. Recognition runs locally and suggests a date. Confirm or correct the date and save. Month-only filing still works. Items in Unfiled stay outside date-range exports until filed.

The database stores the original upload and a SHA-256 digest for each receipt. Identical files are detected within a company, including its archive. Archiving is reversible. To permanently remove a receipt, open it and choose **Delete → Delete permanently**. Administrators can delete company receipts. Staff with receipt access can delete their own uploads. Bookkeepers have read-only access. Deletion removes the original and its details and keeps an audit trace with the receipt ID. Older exports and backups can still contain copies. Backups need to cover these files. Use a private account for real documents. Anyone who signs in to the shared demo can see its uploads.

Local recognition uses the PDF text layer and bundled RapidOCR models on the server. No cloud credential is necessary. To offer OpenAI recognition, set `OPENAI_API_KEY` on the server and restart it. The default `RECEIPT_MODEL` is `gpt-4.1-mini`. An owner must then opt in under **Receipts → Recognition settings**. This sends rendered images of up to the first three pages of each new receipt to the [OpenAI Responses API](https://developers.openai.com/api/docs/guides/images-vision) with `store=false`. If the call fails, local recognition takes over. Longer PDFs require review. Review extracted amounts before bookkeeping.

## Create a payslip

1. **Set up each employee once.** For a Swiss company, open **Payroll → Add employee**. On a phone, find Payroll under **More**. Enter a name and monthly salary or hourly rate in CHF. Save the usual hours, deductions, recurring allowances and reimbursements. You can also save the address, employment dates and PDF language. If you enter an AHV number, it appears on the employee’s PDF. Employee records are separate from logins.
2. **Choose the employee and period.** In **Payslip**, pick a month or choose **Custom dates**. Check the hours for hourly staff. For a partial month, enter the actual pay for that period. Use **Adjust this payslip** for changes. **Save as employee defaults** updates recurring pay settings. Hours worked, bonuses and notes apply only to this payslip. Switching months restores the saved settings.
3. **Check the payout.** Choose **Create PDF** or **Share**. Check the recipient before sharing a confidential payslip. **History → Reuse** lets you edit and regenerate a payslip. Identical copies share a history entry. Creating a PDF does not book an expense, send email or move money.

Under **Pay & deductions**, add fixed CHF deductions or percentage rates. Custom percentages use gross pay. Under **Allowances & expenses**, save recurring amounts. The optional 13th salary adds one twelfth of base pay per payslip. For hourly staff, Joju calculates vacation and public holiday supplements separately on hours × rate. Enable these only where applicable and review the amounts for each period. Enter a one-off 13th salary as a bonus if it has not already been included.

## Record monthly payroll expenses

For eligible full months in 2026 or 2027, select **Review & record expense** and confirm the figures. Start with the earliest month in each year. **Month** supports group review and ZIP downloads for up to 100 people. For other periods, the PDF uses the amounts and rates you supply without automatic proration or insurance ceilings.

Only one active statement per employee and month counts toward expenses. To correct it, open **History**, void the statement with a reason and issue a replacement. Work backwards from the latest finalized month of that calendar year. Previous versions remain marked as void. Archive employees who leave to keep their history.

The standard calculation uses [Swiss social insurance contribution tables](https://www.ahv-iv.ch/de/Formulare/Diverse-Listen/Synoptische-Tabelle-Beitrags-und-Pr%C3%A4miens%C3%A4tze). Employee and employer each pay 5.3% AHV/IV/EO and 1.1% ALV on their respective bases. The [ALV ceiling](https://www.ahv-iv.ch/Portals/0/Documents/Merkblaetter/Gruppe_2/2.08_d.pdf) is CHF 148,200 per year, prorated over recorded employment months on a 30/360 basis. Review any missing prior months and special cases with your payroll specialist. AHV and ALV use cumulative rounding to CHF 0.01.

Joju applies the configured sickness and additional employer rates to base pay, regular pay supplements, vacation and public holiday pay, the 13th salary and bonuses. It uses the insured base for non-occupational accident insurance. Review plan-specific caps, pension, employer charges, exemptions and the actual [tax at source](https://www.estv.admin.ch/de/quellensteuer) with your fiduciary. Enter the correct amounts for each month. Annual salary certificates, tax filings and Swissdec submissions are outside this workflow.

## Record business expenses and compare results

- In **Expenses**, record a purchase or schedule costs monthly, quarterly or yearly. For example, enter rent once and set its first due date. Dates such as the 31st move to the last day of shorter months. Change or stop a schedule from a chosen occurrence to preserve earlier months.
- For a one-off expense or one date in a recurring schedule, take a photo, choose **Photo or PDF** or pick **Saved receipts**. Uploads are read locally on the server and saved in **Receipts** even if you cancel. Check the suggested date, amount, currency and VAT before saving the expense. Where offered, **Update the receipt with these details** copies your corrections to the receipt. Each receipt can be linked once.
- In **Statistics → Income & expenses**, choose a date range and currency. Compare issued sales and reminder fees with costs by month and category. The A4 PDF summarizes results and Excel includes the supporting entries. VAT appears separately when recorded. Missing VAT leaves an expense at gross. Scheduled costs in future periods are projections.
- With payroll access, each month shows one CHF payroll cost at month end. It includes gross salary, allowances, employer contributions and reimbursements. Voiding removes the cost. Avoid entering salary payments and reimbursements twice. Keep any family fund settlements separate.

These are management reports based on document and expense dates. They do not establish bank cash flow, double-entry annual accounts or a VAT return. Reconcile the figures against your books before filing.

## Give someone access

Open **Settings → Team & access**, enter the email address, choose an access level and send the invitation.

- **Bookkeeper** grants read-only access to company history across all years, including downloads of invoices, customer information, receipts and time reports.
- **Staff member** grants the selected areas only. Receipts covers personal uploads and exports. Projects & time covers active project names and personal time entries. Customers includes the customer Excel export. Statistics includes invoice exports. Grant Invoices and Payments together to let staff record payments. Invoice and quote staff can add a new customer or search active contacts from a draft. Type at least two characters to see up to eight matches. Changing billing details on the document leaves the saved customer unchanged. Company bank details and payment instructions are read-only for these staff. Grant Customers for directory management and export, or Products & services for the product catalog.
- **Administrator** grants full company access, including confidential employee records and payroll, invitations, other invited users’ access and API keys. The original owner is protected.

Only administrators and staff explicitly granted **Employees & payroll** can see salaries or payroll totals. Bookkeepers can read expenses and reports without salary data. Staff with **Expenses** can manage costs and attach their own uploads from Expenses. Add **Receipts** for access to their other uploads. Grant both **Statistics** and **Expenses** to view or export the income and expense report.

Use the account menu to switch companies. Changes to active grants apply on subsequent requests. Removing time access stops a running timer and saves the elapsed time. Removing administrator rights revokes that person's company API keys and outstanding invitations. Revocation blocks future access. Previously downloaded files remain with their recipients.

Automatic delivery uses the SMTP and public HTTPS settings below. Without mail delivery, joju shows a private one-time link. Send it only to the intended person. For an unregistered address the first recipient to redeem the link can create the account. Links expire in seven days and reinviting an address replaces the previous pending link. A loopback address works only on the computer running joju.

## Track time and invoice a project

1. In **Projects**, create a project with a name, an optional customer label and a budget in hours. Active projects are available to all staff with Projects & time. Paused or completed projects remain in company history.
2. Choose a project, mark the entry billable if appropriate and start the timer. The timer survives reloads. Stop it or enter a date and duration manually. Both **1:30** and **1.5** mean 90 minutes. Administrators can assign manual time to an active team member with time access. A personal timer stays with the person who started it.
3. Administrators can filter the time history by project, employee and dates. The Excel export includes internal notes. To bill a customer, select a project and choose **Create draft invoice**. Enter the hourly rate and VAT. You can include a PDF timesheet with total hours per day. Select the employee option to show hours per day and person to the customer. Names are hidden by default. Internal descriptions stay private.
4. The draft combines the selected unbilled hours in one line. Linked entries are locked to prevent double billing. Check that the customer address, quantities, prices and attachments are correct before issuing. The project customer label is a starting point for billing details.

## Connect another application

Administrators can create and revoke keys under **Settings → API keys**. Copy the secret when shown. Give each key one purpose.

- `invoices` creates drafts and retrieves its own invoices and PDFs. Issuing and archive management are separate optional permissions.
- `bank` reads customer names, balances and import history and posts payments and reversals company-wide.
- `expenses` reads monthly expenses and creates single or recurring costs.
- `reports` exports income and expense reports in PDF or Excel. Both expense and report keys exclude payroll and receipt links.
- `payroll` generates confidential PDFs for any employee of a Swiss company. Find the numeric ID under **Address, language and dates** in the employee editor. [Send the ID and dates](../API.md#payslip-pdfs) to reuse the saved settings. API downloads omit the employee’s AHV number and do not create history entries or book expenses.

The public footer links to [API documentation](http://127.0.0.1:8000/api-docs) in four languages. See the [API guide](../API.md) for examples, idempotency keys and retry behavior.

### Automations and approvals

Owners can open **Invoices → Recurring** or select **Recurring invoice** on an issued invoice. Choose the first date and repeat every 1, 3, 6 or 12 months. Each schedule defaults to drafts. Automatic issuance is a separate decision and sends no email. The scheduler preserves the anchor day across short months and generates at most one document per source per month. After a pause it skips missed periods. **Automations** contains schedules, review tasks, recent activity and an emergency pause for jobs and API connections.

### Company delivery and reminders

Use **Settings → Email** to connect a mailbox by its full email address and SMTP app password. Login is tested before saving. The provider must support authenticated submission with a public IPv4 endpoint and a valid certificate, using implicit TLS on 465 or STARTTLS on 587. Use the email address as the username. Providers requiring OAuth-only login need a separate integration. Credentials are encrypted per company with a key derived from the stable installation secret or a separate `MAILBOX_KEY`. Provision and back up the chosen key securely before enrollment. Replacing it requires mailbox reconnection. Never put mailbox credentials in logs, issues or chat.

Use **Add mailbox** for each additional sender. Each connection needs its own verified SMTP login. With more than one connection the composer shows a **From** menu. The default mailbox handles automatic reminders and payslips. Choose another default before removing the current one. Templates and staff permissions apply to all connected mailboxes.

Admins can allow document editors to send through the connected mailboxes. Changing **To** never edits the customer, updates the invoice, redirects automatic reminders or changes a quote’s signer. Joju rechecks the sender, document version and delivery history before submission. A private viewing link is optional for invoices. Quotes awaiting a signature include a review link by default. You can clear it before sending. Reminders are PDF only. Payslip delivery requires separate administrator confirmation of the address in the saved employee snapshot. The platform’s verification mailbox never sends business documents.

For automation, see [Send an invoice](http://127.0.0.1:8000/api-docs#send-invoice) and the [agent guide](http://127.0.0.1:8000/api-docs/agents.md). Choose **Custom access → Invoice email preset** for the delivery settings, preview and send operations. Grant the company-wide submission history separately when needed. Keep keys on your server. A local email draft needs no SMTP connection.

Use **Settings → Email → Email templates** to edit the subject and message for invoices, quotes or reminders. **Insert field** adds `{customer}`, `{company}`, `{number}`, `{title}`, `{due}`, `{balance}` or `{total}` at the cursor. Preview with sample data before saving. Blank fields use the document’s language and adapt to its payment status. Custom wording stays in the language you write. Edits made while sending apply to that message only.

For each sent or viewed unpaid invoice, enable **Automatic reminders** and set a delay and final level. Joju can send up to three zero-fee reminders. The delay starts again at each new deadline. Keep payments current. An overdue reminder may be due immediately. A paid, cancelled, archived or superseded balance stops the planned send. Failed or uncertain submissions stop automatic escalation. Confirm provider status before retrying. An accepted message reached the SMTP server. A recorded link visit may come from a mail scanner. Neither proves that a person read an attachment.

**Share for signature** produces an expiring, revocable private link. On an eligible quote the recipient enters their name and email and confirms consent. Joju keeps the original PDF, its SHA-256 digest, the signed response and time. Link possession and typed details are the only identity evidence. For independently verified signatures use a dedicated service.

**Ask Joju** answers supported questions about the current company and explains features using local rules. It observes staff permissions, sends no chat to an external model and clears the conversation on close. **Privacy & contact** shows the operator information published by the MFA-protected platform owner at `/admin/privacy`. Review entries there and configure accurate contact information before relying on this as a public disclosure.

The production Gunicorn hook runs a check after 30 seconds and every 15 minutes thereafter. PostgreSQL serializes competing checks. Each eligible workspace is processed in a separate transaction. Paused companies and temporary demos are skipped. The scheduled check also removes expired proposal payloads and OAuth grants. Set `JOJU_SCHEDULER=0` to disable the embedded check. For manual draft preparation use `python -m flask --app app automations run`. Opening the inbox also checks for due drafts.

Use [the local automation lab and MCP setup](../API.md#automations-and-ai-assistants) to test with an isolated database. Read the [OAuth setup](MCP_OAUTH.md) before enabling the optional ChatGPT callback. Receipt, bank, file and shop importers run on customer-controlled machines. No mailbox, provider account or external billing is provisioned by installing Joju.

## Review statistics and download invoices together

Open **Statistics**, choose a period or enter both dates, select a currency and press **Apply**. The default covers the last 90 days. Both endpoints are included and the filter uses invoice issue dates. Totals, the activity chart, payment status and the invoice table use current payments and balances on those invoices. Statistics keep currencies separate and exclude cancelled invoices.

Choose **Export** for a ZIP of individual PDFs or a CSV with ISO dates. The export initially covers all currencies in the selected period. You can narrow it to one currency and optionally include cancelled invoices. The count updates before you download. Drafts and quotes are excluded. Large ZIP files stream one invoice at a time.

The export dialog also links to receipt exports with the dates already filled in. For contacts, use **Customers → Export to Excel** to download all active customers, including their billing addresses, contact details, tax IDs, currency and payment terms.
