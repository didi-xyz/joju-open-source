"""Exercise provider HTTP contracts offline. No real cloud or Joju access."""
import base64
import json

import pytest
import requests

from app.static.api import joju_files as files


GOOGLE = "https://www.googleapis.com/drive/v3/files"
MICROSOFT = "https://graph.microsoft.com/v1.0/me"
MAIL = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
RECEIPTS = "https://joju.invalid/api/v1/receipts"
PDF = b"%PDF-1.7\nsample"
REPORT = ["report", "--start", "2026-11-01", "--end", "2026-11-30", "--currency", "CHF", "--folder", "monthly"]


@pytest.fixture
def mock_cloud(monkeypatch):
    monkeypatch.setenv("JOJU_RECEIPT_KEY", "receipt-only")
    monkeypatch.setenv("JOJU_REPORT_KEY", "report-only")
    monkeypatch.setenv("GOOGLE_ACCESS_TOKEN", "for-google")
    monkeypatch.setenv("MICROSOFT_ACCESS_TOKEN", "for-graph")
    queue, seen = [], []

    def mock_request(session, method, url, **kwargs):
        assert not session.trust_env and kwargs.get("stream") and not kwargs["allow_redirects"]
        assert queue, "Unexpected API request"
        expected_url, fixture = queue.pop(0)
        assert url == expected_url
        headers = kwargs["headers"]
        if url == RECEIPTS:
            assert headers["Authorization"] == "Bearer receipt-only"
            assert method == "POST"
            assert kwargs["files"] == {"file": ("receipt.pdf", PDF, "application/octet-stream")}
        elif url.startswith("https://joju.invalid"):
            assert headers["Authorization"] == "Bearer report-only"
        elif url.startswith(MICROSOFT):
            assert headers["Authorization"] == "Bearer for-graph"
        elif ".googleapis.com/" in url:
            assert headers["Authorization"] == "Bearer for-google"
        else:
            assert "Authorization" not in headers
        seen.append((method, url, kwargs))
        response = requests.Response()
        response.status_code = 200
        if isinstance(fixture, tuple):
            response.status_code, response.headers = fixture
            fixture = b""
        response._content = fixture if isinstance(fixture, bytes) else json.dumps(fixture).encode()
        response._content_consumed = True
        return response

    monkeypatch.setattr(requests.Session, "request", mock_request)
    yield queue, seen
    assert not queue, "Some fixture responses were unused"


def intake(tmp_path, source="drive", folder="work"):
    return ["receipts", "--folder", folder, "--source", source, "--state", str(tmp_path / "state.sqlite")]


def drive_file(identifier="sample"):
    return {"id": identifier, "name": "Confidential invoice.PDF", "size": str(len(PDF)),
            "mimeType": "application/pdf", "version": "12"}


def test_drive_preview_then_retry_and_skip(tmp_path, mock_cloud, capsys):
    queue, seen = mock_cloud
    args = intake(tmp_path)
    folder = (GOOGLE, {"files": [drive_file(), {**drive_file(), "name": "ignore.exe"}]})
    file = (GOOGLE + "/sample?alt=media", PDF)
    queue.append(folder)
    assert files.main(args) == 0
    assert not list(tmp_path.iterdir())
    assert seen[0][2]["params"]["q"] == "'work' in parents and trashed = false"
    assert '"eligible": 1' in capsys.readouterr().out
    args.append("--apply")
    queue.extend([folder, file, (RECEIPTS, (422, {}))])
    assert files.main(args) == 2
    queue.extend([folder, file, (RECEIPTS, {"duplicate": False}), folder])
    assert files.main(args) == 0
    assert files.main(args) == 0
    out = capsys.readouterr().out
    assert '"added": 1' in out and "Confidential" not in out
    cache = (tmp_path / "state.sqlite").read_bytes()
    assert all(item not in cache for item in (b"Confidential", PDF, b"for-google", b"receipt-only", b"sample"))


def test_gmail_loads_label_parts_only_and_paginates(tmp_path, mock_cloud):
    queue, seen = mock_cloud
    body = base64.urlsafe_b64encode(PDF).decode().rstrip("=")
    file = {"filename": "receipt.pdf", "partId": "3", "body": {"size": len(PDF), "attachmentId": "abc"}}
    parts = [{"mimeType": "text/plain", "body": {"data": "PRIVATE"}},
             {**file, "headers": [{"name": "Content-Disposition", "value": "inline"}]},
             {"mimeType": "message/rfc822", "parts": [file]},
             {"mimeType": "multipart/mixed", "parts": [file]},
             {"filename": "scan.pdf", "partId": "1", "body": {"size": len(PDF), "data": body}}]
    queue.extend([
        (MAIL, {"messages": [{"id": "one"}], "nextPageToken": "next"}),
        (MAIL + "/one", {"payload": {"parts": parts}, "labelIds": ["Label_80"]}),
        (RECEIPTS, {"duplicate": False}),
        (MAIL + "/one/attachments/abc", {"data": body}),
        (RECEIPTS, {"duplicate": True}),
        (MAIL, {}),
    ])
    assert files.main(intake(tmp_path, "gmail", "Label_80") + ["--apply"]) == 0
    assert seen[0][2]["params"]["labelIds"] == "Label_80"
    assert seen[-1][2]["params"]["pageToken"] == "next"


