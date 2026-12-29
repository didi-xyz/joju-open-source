"""Import new receipt attachments from a dedicated IMAP mailbox into Joju.

Python 3.11+ with no packages. Start with --start, then try --check, then
schedule --run. See /receipt-inbox on your installation for setup and privacy notes.
"""

import argparse
import hashlib
import imaplib
import json
import os
import re
import secrets
import sqlite3
import ssl
import sys
from contextlib import closing
from email import policy
from email.parser import BytesParser
from http.client import HTTPException, HTTPSConnection
from pathlib import Path

UPLOAD_HOST = "joju.invalid"
MAX_FILE = 12 * 1024**2
MAX_MAIL = 20 * 1024**2
MAX_MESSAGES = 20
SUFFIXES = {"png", "jpeg", "jpg", "heic", "heif", "webp", "pdf"}
MIMES = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp",
         "image/heic": "heic", "image/heif": "heif", "application/pdf": "pdf"}


class InboxError(Exception):
    """Only fixed, credential-free messages can be printed."""


def attachments(raw):
    # Avoid processing enormous part trees, embedded emails or external links.
    if (len(raw) > MAX_MAIL or raw.lower().count(b"\ncontent-type:") > 100
            or raw.lower().count(b"\ncontent-disposition:") > 100):
        raise ValueError
    message = BytesParser(policy=policy.default).parsebytes(raw)
    stack, files = [message], []
    while stack:
        part = stack.pop()
        if part.get_content_maintype() == "message":
            continue
        if part.is_multipart():
            stack.extend(reversed(list(part.iter_parts())))
            continue
        if part.get_content_disposition() == "inline":
            continue
        name = part.get_filename() or ""
        if not name and part.get_content_disposition() != "attachment":
            continue
        extension = MIMES.get(part.get_content_type()) or name.rpartition(".")[-1].lower()
        if extension not in SUFFIXES:
            continue
        data = part.get_payload(decode=True)
        if not data or len(data) > MAX_FILE or len(files) >= 10 or part.defects:
            raise ValueError
        files.append((extension, data))
    return files


def upload(key, suffix, data):
    # Use a fixed HTTPS destination, no ambient authentication or redirects,
    # and an anonymous filename. Never send the envelope, message or subject.
    boundary = secrets.token_hex(24)
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
            f'filename="receipt.{suffix}"\r\nContent-Type: application/octet-stream\r\n\r\n').encode()
    body += data + f"\r\n--{boundary}--\r\n".encode()
    with closing(HTTPSConnection(UPLOAD_HOST, timeout=100, context=ssl.create_default_context())) as conn:
        conn.request("POST", "/api/v1/receipts", body, {
            "Authorization": f"Bearer {key}", "Content-Type": f"multipart/form-data; boundary={boundary}",
        })
        response = conn.getresponse()
        if response.status in (413, 422):
            return "review"
        if response.status not in (200, 201):
            raise InboxError(f"Upload paused at HTTP {response.status}. Check access and retry.")
        result = json.loads(response.read(2048))
        if response.status == 200 and result.get("duplicate") is True:
            return "duplicate"
        if response.status == 201 and result.get("duplicate") is False:
            return "imported"
        raise InboxError("Unexpected upload result. Check access and retry.")


def ok(result):
    status, rows = result
    if status != "OK" or not rows or rows[0] is None:
        raise InboxError("IMAP request failed. Check the dedicated INBOX and retry.")
    return rows


def read_files(mail, uid):
    size = ok(mail.uid("FETCH", str(uid), "(RFC822.SIZE)"))[0]
    match = re.search(rb"RFC822\.SIZE\s+(\d+)", size)
    if not match:
        raise InboxError("Mailbox did not return the message size.")
    if int(match[1]) > MAX_MAIL:
        return []
    rows = ok(mail.uid("FETCH", str(uid), f"(BODY.PEEK[]<0.{MAX_MAIL + 1}>)"))
    raw = next((item[1] for item in rows if isinstance(item, tuple)), None)
    if raw is None or len(raw) != int(match[1]):
        raise InboxError("Incomplete message. Retry later.")
    try:
        return attachments(raw)
    except (ValueError, LookupError, RecursionError, IndexError, TypeError):
        return []


