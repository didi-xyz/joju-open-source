"""Published SIX examples and matching checks for generated references."""

import re

import pytest
from stdnum import iban, iso11649
from stdnum.ch import esr

from app.payment_reference import payment_reference


# SIX IG QR-bill 2.4, Annex A examples and Annex B check digit calculation.
ORDINARY = "CH58 0079 1123 0008 8901 2"
QR_IBAN = "CH44 3199 9123 0008 8901 2"


def test_six_creditor_reference_and_readable_number():
    assert payment_reference("539007547034", ORDINARY) == {
        "number": "539007547034", "type": "SCOR",
        "value": "RF18539007547034", "display": "RF18 5390 0754 7034",
    }
    assert payment_reference("0001", ORDINARY)["display"] == "RF74 0001"
    assert payment_reference("inv-0042", ORDINARY.lower()) == {
        "number": "inv-0042", "type": "SCOR",
        "value": "RF97INV0042", "display": "RF97 INV0 042",
    }


@pytest.mark.parametrize(("number", "display"), [
    ("21000000000313947143000901", "21 00000 00003 13947 14300 09017"),
    ("00000820779122585742128669", "00 00082 07791 22585 74212 86694"),
    ("0001", "00 00000 00000 00000 00000 00011"),
])
def test_six_qr_reference_and_zero_padding(number, display):
    assert payment_reference(number, QR_IBAN) == {
        "number": number, "type": "QRR", "value": display.replace(" ", ""), "display": display,
    }


@pytest.mark.parametrize("country", ["CH", "LI"])
def test_qr_iid_boundaries(country):
    for iid, expected in ((29999, "SCOR"), (30000, "QRR"), (31999, "QRR"), (32000, "SCOR")):
        sample = f"{country}00{iid}123000889012"
        account = country + iban.calc_check_digits(sample) + sample[4:]
        assert payment_reference("0042", account)["type"] == expected


def test_missing_foreign_or_incorrect_iban_has_no_bank_reference():
    for account in (None, "", "CH", "CH0000762011623852957", "DE89370400440532013000"):
        assert payment_reference("0001", account) == {
            "type": "NON", "value": "", "display": "", "number": "0001",
        }
    for number in (None, "", "  "):
        assert payment_reference(number, QR_IBAN)["type"] == "NON"


def test_prefixes_fallback_and_long_identifiers_are_stable_and_keep_the_serial():
    numbers = ("INV-0042", "RE-0042", "Zürich-0042", "Geneva long prefix A-0042",
               "Geneva long prefix B-0042", "9" * 56 + "0042", "0000")
    for account in (ORDINARY, QR_IBAN):
        results = [payment_reference(number, account) for number in numbers]
        assert len({r["value"] for r in results}) == len(numbers)
        for number, result in zip(numbers, results):
            assert result == payment_reference(number, account)
            value = result["value"]
            assert result["number"] == number and value == result["display"].replace(" ", "")
            if account == QR_IBAN:
                assert result["type"] == "QRR" and esr.is_valid(value)
                assert re.fullmatch("[0-9]{27}", value) and value != "0" * 27
                assert value[:-1].endswith(number[-4:])
            else:
                assert result["type"] == "SCOR" and iso11649.is_valid(value)
                assert re.fullmatch(r"RF[0-9]{2}[0-9A-Z]{1,21}", value)
                assert value.endswith(number[-4:])
