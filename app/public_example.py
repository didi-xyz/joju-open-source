"""Fictional sample for the public Swiss QR invoice guide."""

from .demo import DEMO_QR_IBAN
from .finance import calculate
from .i18n import LANGUAGES, document_title, translate
from .swiss import document_reference
from .validation import CUSTOMER, ITEM, OPTIONS, PROFILE, SWISS_STYLE, choice


def sample_qr_invoice(lang):
    """Build a fresh, reproducible invoice. Render with g.public_demo for the QR warning."""
    choice(lang, LANGUAGES, "language")
    vat = translate(lang, "VAT", "MWST", "TVA", "IVA")

    def service(name, hours, rate):
        return {
            **ITEM, "name": name, "unit": "h", "quantity": hours, "price": rate,
            "tax": "8.1", "taxes": [{"name": vat, "rate": "8.1"}],
        }

    data = {
        **OPTIONS, "kind": "invoice", "title": document_title("invoice", lang),
        "number": "0025", "language": lang, "currency": "CHF", "status": "draft",
        "issue_date": "2026-03-02", "due_date": "2026-04-01", "discount": "0", "shipping": "0",
        "branding": {**SWISS_STYLE, "swiss_qr": True},
        "business": {
            **PROFILE, "language": lang, "name": "Alp Studio", "address": "Musterweg 42",
            "postal_code": "8005", "city": "Zürich", "email": "hello@alp-studio.example",
            "iban": DEMO_QR_IBAN, "tax_id": f"CHE-XXX.XXX.XXX {vat}",
        },
        "customer": {
            **CUSTOMER, "name": "Atelier Bern AG", "address": "Beispielgasse 9",
            "postal_code": "3011", "city": "Bern",
        },
        "items": [
            service(translate(lang, "Product photography", "Produktfotografie",
                              "Photographie de produits", "Fotografia di prodotti"), "4", "140"),
            service(translate(lang, "Photo retouching", "Bildretusche",
                              "Retouche photo", "Fotoritocco"), "2", "120"),
        ],
        "payment_instructions": translate(
            lang, "Sample invoice. Do not pay.", "Musterrechnung. Nicht bezahlen.",
            "Exemple de facture. Ne pas payer.", "Fattura di esempio. Non pagare.",
        ),
    }
    data["totals"] = calculate(data)
    data["payment_reference"] = document_reference(data)
    return data