def test_outlook_folder_only_skips_inline_and_linked_files(tmp_path, mock_cloud):
    queue, _ = mock_cloud
    mail = MICROSOFT + "/mailFolders/work/messages"
    path = mail + "/abc/attachments"
    item = {"@odata.type": "#microsoft.graph.fileAttachment", "id": "123=", "name": "ticket.pdf", "size": 15}
    queue.extend([
        (mail, {"value": [{"id": "abc", "hasAttachments": True}], "@odata.nextLink": mail + "?page=2"}),
        (path, {"value": [item, {**item, "isInline": True},
                           {**item, "@odata.type": "#microsoft.graph.referenceAttachment"}]}),
        (path + "/123%3D/$value", PDF), (RECEIPTS, {"duplicate": False}), (mail + "?page=2", {"value": []}),
    ])
    assert files.main(intake(tmp_path, "outlook") + ["--apply"]) == 0


def test_onedrive_signed_download_drops_authorization(tmp_path, mock_cloud):
    queue, _ = mock_cloud
    target = "https://sample.sharepoint.com/download?temporary=token"
    queue.extend([
        (MICROSOFT + "/drive/items/work/children", {"value": [{**drive_file(), "file": {}, "eTag": "1"}]}),
        (MICROSOFT + "/drive/items/sample/content", (302, {"Location": target})),
        (target, PDF), (RECEIPTS, {"duplicate": False}),
    ])
    assert files.main(intake(tmp_path, "onedrive") + ["--apply"]) == 0


@pytest.mark.parametrize("url", ["https://other.example/retrieve", "http://files.sharepoint.com/",
                                 "https://a.sharepoint.com@attacker.example/file",
                                 "https://a.sharepoint.com:444/file"])
def test_unknown_download_hosts_are_rejected(mock_cloud, url):
    with pytest.raises(files.Stop):
        files._request(url, signed_download=True)


def test_invalid_folder_credential_and_provider_link_are_rejected(tmp_path, mock_cloud, monkeypatch, capsys):
    queue, _ = mock_cloud
    assert files.main(intake(tmp_path, folder="a' or trashed=false")) == 1
    assert files.main(intake(tmp_path, "gmail", "INBOX")) == 1
    queue.append((MICROSOFT + "/drive/items/work/children", {
        "value": [], "@odata.nextLink": "https://example.net/malicious"}))
    assert files.main(intake(tmp_path, "onedrive")) == 1
    monkeypatch.delenv("JOJU_RECEIPT_KEY")
    assert files.main(intake(tmp_path) + ["--apply"]) == 1
    queue.append((GOOGLE, (401, {})))
    assert files.main(intake(tmp_path)) == 1
    errors = capsys.readouterr().err
    assert "HTTP 401" in errors and "for-google" not in errors and "example.net" not in errors


@pytest.mark.parametrize("provider,fmt,data", [("drive", "xlsx", b"PK\x03\x04test"), ("onedrive", "pdf", PDF)])
def test_export_private_report_preview_transfer_collision(mock_cloud, provider, fmt, data):
    queue, seen = mock_cloud
    args = REPORT + ["--destination", provider, "--format", fmt]
    name = "joju_2026-11-01_2026-11-30_CHF." + fmt
    if provider == "drive":
        folder, key = GOOGLE, "files"
        dest = "https://www.googleapis.com/upload/drive/v3/files"
    else:
        folder, key = MICROSOFT + "/drive/items/monthly/children", "value"
        dest = MICROSOFT + "/drive/items/monthly:/" + name + ":/content"
    queue.append((folder, {key: []}))
    assert files.main(args) == 0
    queue.extend([(folder, {key: []}), ("https://joju.invalid/api/v1/reports/business." + fmt, data),
                  (dest, {"id": "file"})])
    assert files.main(args + ["--apply"]) == 0
    assert seen[-2][2]["params"] == {"start": "2026-11-01", "end": "2026-11-30", "currency": "CHF"}
    method, _, upload = seen[-1]
    if provider == "drive":
        assert method == "POST" and upload["params"]["uploadType"] == "multipart"
        assert b'"parents": ["monthly"]' in upload["data"] and data in upload["data"]
        assert upload["headers"]["Content-Type"].startswith("multipart/related")
    else:
        assert method == "PUT" and upload["params"]["@microsoft.graph.conflictBehavior"] == "fail"
        assert upload["data"] == data
    queue.append((folder, {key: [{"name": name}]}))
    assert files.main(args + ["--apply"]) == 0


def test_export_refuses_unexpected_report(mock_cloud):
    queue, _ = mock_cloud
    queue.extend([(GOOGLE, {"files": []}), ("https://joju.invalid/api/v1/reports/business.pdf", b"<html>error")])
    assert files.main(REPORT + ["--destination", "drive", "--apply"]) == 1
