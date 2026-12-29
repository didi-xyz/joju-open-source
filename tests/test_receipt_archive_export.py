"""Exports retain the folder the user chose, including archive-only workspaces."""
from io import BytesIO
from zipfile import ZipFile

from test_receipts import (  # noqa: F401
    app, image_bytes, owner, recognition, update, upload, workbook_rows,
)


def test_archive_exports_are_explicit_and_separate(owner):
    archived = image_bytes("blue")
    row = upload(owner, archived, "archive.png").json["receipt"]
    assert update(owner, row, archived=True).status_code == 200
    assert owner.get("/api/receipts/export-count").json["count"] == 0
    assert owner.get("/api/receipts/export-count?folder=archive").json["count"] == 1
    active = image_bytes("red")
    upload(owner, active, "active.png")
    for folder, expected in [("all", active), ("archive", archived)]:
        response = owner.get("/receipts/export.zip", query_string={"folder": folder}, buffered=True)
        assert response.status_code == 200
        assert f"receipts_{folder}.zip" in response.headers["Content-Disposition"]
        with ZipFile(BytesIO(response.data)) as contents:
            _, line = workbook_rows(contents.read("receipts.xlsx"))
            assert contents.namelist() == ["receipts.xlsx", line["J"]]
            assert contents.read(line["J"]) == expected
    assert owner.get("/api/receipts/export-count?folder=archive&uploaded_by=999").json["count"] == 0
