"""UI error translations must match the API's actual validation messages."""
import json
import re

import pytest

from app.i18n import translate
from test_backend import app, register  # noqa: F401


@pytest.mark.parametrize("language,expense_message", [
    ("en", "Label is required."),
    ("de", "Gib einen Namen für die Ausgabe ein."),
    ("fr", "Donnez un nom à la dépense."),
    ("it", "Dai un nome alla spesa."),
])
def test_feedback_in_editor_and_workspace(app, language, expense_message):
    client = register(app)
    assert client.put("/api/profile", json={"language": language}).status_code == 200
    expense = client.post("/api/expenses", json={"label": ""})
    dates = client.get("/api/receipts/export-count?start=2026-04-30&end=2026-04-01")
    invoice = client.post("/free/preview", json={"items": [{}] * 1001})

    for url, responses in [
        ("/expenses", [expense, dates]),
        ("/free?lang=" + language, [invoice]),
    ]:
        page = client.get(url)
        assert page.status_code == 200
        labels = json.loads(re.search(r'id="translations">(.+?)</script>', page.text)[1])
        for response in responses:
            assert response.status_code == 422
            key = response.json["error"]
            displayed = labels.get(key, key)
            assert displayed == translate(language, key)
            assert displayed and (displayed == key) == (language == "en")
            if response is expense:
                assert displayed == expense_message


def test_employee_validation_names_dates_without_internal_field_names(app):
    client = register(app)
    for label in ("start", "end"):
        response = client.post("/api/payroll/employees", json={
            "name": "Anna", "salary": "5000", f"{label}_date": "2026-02-30",
        })
        assert response.status_code == 422
        key = response.json["error"]
        assert key == f"Enter a valid {label} date."
        for language in ("de", "fr", "it"):
            assert translate(language, key) != key
