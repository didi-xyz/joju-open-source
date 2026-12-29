"""Employee copies use the saved statement, including older snapshots."""
from datetime import date
from io import BytesIO
from types import SimpleNamespace

import pytest
from pypdf import PdfReader

from app.salary import calculate
from app.salary_pdf import render_slip
from test_backend import app  # noqa: F401


def _copy(app, person, pay):
    snapshot = {"employee": person, "company": {"name": "Example AG", "address": "Example 4"}, "pay": pay}
    with app.app_context():
        data = render_slip(SimpleNamespace(snapshot=snapshot, period_end=date(2026, 10, 31)))
    pages = PdfReader(BytesIO(data)).pages
    for page in pages:
        assert float(page.mediabox.width) == pytest.approx(595.28, abs=.1)
        assert float(page.mediabox.height) == pytest.approx(841.89, abs=.1)
    return [" ".join(page.extract_text().split()) for page in pages]


@pytest.mark.parametrize("lang,identifier,vacation,holiday", [
    ("de", "AHV-Nr.", "Ferienentschädigung", "Feiertagsentschädigung"),
    ("en", "OASI no.", "Vacation pay", "Public holiday pay"),
    ("fr", "N° AVS", "Indemnité de vacances", "Indemnité pour jours fériés"),
    ("it", "N. AVS", "Indennità per vacanze", "Indennità per giorni festivi"),
])
def test_saved_hourly_components_on_employee_copy(app, lang, identifier, vacation, holiday):
    person = dict(name="Sample Employee", id=1, number="007", address="", language=lang,
                  start_date="", end_date="", archived=False, ahv_number="756.0000.0000.02",
                  pay_type="hourly", hourly_rate="32", hours="30", employer_rate="0",
                  vacation_rate="8.33", holiday_rate="3.45", thirteenth=True, supplement="50")
    # The employee language can differ from the workspace used to calculate the statement.
    pay = calculate(person, date(2026, 10, 31), {}, [], "en")
    page, = _copy(app, person, pay)
    assert f"{identifier} · 756.0000.0000.02" in page
    assert vacation in page and holiday in page
    page = page.replace(",", ".")
    assert "30 h × CHF 32.00 960.00" in page
    assert "960.00 8.33 % 79.97" in page
    assert "960.00 3.45 % 33.12" in page
    assert "960.00 1/12 80.00" in page and page.count("1/12") == 1
    assert "50.00" in page


def test_previous_statement_without_identifiers_repeats_context_on_later_pages(app):
    person = {"name": "Previous Employee", "address": "", "language": "en"}
    pay = {"earnings": [{"code": "salary", "amount": "4500.00"}],
           "deductions": [{"code": "custom", "label": f"Custom line {n:02d}", "amount": "10.00"}
                          for n in range(30)],
           "gross": "4500.00", "deducted": "300.00", "net": "4200.00", "reimbursement": "80.00",
           "payout": "4280.00", "note": "Saved note"}
    pages = _copy(app, person, pay)
    assert len(pages) == 2
    for page in pages:
        assert "Previous Employee" in page and "OASI no." not in page
        assert "October 2026" in page and "Description" in page
    assert sum(page.count("Custom line") for page in pages) == 30
    assert all(label in pages[-1] for label in (
        "Total deductions", "Net salary", "Expense reimbursement", "Amount payable", "Saved note",
    ))
