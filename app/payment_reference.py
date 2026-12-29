"""Swiss payment references for an invoice and its reminders.

SIX IG QR-bill 2.4, sections 2.8–2.12, 3.5.4, 3.6.2, 4.3.2 and Annex B.
https://www.six-group.com/dam/download/banking-services/standardization/qr-bill/ig-qr-bill-v2.4-en.pdf
"""

from base64 import b32encode
from hashlib import sha256
import re

from stdnum import iban as iban_number, iso11649
from stdnum.ch import esr
from stdnum.iso7064 import mod_97_10


def _encoded_body(number, *, numeric):
    """Keep the serial visible and distinguish prefixes that cannot fit verbatim.

    The last ten digits cover Joju's entire sequence range. Derive the other
    positions from the full invoice number, including punctuation and Unicode.
    """
    suffix = re.search(r"[0-9]{0,10}\Z", number)[0]
    digest = sha256(number.encode("utf-8")).digest()
    if numeric:
        # A nonzero first digit distinguishes this from a padded short serial.
        first = 10 ** (25 - len(suffix))
        prefix = str(first + int.from_bytes(digest, "big") % (9 * first))
    else:
        prefix = b32encode(digest).decode("ascii")[:21 - len(suffix)]
    return prefix + suffix


def payment_reference(number, iban):
    """Return a bank reference, printable grouping and the unchanged invoice number.

    The caller enforces Swiss eligibility and CHF for QR-IBANs. The NON result
    lets incomplete drafts and unsupported accounts keep an ordinary number.
    """
    result = {"type": "NON", "value": "", "display": "", "number": number}
    if not isinstance(number, str) or not number.strip() or not isinstance(iban, str):
        return result
    account = iban_number.compact(iban)
    if account[:2] not in ("CH", "LI") or not iban_number.is_valid(account):
        return result

    if 30000 <= int(account[4:9]) <= 31999:
        if re.fullmatch(r"[0-9]{1,26}", number) and number.strip("0"):
            body = number.zfill(26)
        else:
            body = _encoded_body(number, numeric=True)
        value = body + esr.calc_check_digit(body)
        result.update(type="QRR", value=value, display=esr.format(value))
    else:
        body = re.sub(r"[-_ ./]", "", number).upper()
        if not re.fullmatch(r"[A-Z0-9]{1,21}", body):
            body = _encoded_body(number, numeric=False)
        value = "RF" + mod_97_10.calc_check_digits(body + "RF") + body
        result.update(type="SCOR", value=value, display=iso11649.format(value))
    return result
