# Receive purchase receipts by email

**Check the destination before forwarding mail.** A source checkout shows links for the hosted service. For a private installation, open `/receipt-inbox` on your own server. [Open the setup guide](https://joju.ch/receipt-inbox) and download [the Python importer](https://joju.ch/static/api/receipt_inbox.py) from the installation that issued your key.

Run the download on your own computer or server with Python 3.11 or later. Check that `python receipt_inbox.py --help` names your Joju host before supplying mailbox credentials. The download has a fixed upload destination. Download a fresh copy if your domain changes.

For a trusted source checkout, the alternative launcher is `python tools/receipt_inbox.py`. Set `PUBLIC_URL` explicitly in the launcher's private process environment to the installation's exact HTTPS origin, without a trailing slash. It does not read a server's `.env` file. Verify the host with `python tools/receipt_inbox.py --help` before scheduling. Keep this environment under the same access controls as the upload key.

## Set up one mailbox per company

1. Create a dedicated mailbox at your provider. Restrict delivery to trusted addresses at the mail gateway. Use a mailbox with an empty INBOX and keep ordinary correspondence separate. The importer accepts every eligible attachment in that INBOX and does not verify the sender.
2. In Joju select the correct company and open **Settings → API keys → Create key → Upload receipts only**. Keep one key per mailbox. Revoking or pausing it stops uploads.
3. Keep the variables below in the private environment of a scheduled task. Avoid command history, shared files and logs. Use a separate local user or `--state` file for each mailbox.
4. Run `python receipt_inbox.py --start` once to ignore pre-existing messages. Forward one test receipt as an attachment. A [Gmail filter](https://support.google.com/mail/answer/10957?hl=en) or [Outlook rule](https://support.microsoft.com/en-us/outlook/mail/use-rules-to-automatically-forward-messages) can forward selected receipts to this address. Verify which senders and attachments arrive before enabling automatic forwarding.
5. Run `python receipt_inbox.py --check` for a local count, then `python receipt_inbox.py --run` to upload. Check the result in Joju under **Receipts**. Schedule the latter every 15 minutes using the same account. Capture exit codes and monitor stderr.

| Variable | Value |
| --- | --- |
| JOJU_IMAP_HOST | IMAP server hostname over verified TLS on port 993. [Hostpoint](https://support.hostpoint.ch/en/technical/e-mail/frequently-asked-questions/e-mail-settings-at-a-glance) uses `imap.mail.hostpoint.ch`. |
| JOJU_IMAP_USER | Username for this mailbox |
| JOJU_IMAP_PASSWORD | Dedicated mailbox password or app password if supported |
| JOJU_IMAP_TOKEN | Alternative to the password. Supply a current XOAUTH2 access token from your scheduler. Refresh happens outside this program. |
| JOJU_API_KEY | Single-company receipt upload key, only required with `--run` |

On Windows use Task Scheduler to start Python with the full path of the importer and `--run`. On Linux or macOS use a scheduler with the same private environment. The mailbox must support UIDVALIDITY and UIDNEXT. The importer opens INBOX read-only and leaves messages untouched. It stores a hash of the host and user, UIDVALIDITY and the last completed UID in `~/.joju-receipts.sqlite`. Keep that file private. A different mailbox or changed UIDVALIDITY stops processing. If you must reset, review pending messages first and use a new state file with `--start`. Forward any skipped documents again.

## What gets uploaded

Only attachments are sent to Joju with a neutral filename. Message bodies, addresses and subjects remain on your system. Use one unlocked PDF (up to 12 pages), JPEG, PNG, WebP or HEIC per receipt. Inline images, links, nested messages and unsupported attachment types are skipped. Limit each encoded message to 20 MiB, 10 supported attachments and 12 MiB per file. At most 20 messages are checked per run. The receipt key cannot read company data. Recognition runs locally on Joju’s server. The original is stored once per company while the receipt exists, including archived receipts. Review the date, merchant and totals before entering an expense.

## Troubleshooting

* Exit 0 means the batch completed. Any remaining messages wait for the next run.
* Exit 1 means import stopped. Check access and connection. Retry with the same state file. A partly processed message is retried as a whole. Identical files are deduplicated.
* Exit 2 indicates messages requiring manual attention or invalid command options. The importer logs only message UIDs and counts. For unsupported, rejected or oversized mail, review the original and manually upload a corrected file. The importer advances past those messages in run mode.
* To switch off, stop the scheduled task, revoke the receipt key and remove the forwarding rule.

## Direct API upload

Send a single multipart `file` to `POST /api/v1/receipts` with a bearer key of scope `receipt_upload`. No other form fields or query parameters are accepted. Limit 30 uploads per minute per source IP. An accepted file returns HTTP 201 and `{"duplicate":false,"review_required":true}`. An identical existing receipt returns HTTP 200 and `{"duplicate":true}`. The API does not return document details. Retry temporary failures with the original bytes.