def process(mail, account, state, mode, key):
    ok(mail.select("INBOX", readonly=True))
    validity = int(mail.response("UIDVALIDITY")[1][0])
    last = int(mail.response("UIDNEXT")[1][0]) - 1
    state.execute("BEGIN IMMEDIATE")
    state.execute("CREATE TABLE IF NOT EXISTS inbox(account TEXT, validity INTEGER, uid INTEGER)")
    saved = state.execute("SELECT account, validity, uid FROM inbox").fetchone()
    if mode == "start":
        if saved:
            raise InboxError("Already started. Use --check or --run with this state file.")
        state.execute("INSERT INTO inbox VALUES (?,?,?)", (account, validity, last))
        state.commit()
        print("Ready. Only messages arriving from now on will be imported.")
        return 0
    if not saved or saved[:2] != (account, validity) or last < saved[2]:
        raise InboxError("Missing or changed mailbox. Check the state file before using --start.")
    first = saved[2] + 1
    pending = []
    if first <= last:
        values = ok(mail.uid("SEARCH", None, "UID", f"{first}:{last}"))[0].split()
        pending = sorted(uid for uid in map(int, values) if first <= uid <= last)

    counts = {"eligible": 0, "imported": 0, "duplicate": 0, "review": 0}
    try:
        for uid in pending[:MAX_MESSAGES]:
            files = read_files(mail, uid)
            review = not files
            for suffix, data in files:
                result = upload(key, suffix, data) if mode == "run" else "eligible"
                counts[result] += 1
                review |= result == "review"
            if review:
                if not files:
                    counts["review"] += 1
                print(f"Check message UID {uid} manually in the dedicated mailbox.", file=sys.stderr)
            if mode == "run":
                state.execute("UPDATE inbox SET uid=?", (uid,))
    finally:
        # Advance only past completed messages. A partly uploaded message
        # retries in full, with identical files deduplicated by Joju.
        state.commit()
    print(" ".join(f"{item}={n}" for item, n in counts.items()),
          f"remaining={max(0, len(pending) - MAX_MESSAGES)}")
    return 2 if counts["review"] else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    options = parser.add_mutually_exclusive_group(required=True)
    for option, help_text in [("start", "Ignore all existing mail and initialize the local cursor."),
                              ("check", "Count new candidate attachments without uploading or advancing."),
                              ("run", f"Upload new receipt attachments to {UPLOAD_HOST}.")]:
        options.add_argument("--" + option, action="store_const", dest="mode", const=option, help=help_text)
    parser.add_argument("--state", type=Path, default=Path.home() / ".joju-receipts.sqlite",
                        help="Private state file for one mailbox and one Joju company.")
    args = parser.parse_args(argv)
    if UPLOAD_HOST.partition(":")[0].lower().rstrip(".").endswith(".invalid"):
        parser.error("Download the configured importer from /receipt-inbox on your Joju installation.")
    host = os.getenv("JOJU_IMAP_HOST", "").strip()
    user = os.getenv("JOJU_IMAP_USER", "")
    password = os.getenv("JOJU_IMAP_PASSWORD")
    token = os.getenv("JOJU_IMAP_TOKEN")
    key = os.getenv("JOJU_API_KEY", "")
    if not host or not user or bool(password) == bool(token):
        parser.error("Set JOJU_IMAP_HOST, JOJU_IMAP_USER and one of JOJU_IMAP_PASSWORD or JOJU_IMAP_TOKEN.")
    if args.mode == "run" and not re.fullmatch(r"joju_[a-f0-9]{10}_[A-Za-z0-9_-]{43}", key):
        parser.error("Provide the receipt upload key in JOJU_API_KEY.")
    account = hashlib.sha256(f"{host.lower()}\n{user}".encode()).hexdigest()
    try:
        with imaplib.IMAP4_SSL(host, 993, ssl_context=ssl.create_default_context(), timeout=35) as mail:
            if token:
                auth = f"user={user}\x01auth=Bearer {token}\x01\x01".encode()
                mail.authenticate("XOAUTH2", lambda challenge: b"" if challenge else auth)
            else:
                mail.login(user, password)
            with closing(sqlite3.connect(args.state, timeout=1)) as state:
                return process(mail, account, state, args.mode, key)
    except InboxError as exc:
        print(exc, file=sys.stderr)
    except (OSError, imaplib.IMAP4.error, HTTPException, sqlite3.Error, ValueError, TypeError, AttributeError):
        print("Import paused. Check IMAP access, state file and connection, then retry.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
