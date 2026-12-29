"""Optional Sent-folder copies. Only list folder names and append a new message."""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
import imaplib
import re
import socket
import ssl

from flask import current_app

from . import company_smtp


@dataclass(frozen=True, repr=False)
class Connection:
    organization_id: int
    address: str
    host: str
    credential: str


def trusted_host(smtp_host):
    if smtp_host == "asmtp.mail.hostpoint.ch":
        return "imap.mail.hostpoint.ch"
    return smtp_host


def connection(sender):
    # Never forward an existing SMTP password to a user-supplied server.
    credential = sender.sent_credential
    if not credential:
        if sender.sent_host != trusted_host(sender.host):
            raise ValueError("IMAP login required.")
        credential = sender.credential
    return Connection(sender.organization_id, sender.address, sender.sent_host, credential)


class _Mailbox(imaplib.IMAP4_SSL):
    def _create_socket(self, timeout):
        ip = company_smtp.destination(self.host)
        with socket.create_connection((ip, 993), timeout) as sock:
            return self.ssl_context.wrap_socket(sock, server_hostname=self.host)


def _sent_folder(rows):
    marked, fallback = set(), set()
    for row in rows:
        if not isinstance(row, bytes):
            continue
        match = re.fullmatch(rb'\(([^)]*)\) (?:"([./])"|NIL|"[^"]") (?:"([^"\\]+)"|([^ "\r\n]+))', row)
        if not match:
            continue
        flags = match[1].lower().split()
        name = match[3] or match[4]
        if b"\\noselect" in flags or not re.fullmatch(rb'[\x20-\x7e]{1,512}', name) or b'\\' in name:
            continue
        if b"\\sent" in flags:
            marked.add(name)
        else:
            short = name.lower()
            if match[2]:
                short = short.removeprefix(b"inbox" + match[2])
            if short in {b"sent", b"sent items", b"sent messages", b"gesendet", b"gesendete objekte",
                         b"gesendete elemente", b"posta inviata", b"inviata", b"envoy&aok-s"}:
                fallback.add(name)
    folders = marked or fallback
    if len(folders) != 1:
        raise ValueError("No unique Sent folder.")
    return '"' + folders.pop().decode("ascii") + '"'


@contextmanager
def _open(account):
    login = company_smtp.vault(account.organization_id).decrypt(account.credential.encode()).decode()
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    mail = _Mailbox(account.host, 993, ssl_context=context, timeout=5)
    try:
        if mail.state != "NONAUTH":
            raise ValueError("Expected a new login.")
        mail.login(account.address, login)
        status, rows = mail.list()
        if status != "OK":
            raise ValueError("Cannot list folders.")
        yield mail, _sent_folder(rows)
    finally:
        try:
            mail.logout()
        except (OSError, imaplib.IMAP4.error):
            pass


def verify(sender):
    try:
        with _open(connection(sender)):
            pass
    except Exception:
        # Server replies may contain private information.
        raise ValueError("Cannot connect Sent folder.") from None


def save_copy(account, message, bcc):
    try:
        with _open(account) as (mail, folder):
            # The sender's copy can show Bcc. Never change the SMTP message.
            private = deepcopy(message)
            if bcc:
                private["Bcc"] = ", ".join(bcc)
            status, _ = mail.append(folder, r"(\Seen)", None, private.as_bytes())
            return status == "OK"
    except Exception:
        current_app.logger.warning("Sent copy unconfirmed for workspace %d", account.organization_id)
        return False
