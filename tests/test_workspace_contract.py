"""Keep route documentation and downloadable workspace responses in sync."""
from io import BytesIO
from zipfile import ZipFile

from PIL import Image

from app import receipt_reader
from app.workspace_api import PREFIX
from test_backend import app as application, issue, register  # noqa: F401
from test_workspace_api import permit


def test_every_workspace_operation_has_concrete_inputs_and_outputs(application):
    spec = application.test_client().get("/api-docs/workspace.json").json
    for path, operations in spec["paths"].items():
        for verb, op in operations.items():
            key = f"{verb} {path}"
            assert op["summary"] and op["description"], key
            assert op["parameters"] or "{" not in path, key
            for parameter in op["parameters"]:
                assert "example" in parameter and "schema" in parameter, key
                if parameter["in"] == "path":
                    assert parameter["required"] and "{" + parameter["name"] + "}" in path
            codes = {code for code in op["responses"] if code.startswith("2")}
            assert codes and codes <= {"200", "201", "204"}, key
            assert {"401", "403", "429"} <= op["responses"].keys(), key
            if verb == "get":
                assert "requestBody" not in op, key
            parts = [op["responses"][code] for code in codes if code != "204"]
            if "requestBody" in op:
                parts.append(op["requestBody"])
            for part in parts:
                assert part["content"], key
                for media in part["content"].values():
                    schema = media["schema"]
                    if schema.get("format") == "binary":
                        continue
                    assert "example" in media, key
                    if "$ref" in schema:
                        schema = spec["components"]["schemas"][schema["$ref"].split("/")[-1]]
                    if schema.get("type") == "object":
                        assert schema["properties"], key
                        assert set(schema.get("required", ())) <= media["example"].keys(), key


def test_workspace_body_and_file_contracts(application):
    spec = application.test_client().get("/api-docs/workspace.json").json
    paths = spec["paths"]
    assert "requestBody" not in paths["/invoices/{invoice_id}/share"]["delete"]
    assert "requestBody" not in paths["/receipts/{row_id}/find-date"]["post"]
    assert "201" in paths["/invoices/{invoice_id}/reminders"]["post"]["responses"]
    assert set(paths["/projects/time/{entry_id}"]["delete"]["responses"]["204"]) == {"description"}
    uploads = ("/bank-imports/confirm", "/bank-imports/preview", "/receipts", "/expenses/receipt-upload",
               "/logo", "/invoices/{invoice_id}/attachments")
    for path in uploads:
        request = paths[path]["post"]["requestBody"]
        assert request["required"]
        schema = request["content"]["multipart/form-data"]["schema"]
        if "$ref" in schema:
            schema = spec["components"]["schemas"][schema["$ref"].split("/")[-1]]
        assert "file" in schema["required"] and schema["properties"]["file"]["format"] == "binary"
    assert "application/octet-stream" in paths["/receipts/{row_id}/original"]["get"]["responses"]["200"]["content"]


def test_workspace_streams_survive_key_activity_commit(application, monkeypatch):
    """Consume the full response after view teardown, including original receipt bytes."""
    owner = register(application)
    auth, _ = permit(owner)
    client = application.test_client()
    monkeypatch.setattr(receipt_reader, "_ocr", lambda *a, **kw: "")
    expected = set()
    for color in ("yellow", "blue"):
        image = BytesIO()
        Image.new("RGB", (500, 400), color).save(image, "PNG")
        image.seek(0)
        expected.add(image.getvalue())
        upload = client.post(PREFIX + "/receipts", headers=auth, data={"file": (image, "letter.png")})
        assert upload.status_code == 201
    response = client.get(PREFIX + "/receipts/export.zip", headers=auth)
    assert response.mimetype == "application/zip"
    with ZipFile(BytesIO(response.data)) as archive:
        assert "receipts.xlsx" in archive.namelist()
        assert {archive.read(name) for name in archive.namelist() if name.endswith(".png")} == expected

    issue(owner)
    register_csv = client.get(PREFIX + "/statistics/export.csv", headers=auth)
    assert register_csv.mimetype == "text/csv" and register_csv.data
    originals = client.get(PREFIX + "/statistics/export.zip", headers=auth)
    assert originals.mimetype == "application/zip"
    with ZipFile(BytesIO(originals.data)) as archive:
        name, = archive.namelist()
        assert archive.read(name).startswith(b"%PDF-")
