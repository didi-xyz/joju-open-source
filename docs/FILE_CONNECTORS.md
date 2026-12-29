# Connect a receipt folder or export a report

**Check the destination before connecting a folder.** Source checkout links point to the hosted service. For a private installation, open `/api-docs/connectors/files.md` on your own server. Download [joju_files.py](https://joju.ch/static/api/joju_files.py) from the installation that issued your key. Check the `RECEIPTS` and `REPORT` URLs before giving the script access to files.

Run the downloaded script locally with Python 3.11 or later and `python -m pip install requests` in a virtual environment. The script runs once. It reads only the selected folder or label and leaves source messages and files in place.

## Access

Choose a dedicated private folder for one company. Restrict who can add files or view reports. Use a separate account or provider app with the narrowest access you can grant. Provider permissions can extend beyond the selected folder.

An administrator creates a Joju key under **Settings → API keys**. Keep credentials in a secret manager. Inject only the required environment variables for each run. Keep them out of shell arguments, logs and shared files.

| Operation | Environment variable | Access |
|---|---|---|
| Receive documents in Joju | `JOJU_RECEIPT_KEY` | Upload receipts only |
| Export a Joju business report | `JOJU_REPORT_KEY` | Business reports |
| Gmail | `GOOGLE_ACCESS_TOKEN` | [Gmail read-only](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/list) |
| Google Drive | `GOOGLE_ACCESS_TOKEN` | [Drive file access](https://developers.google.com/workspace/drive/api/guides/api-specific-auth) for items shared with the app, or read-only Drive access for receipt imports |
| Outlook | `MICROSOFT_ACCESS_TOKEN` | [Delegated Mail.Read](https://learn.microsoft.com/en-us/graph/api/message-list-attachments?view=graph-rest-1.0) |
| OneDrive | `MICROSOFT_ACCESS_TOKEN` | [Files.Read](https://learn.microsoft.com/en-us/graph/api/driveitem-list-children?view=graph-rest-1.0) to import or [Files.ReadWrite](https://learn.microsoft.com/en-us/graph/api/driveitem-put-content?view=graph-rest-1.0) to export, both delegated |

Obtain a current OAuth access token through your authorized [Google](https://developers.google.com/identity/protocols/oauth2) or [Microsoft](https://learn.microsoft.com/en-us/graph/auth-v2-user) client. The script does not perform login or refresh credentials. For unattended use, have your scheduler supply a fresh token on each run. Microsoft connections use the signed-in user's mailbox or default drive.

## Collect receipts

Use a provider folder ID or a dedicated Gmail label ID. Start with a folder containing sample documents. Replace the example ID below. Choose `drive`, `onedrive`, `gmail` or `outlook`.

~~~sh
python joju_files.py receipts --source gmail --folder Label_123
python joju_files.py receipts --source gmail --folder Label_123 --state studio.sqlite3 --apply
~~~

The first command lists eligible documents before local duplicate filtering. Preview reads provider data, including Gmail message parts, without contacting Joju or writing a cache. The second command sends up to 20 files to Joju and records successful transfers. Verify results under **Receipts** before scheduling. Each file arrives for review. No expense is booked.

- Use PDF, JPG, PNG, HEIC, HEIF or WebP, one receipt per file, at most 12 MB. Keep subfolders, shared links, native Google documents, embedded messages and inline graphics out of the intake folder. Only direct attachments or files are supported.
- The upload includes the file bytes and a generic filename. The content may still include personal information. Joju processes automated uploads locally on the Joju server.
- Keep a separate SQLite state file per company and source. The default path is `~/.joju-receipts.sqlite3`. It stores hashes of document identifiers and versions. Joju also recognizes duplicate file content. Removing the state file may re-import receipts that you deleted.
- The script reads up to 20 pages per listing. Move completed mail or files to a separate archive periodically. Only Microsoft-hosted HTTPS download locations on the supported domain list are accepted.

## Export a report

Select `drive` or `onedrive` and a private destination folder. Choose `pdf` or `xlsx`. Use a single currency. Business reports exclude payroll and receipt files.

~~~sh
python joju_files.py report --destination onedrive --folder FOLDER_ID --start 2026-11-01 --end 2026-11-30 --currency CHF --format xlsx
~~~

Preview checks the folder for a matching filename. Append `--apply` to retrieve and transfer the report. The connector skips an existing name. Move the previous export before generating a revised report. Avoid simultaneous jobs for one folder because Google Drive permits duplicate filenames. Reports larger than 5 MB on Google Drive or 32 MB on OneDrive require a shorter period.

Exit code `0` indicates completion, `1` indicates an interrupted transfer and `2` indicates receipts needing manual review. On failure, check the destination and credentials before retrying. A successful preview does not verify write access. For temporary suspension use **Automations → Pause**. To disconnect permanently revoke the Joju key, provider authorization and any scheduled job.
