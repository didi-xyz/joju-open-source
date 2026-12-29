"""Pull a dedicated receipt folder or export a Joju report. Python 3.11+, requests.

Preview by default. Use --apply to transfer files, never pass secrets as arguments.
See docs/FILE_CONNECTORS.md for credential scopes and unattended use.
"""
import argparse
import base64
from contextlib import closing
from datetime import date
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import sys
from urllib.parse import quote, urlsplit

import requests


DRIVE = "https://www.googleapis.com/drive/v3/files"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
GRAPH = "https://graph.microsoft.com/v1.0/me"
RECEIPTS = "https://joju.invalid/api/v1/receipts"
REPORT = "https://joju.invalid/api/v1/reports/business."
MAX_FILE = 12 * 1024**2
SUFFIXES = {"pdf", "jpg", "jpeg", "png", "heic", "heif", "webp"}
MEDIA = {"pdf": "application/pdf",
         "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}


class Stop(Exception):
    """Only fixed diagnostics are safe to display. Do not log provider errors."""


def credential(name):
    token = os.environ.get(name, "").strip()
    if not token or not re.fullmatch(r"[!-~]+", token):
        raise Stop(f"Set {name} in the environment.")
    return token


def identifier(value):
    if not re.fullmatch(r"[a-zA-Z0-9_!+=-]{1,512}", value):
        raise Stop("Provide a folder or label ID, not a URL or path.")
    return quote(value, safe="")


def _request(url, method="GET", *, binary=False, limit=MAX_FILE, signed_download=False,
             content_type=None, **kwargs):
    headers = {}
    if signed_download:
        # A OneDrive download URL is already authorized. Never include a bearer.
        target = urlsplit(url)
        if (target.scheme != "https" or target.port not in (None, 443) or target.username is not None
                or not (target.hostname or "").endswith((".1drv.com", ".sharepoint.com", ".onedrive.com",
                                                         ".files.live.com", ".onedrive.live.com"))):
            raise Stop("Unrecognized OneDrive download destination.")
    else:
        if url.startswith(GRAPH + "/"):
            token = credential("MICROSOFT_ACCESS_TOKEN")
        elif url.startswith((DRIVE, UPLOAD, GMAIL)):
            token = credential("GOOGLE_ACCESS_TOKEN")
        elif url == RECEIPTS:
            token = credential("JOJU_RECEIPT_KEY")
        elif url in {REPORT + fmt for fmt in MEDIA}:
            token = credential("JOJU_REPORT_KEY")
        else:
            raise Stop("Unexpected API destination.")
        headers["Authorization"] = "Bearer " + token
    if content_type:
        headers["Content-Type"] = content_type
    with requests.Session() as client:
        client.trust_env = False  # no .netrc, proxy or ambient credentials
        with client.request(method, url, headers=headers, allow_redirects=False, timeout=(10, 105),
                            stream=True, **kwargs) as response:
            if response.status_code == 302 and url.startswith(GRAPH + "/drive/items/") and binary:
                return _request(response.headers["Location"], signed_download=True, binary=True, limit=limit)
            if response.status_code not in {200, 201}:
                if url == RECEIPTS and response.status_code in {413, 422}:
                    return {"rejected": True}
                raise Stop(f"HTTP {response.status_code}. Check permissions, limits and credentials before retrying.")
            data = bytearray()
            for chunk in response.iter_content(65536):
                if len(data) + len(chunk) > limit:
                    raise Stop("Download size limit exceeded.")
                data.extend(chunk)
            return bytes(data) if binary else json.loads(data)


def pages(url, key, **query):
    for _ in range(20):
        payload = _request(url, params=query)
        yield from payload.get(key, [])
        if url.startswith(GRAPH + "/"):
            url = payload.get("@odata.nextLink")
            if not url:
                return
            if not url.startswith(GRAPH + "/"):
                raise Stop("Unexpected Microsoft pagination destination.")
            query = {}
        elif payload.get("nextPageToken"):
            query["pageToken"] = payload["nextPageToken"]
        else:
            return
    raise Stop("Too many pages. Select a smaller folder.")


def drive_files(provider, folder):
    path = identifier(folder)
    if provider == "drive":
        yield from pages(DRIVE, "files", q=f"'{folder}' in parents and trashed = false",
                         fields="nextPageToken,files(id,name,size,mimeType,version)", pageSize=100)
    else:
        yield from pages(f"{GRAPH}/drive/items/{path}/children", "value",
                         **{"$select": "id,name,size,file,eTag", "$top": 100})


def gmail_files(folder):
    messages = pages(GMAIL, "messages", labelIds=folder, maxResults=50)
    for message in messages:
        path = GMAIL + "/" + identifier(message["id"])
        item = _request(path, params={"format": "full", "fields": "payload,labelIds"}, limit=35 * 1024**2)
        if folder not in item["labelIds"]:
            continue
        parts = [item["payload"]]
        while parts:
            part = parts.pop()
            if part.get("mimeType", "").lower().startswith("message/"):
                continue
            parts.extend(part.get("parts", []))
            body = part.get("body", {})
            if not part.get("filename") or any(
                h["name"].lower() == "content-disposition" and h["value"].strip().lower().startswith("inline")
                for h in part.get("headers", [])
            ):
                continue
            yield part["filename"], body.get("size"), f"{message['id']}:{part.get('partId', '')}", (path, body)


def candidates(source, folder):
    if source == "gmail":
        yield from gmail_files(folder)
    elif source == "outlook":
        path = f"{GRAPH}/mailFolders/{identifier(folder)}/messages"
        for mail in pages(path, "value", **{"$select": "id,hasAttachments", "$top": 50}):
            if not mail.get("hasAttachments"):
                continue
            attachments = f"{path}/{identifier(mail['id'])}/attachments"
            for item in pages(attachments, "value", **{"$select": "id,name,size,isInline"}):
                if item.get("@odata.type") == "#microsoft.graph.fileAttachment" and not item.get("isInline"):
                    file_url = attachments + "/" + identifier(item["id"]) + "/$value"
                    yield item["name"], item.get("size"), file_url, file_url
    else:
        for item in drive_files(source, folder):
            if source == "drive":
                if item["mimeType"].startswith("application/vnd.google-apps."):
                    continue
                url = f"{DRIVE}/{identifier(item['id'])}?alt=media"
            else:
                if "file" not in item:
                    continue
                url = f"{GRAPH}/drive/items/{identifier(item['id'])}/content"
            version = item.get("version") or item.get("eTag", "")
            yield item["name"], item.get("size"), f"{item['id']}:{version}", url


def download(location):
    if isinstance(location, str):
        return _request(location, binary=True)
    path, body = location
    if body.get("attachmentId"):
        body = _request(path + "/attachments/" + identifier(body["attachmentId"]), limit=17 * 1024**2)
    raw = body["data"]
    return base64.b64decode(raw + "=" * (-len(raw) % 4), altchars=b"-_", validate=True)


def receipts(args):
    if args.source == "gmail" and not args.folder.startswith("Label_"):
        raise Stop("Specify a dedicated Gmail user label ID.")
    if args.folder.casefold() in {"inbox", "root", "drafts", "sentitems", "archive", "deleteditems"}:
        raise Stop("Specify a dedicated receipt folder.")
    identifier(args.folder)
    totals = {"eligible": 0, "added": 0, "duplicate": 0, "skipped": 0, "review": 0}
    # Only a successful transfer writes state. Keep one file per workspace.
    if args.apply:
        credential("JOJU_RECEIPT_KEY")
    state = args.state if args.apply else ":memory:"
    with closing(sqlite3.connect(state)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS processed (fingerprint TEXT PRIMARY KEY)")
        for name, size, identity, location in candidates(args.source, args.folder):
            suffix = name.rpartition(".")[-1].lower()
            if suffix not in SUFFIXES:
                totals["skipped"] += 1
                continue
            if not size or not 0 < int(size) <= MAX_FILE:
                totals["review"] += 1
                continue
            fingerprint = sha256(f"{args.source}:{args.folder}:{identity}".encode()).hexdigest()
            if db.execute("SELECT 1 FROM processed WHERE fingerprint=?", (fingerprint,)).fetchone():
                totals["skipped"] += 1
                continue
            if totals["eligible"] >= 20:
                print("Batch limit reached. Run again to continue.")
                break
            totals["eligible"] += 1
            if not args.apply:
                continue
            data = download(location)
            if not 0 < len(data) <= MAX_FILE:
                totals["review"] += 1
                continue
            response = _request(RECEIPTS, "POST", files={
                "file": ("receipt." + suffix, data, "application/octet-stream"),
            })
            if response.get("rejected"):
                totals["review"] += 1
                continue
            if type(response.get("duplicate")) is not bool:
                raise Stop("Unexpected receipt response.")
            totals["duplicate" if response["duplicate"] else "added"] += 1
            with db:
                db.execute("INSERT OR IGNORE INTO processed VALUES (?)", (fingerprint,))
    print("Applied" if args.apply else "Preview (before local deduplication)", json.dumps(totals))
    return 2 if totals["review"] else 0


def report(args):
    if not re.fullmatch(r"[A-Z]{3}", args.currency) or not 0 <= (args.end - args.start).days < 3660:
        raise Stop("Check date range and currency.")
    folder = identifier(args.folder)
    name = f"joju_{args.start}_{args.end}_{args.currency}.{args.format}"
    if any(item["name"].casefold() == name.casefold() for item in drive_files(args.destination, args.folder)):
        print("Skipped. A report with this name already exists.")
        return 0
    if not args.apply:
        print("Preview. Would create", name)
        return 0
    data = _request(REPORT + args.format, binary=True, limit=32 * 1024**2,
                    params={"start": args.start.isoformat(), "end": args.end.isoformat(), "currency": args.currency})
    if not data.startswith({"pdf": b"%PDF-", "xlsx": b"PK\x03\x04"}[args.format]):
        raise Stop("Unexpected report format.")
    mime = MEDIA[args.format]
    if args.destination == "onedrive":
        result = _request(f"{GRAPH}/drive/items/{folder}:/{name}:/content", "PUT",
                          params={"@microsoft.graph.conflictBehavior": "fail"}, data=data, content_type=mime)
    else:
        if len(data) > 5 * 1024**2:
            raise Stop("Report exceeds the Google Drive multipart limit. Choose a smaller date range.")
        boundary = secrets.token_hex(24)
        metadata = json.dumps({"name": name, "parents": [args.folder]})
        body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{metadata}\r\n"
                f"--{boundary}\r\nContent-Type: {mime}\r\n\r\n").encode()
        body += data + f"\r\n--{boundary}--\r\n".encode()
        result = _request(UPLOAD, "POST", params={"uploadType": "multipart", "fields": "id"}, data=body,
                          content_type=f"multipart/related; boundary={boundary}")
    if not result.get("id"):
        raise Stop("Upload not confirmed. Check destination before retrying.")
    print("Created", name)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="operation", required=True)
    intake = commands.add_parser("receipts", allow_abbrev=False)
    intake.add_argument("--source", choices=("gmail", "outlook", "drive", "onedrive"), required=True)
    intake.add_argument("--state", type=Path, default=Path.home() / ".joju-receipts.sqlite3")
    export = commands.add_parser("report", allow_abbrev=False)
    export.add_argument("--destination", choices=("drive", "onedrive"), required=True)
    export.add_argument("--start", type=date.fromisoformat, required=True)
    export.add_argument("--end", type=date.fromisoformat, required=True)
    export.add_argument("--currency", required=True)
    export.add_argument("--format", choices=("pdf", "xlsx"), default="pdf")
    for command in (intake, export):
        command.add_argument("--folder", required=True)
        command.add_argument("--apply", action="store_true", help="Transfer the files. Default is preview only.")
    args = parser.parse_args(argv)
    try:
        return receipts(args) if args.operation == "receipts" else report(args)
    except Stop as exc:
        print(str(exc), file=sys.stderr)
    except (ValueError, TypeError, KeyError, AttributeError, OSError, requests.RequestException,
            sqlite3.Error, RecursionError):
        print("Transfer stopped. Check connectivity, provider access and local state.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
