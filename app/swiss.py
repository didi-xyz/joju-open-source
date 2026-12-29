"""Optional Swiss QR payment section for electronic invoices.

SIX IG QR-bill 2.4, SCOR and QRR, plus legacy message-only bills. The payment part
and receipt are laid out in document.css, separately from invoice branding.
https://www.six-group.com/dam/download/banking-services/standardization/qr-bill/ig-qr-bill-v2.4-en.pdf
"""

from base64 import b64encode
from decimal import Decimal
from io import BytesIO
import re

import qrcode
from qrbill import QRBill
from stdnum import iban

from .i18n import translate
from .payment_reference import payment_reference

ALLOWED = re.compile(r"[\u0020-\u007e\u00a0-\u017f\u0218-\u021b€]*")


def _address(person, label):
    values = {key: " ".join((person.get(key) or "").split())
              for key in ("name", "address", "postal_code", "city", "country")}
    if any(not values[key] for key in ("name", "postal_code", "city", "country")):
        raise ValueError(f"{label} needs a name, postal code, city and country.")
    street = values["address"]
    house = re.search(r"\s+(\d[\w/-]{0,15})$", street)
    return dict(
        name=values["name"], street=street[:house.start()] if house else street,
        house_num=house.group(1) if house else "", pcode=values["postal_code"],
        city=values["city"], country=values["country"],
    )


def _qr_png(text):
    code = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=0, box_size=16)
    code.add_data(text.encode("utf-8"), optimize=0)
    stream = BytesIO()
    code.make_image().save(stream, format="PNG")
    return "data:image/png;base64," + b64encode(stream.getvalue()).decode("ascii")


def _swiss_invoice(data):
    return (data["branding"].get("swiss_qr") and data["business"].get("country") == "CH"
            and data.get("kind") != "quote")


def document_reference(data):
    """Only drafts generate new references. Older issued PDFs keep their original instructions."""
    if data.get("kind") == "quote":
        return None
    if data.get("state") in ("issued", "cancelled"):
        return data.get("payment_reference")
    account = data["business"].get("iban") if _swiss_invoice(data) else None
    return payment_reference(data["number"], account)


def includes_payment_slip(data):
    return _swiss_invoice(data) and data.get("status") not in ("paid", "cancelled")


def payment_slip(data, validate_only=False, *, demo=False):
    if not includes_payment_slip(data):
        return None
    brand = data["branding"]
    language = data.get("language", "en")
    # Keep the warning on the printed slip and in the scanned payment message.
    notice = translate(
        language, "Demo · Do not pay", "Demo · Nicht bezahlen",
        "Démo · Ne pas payer", "Demo · Non pagare",
    ) if demo else ""
    reference = document_reference(data)
    if reference and reference["type"] == "QRR" and data["currency"] != "CHF":
        raise ValueError(translate(
            language, "Swiss QR-bill · Use CHF for a QR-IBAN. For EUR, enter a standard CH or LI IBAN.",
            "Verwende CHF für eine QR-IBAN. Für EUR benötigst du eine normale CH- oder LI-IBAN.",
            "Utilisez le CHF avec un QR-IBAN. Pour l’EUR, indiquez un IBAN CH ou LI classique.",
            "Usa CHF con un QR-IBAN. Per EUR inserisci un IBAN CH o LI ordinario.",
        ))
    try:
        if brand["paper"] != "A4" or data["currency"] not in ("CHF", "EUR"):
            raise ValueError("Choose A4 and a currency of CHF or EUR.")
        balance = Decimal(data["totals"]["balance"])
        if not Decimal("0.01") <= balance <= Decimal("999999999.99"):
            raise ValueError("The balance must be between 0.01 and 999,999,999.99.")
        creditor = _address(data["business"], "Your business")
        # Keep existing issued documents reproducible. New QR-bills leave the
        # seven ultimate-debtor fields empty, independently of the bill-to address.
        debtor = None
        if data.get("state") == "issued" and not data.get("open_qr_payer"):
            debtor = _address(data.get("customer") or {}, "Your customer")
        bill = QRBill(
            account=data["business"]["iban"], amount=balance, currency=data["currency"],
            creditor=creditor, debtor=debtor,
            additional_information=f'{notice} · {data["number"]}' if notice else data["number"],
            reference_number=reference["value"] if reference else None, language=language,
        )
        payload = bill.qr_data()
        lines = payload.split("\r\n")
        if len(lines) != 31 or any(not ALLOWED.fullmatch(line) for line in lines):
            raise ValueError("Use Latin characters in the names, addresses and invoice number.")
    except ValueError as exc:
        raise ValueError(translate(
            language, f"Swiss QR-bill · {exc}",
            "Die QR-Rechnung benötigt A4, einen positiven Betrag in CHF oder EUR, eine "
            "CH- oder LI-IBAN und eine Firmenadresse mit PLZ, Ort und Land.",
            "La QR-facture exige le format A4, un montant positif en CHF ou EUR, un IBAN "
            "CH ou LI et l’adresse de l’entreprise avec code postal, localité et pays.",
            "La QR-fattura richiede il formato A4, un importo positivo in CHF o EUR, un IBAN "
            "CH o LI e l’indirizzo dell’azienda con NPA, località e paese.",
        )) from exc
    if validate_only:
        return None
    return {
        "label": bill.label,
        "demo_notice": notice,
        "compact": any(
            len(person["name"]) > 35 or len(person["street"]) > 35
            or len(person["city"]) + len(person["pcode"]) > 28
            for person in (creditor, debtor) if person
        ),
        "image": _qr_png(payload),
        "iban": iban.format(bill.account),
        "reference": reference["display"] if reference else "",
        "creditor": creditor,
        "debtor": debtor,
        "message": bill.additional_information,
        "amount": f"{balance:,.2f}".replace(",", " "),
        "currency": bill.currency,
    }
