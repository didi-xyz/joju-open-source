"""Company, catalog, schedule and billing representations for the workspace contract."""
from . import validation as v
from .workspace_contract import (
    BOOL, COUNT, CURRENCY, DATE_FORMAT, DAY, DAY_1, DAY_2, FILE, ID, LANG, MONEY, STAMP, TEXT, TIME,
    VERSION, array, body, download, enum, extra, interval, optional, params, ref, result, row, text,
)

PERCENT = {**TEXT, "pattern": r"^([0-9]{1,2}(\.[0-9]{1,3})?|100(\.0{1,3})?)$"}
DECIMAL = {**TEXT, "pattern": r"^[0-9]{1,9}(\.[0-9]{1,4})?$"}
KIND = enum("invoice", "quote")
FILING = enum("active", "archived", "trash")
STATE = enum("draft", "issued", "cancelled")
DECISION = enum("accepted", "declined", "awaiting")
TAX = row(name=text(100, True), rate=PERCENT)
TAXES = array("NamedTax", maxItems=10, uniqueItems=True,
              description="Distinct name and rate pairs. Combined percentage cannot exceed 100.")
SCHEDULE = dict(source=142, next_date="2027-05-01", months=1, enabled=True, auto_issue=False, version=1)
BUYER = {**v.CUSTOMER, "name": "Alpine AG", "email": "office@example.test"}
BILLER = {**v.PROFILE, "name": "Studio AG", "city": "Zürich", "email": "billing@example.test"}
ITEM = {**v.ITEM, "name": "Consulting", "price": "120", "quantity": "2"}
TAX_EXAMPLE = dict(id=1, name="VAT", rate="8.1", is_default=True)
PAYMENT = dict(id=1, invoice_id=142, number="0142", customer_name="Alpine AG", amount="25.50",
               currency="CHF", date="2027-04-07", method="Bank transfer", reference="0142",
               reverses_id=None, reversed=False)
TOTALS = dict(total="240.00", subtotal="240.00", balance="240.00", paid="0.00", tax="0.00",
              taxes=[], lines=["240.00"], shipping="0.00", discount="0.00")
SUMMARY = dict(id=142, kind="invoice", number="0142", version=3, state="issued", status="issued",
               payment_state="open", is_overdue=False, delivery_status="unsent", updated_at=STAMP,
               customer=BUYER, filing="active", issue_date=DAY_1, due_date=DAY_2, currency="CHF",
               reminder_count=0, totals=dict(total="240.00", balance="240.00", paid="0.00"))
DOCUMENT = {**v.OPTIONS, **SUMMARY, "business": BILLER, "branding": v.BRANDING, "discount": "0", "shipping": "0",
            "items": [ITEM], "totals": TOTALS, "attachments": [], "payments": [], "history": [],
            "active_link": False, "revises_id": None, "revision_id": None}
DRAFT = dict(DOCUMENT, version=2, state="draft", status="draft", payment_state=None)
PROPERTIES = {
    "email": text(254), "country": {**TEXT, "pattern": "^([A-Z]{2})?$"}, "currency": CURRENCY,
    "language": LANG, "date_format": DATE_FORMAT, "terms": interval(0, 3650), "quote_terms": interval(0, 3650),
    "prefix": {**TEXT, "pattern": r"^[\w-]{0,24}$"}, "quote_prefix": {**TEXT, "pattern": r"^[\w-]{0,24}$"},
    "quantity": DECIMAL, "price": DECIMAL, "tax": PERCENT, "taxes": TAXES, "discount": PERCENT,
    "product_id": optional(ID), "discount_type": enum("fixed", "percent"),
    "template": enum("modern", "classic", "swiss"), "logo_width": interval(10, 55),
    "logo_position": enum("left", "above", "right"), "font": enum("Inter", "serif"),
    "font_size": interval(8, 14), "paper": enum("A4", "Letter"), "accent": {**TEXT, "pattern": "^#[a-fA-F0-9]{6}$"},
}
EMAIL = {"anyOf": [{"const": ""}, {**text(254), "format": "email"}]}
CUSTOMER = {**{k: PROPERTIES.get(k, text(v.LENGTHS.get(k, 160))) for k in v.CUSTOMER}, "email": EMAIL}
PROFILE = {**v.PROFILE, **v.QUOTE_DEFAULTS}


def fields(defaults):
    return {k: PROPERTIES.get(k, BOOL if isinstance(value, bool) else text(v.LENGTHS.get(k, 160)))
            for k, value in defaults.items()}


def edit_fields():
    return {
        **fields(v.OPTIONS), "currency": CURRENCY, "issue_date": DAY, "due_date": DAY,
        "customer": optional("BillingContact"), "business": ref("Business"), "branding": ref("Branding"),
        "items": array("LineItem", maxItems=1000), "shipping": MONEY,
        "discount": {**MONEY, "description": "Money for fixed discounts or a percentage up to 100 for percent."},
    }


def schemas():
    profile = dict(**fields(PROFILE), statement_iban=TEXT, branding=ref("Branding"),
                   next_number=interval(1, 999999999), quote_next_number=interval(1, 999999999))
    adjustment = dict(invoice_total=TEXT, reminder_fees=TEXT, credited=TEXT, refunded=TEXT, refundable=TEXT)
    compact_totals = extra(row(total=TEXT, paid=TEXT, balance=TEXT), **adjustment)
    summary = row(id=ID, version=VERSION, number=TEXT, kind=KIND, state=STATE, filing=FILING,
                  issue_date=DAY, due_date=DAY, status=TEXT, updated_at=TIME, reminder_count=COUNT,
                  delivery_status=enum("unsent", "sent", "viewed"), currency=CURRENCY,
                  payment_state=optional(enum("open", "partial", "paid")), is_overdue=BOOL,
                  customer=optional("BillingContact"), totals=compact_totals)
    summary = extra(summary, **fields(v.OPTIONS), quote_stage=TEXT, quote_decision=DECISION,
                    linked_invoice=row(id=ID, number=TEXT, state=STATE, filing=FILING),
                    payment_reference=optional(row(type=enum("QRR", "SCOR", "NON"), value=TEXT, display=TEXT, number=TEXT)))
    totals = row(total=TEXT, paid=TEXT, balance=TEXT, subtotal=TEXT, discount=TEXT, tax=TEXT, shipping=TEXT,
                 taxes=array(extra(row(rate=TEXT, amount=TEXT), name=TEXT)), lines=array(TEXT))
    details = row(business=ref("Business"), branding=ref("Branding"), discount=TEXT, shipping=TEXT,
                  items=array("LineItem"), attachments=array("Attachment"), payments=array("Payment"),
                  history=array(row(action=TEXT, created_at=TIME, detail=TEXT)),
                  revises_id=optional(ID), revision_id=optional(ID), active_link=BOOL)
    document = extra(summary, **details["properties"], totals=ref("Totals"), correctable_payment_ids=array(ID),
                     billing=row(paused=BOOL, schedule=optional(row(enabled=BOOL, auto_issue=BOOL, next_date=DAY)),
                                 reminder=optional(DAY)),
                     source_quote=row(id=ID, number=TEXT), quote_signature=row(name=TEXT, email=TEXT,
                                                                              signed_at=TIME, sha256=TEXT))
    document["required"] = [*summary["required"], *details["required"]]
    return {
        "Success": row(ok={"const": True}),
        "Branding": {"type": "object", "properties": fields(v.BRANDING)},
        "Business": {"type": "object", "properties": fields(v.PROFILE)},
        "Profile": extra(row(**fields(PROFILE), branding=ref("Branding"), role=TEXT, next_number=ID,
                             quote_next_number=ID), statement_iban=TEXT),
        "ProfileEdit": {"type": "object", "properties": {**profile, "name": text(160, True), "email": EMAIL,
                        "check_invoice_setup": BOOL}},
        "NamedTax": {**TAX, "additionalProperties": False},
        "TaxRate": row(id=ID, **TAX["properties"], is_default=BOOL),
        "Customer": extra(row(id=ID, **CUSTOMER), external_id=optional(text(128)), updated_at=TIME, archived=BOOL),
        "BillingContact": {"type": "object", "properties": {**fields(v.CUSTOMER), "id": ID}},
        "Product": extra(row(id=ID, **fields(v.PRODUCT), inherit_tax=BOOL), external_id=optional(text(128)),
                         sku=optional(text(128)), updated_at=TIME, archived=BOOL),
        "LineItem": {"type": "object", "properties": fields(v.ITEM), "description":
                     "Supply the complete list to replace lines. With product_id omit name, description, unit and price to copy them. Zero is an explicit price. Omit tax and taxes to use product or company rates."},
        "Schedule": row(source=ID, next_date=DAY, months=enum(1, 3, 6, 12), enabled=BOOL, auto_issue=BOOL, version=VERSION),
        "Document": document, "DocumentSummary": summary, "DocumentList": array("DocumentSummary"),
        "Totals": extra(totals, **adjustment),
        "Payment": row(id=ID, invoice_id=ID, number=TEXT, customer_name=TEXT, amount=TEXT, currency=CURRENCY,
                       date=DAY, method=TEXT, reference=TEXT, reverses_id=optional(ID), reversed=BOOL),
        "Attachment": row(id=ID, name=TEXT, url=TEXT, append_to_pdf=BOOL, page_count=optional(ID)),
    }


def catalog(op, endpoint, method, path):
    if endpoint == "api.profile":
        if method == "PUT":
            body(op, "ProfileEdit", {"terms": 30, "branding": {"template": "modern"}})
        result(op, "Update company defaults" if method == "PUT" else "Read company defaults",
               "The profile holds the defaults for new documents. PUT merges fields. Numbers can only advance. "
               "Use check_invoice_setup=true to check the payment configuration. A logo must belong to this company.",
               "Profile", {**BILLER, **v.QUOTE_DEFAULTS, "branding": v.BRANDING, "role": "owner",
                           "next_number": 143, "quote_next_number": 1})
    elif endpoint == "api.logo_upload":
        body(op, {"file": FILE}, {"file": "logo.png"}, ["file"], multipart=True)
        result(op, "Upload a company logo", "Upload one PNG or JPEG up to 2 MiB and 12 megapixels. "
               "Store the returned URL in the logo field on the profile.", row(url=TEXT), {"url": "/api/logos/1"}, 201)
    elif endpoint == "api.logo_download":
        download(op, "Download a company logo", "Reads the processed image by its numeric logo ID.", "image/png")
    elif endpoint == "api.tax_rates":
        if method == "POST":
            body(op, "NamedTax", {"name": "VAT", "rate": "8.1"})
            result(op, "Create a tax rate", "Name and percentage pairs must be unique. The first rate is a default.",
                   "TaxRate", TAX_EXAMPLE, 201)
        elif method == "DELETE":
            result(op, "Remove a tax rate", "Existing document snapshots retain their rates.", "Success", {"ok": True})
        else:
            if method == "PUT":
                body(op, {"default_ids": array(ID, maxItems=10, uniqueItems=True), "default_id": optional(ID)},
                     {"default_ids": [1]}, oneOf=[{"required": ["default_ids"]}, {"required": ["default_id"]}])
            result(op, "Choose default tax rates" if method == "PUT" else "List tax rates",
                   "Ordered by rate then ID. Defaults must total at most 100%. Pass default_ids=[] to clear them. "
                   "The legacy default_id field selects one rate.", array("TaxRate"), [TAX_EXAMPLE])
    elif endpoint == "api.draft_customer_search":
        body(op, {"query": text(254), "id": ID}, {"query": "Alpine"})
        result(op, "Find customers for a draft", "Enter at least two characters for up to eight matches. "
               "Repeat with the same query and one matching id for the complete record.",
               {"oneOf": [array(row(id=ID, name=TEXT, city=TEXT, email=TEXT)), ref("Customer")]},
               [{"id": 1, "name": BUYER["name"], "city": "", "email": BUYER["email"]}])
    else:
        customer = "customers" in path
        name = "Customer" if customer else "Product"
        key = name.lower()
        data = BUYER if customer else {**v.PRODUCT, "name": "Consulting", "price": "120", "inherit_tax": True}
        example = {"id": 1, **data}
        ids = {"external_id": optional(text(128)), **({} if customer else {"sku": optional(text(128))})}
        if endpoint == "api.import_catalog":
            bulk = path.endswith("/bulk")
            props = CUSTOMER if customer else {**fields(v.PRODUCT), "tax": optional(PERCENT)}
            identifiers = {k: text(128, True) for k in ids}
            rules = {"anyOf": [{"required": [k]} for k in ids]}
            entry = {"type": "object", "additionalProperties": False,
                     "properties": {**props, **identifiers}, **rules}
            sample = {"name": data["name"], **({"external_id": "crm-104"} if customer else
                                               {"sku": "DESIGN", "price": "120"})}
            if bulk:
                body(op, {"items": array(entry, minItems=1, maxItems=100)}, {"items": [sample]}, ["items"])
            else:
                body(op, entry["properties"], sample, **rules)
            saved = {**example, **sample}
            result(op, ("Bulk upsert " + key + "s" if bulk else "Upsert a " + key),
                   "Match by exact external_id" + (" or SKU" if not customer else "") +
                   ". New records require a name. Omitted fields are unchanged. Repeated, conflicting or archived "
                   "identities reject the entire transaction. Results follow input order.",
                   array(name) if bulk else name, [saved] if bulk else saved)
        elif endpoint == "api.restore_catalog" or method == "DELETE":
            result(op, ("Restore " if method == "POST" else "Archive ") + key,
                   "Changes the folder only. Existing document snapshots stay unchanged.", "Success", {"ok": True})
        elif method == "GET":
            if "{" in path:
                result(op, "Read a " + key, "Retrieve the saved record by ID, including archived entries.", name, example)
            else:
                params(op, external_id={**text(128), "example": "crm-104"},
                       filing={**enum("active", "archived", "all"), "default": "active"},
                       q={**text(160), "example": "Alpine" if customer else "Consulting"})
                result(op, "List " + key + "s", "Search with q and select one folder.", array(name), [example])
        else:
            create = method == "POST"
            properties = CUSTOMER if customer else {**fields(v.PRODUCT), "tax": optional(PERCENT)}
            if endpoint == "api.catalog":
                properties = {**properties, **ids}
            body(op, {**properties, "name": text(160, True)},
                 {"name": data["name"], "email": data["email"]} if customer else {"name": data["name"], "price": "120"},
                 ["name"] if create else [])
            description = ("Defaults to company currency and country." if customer else
                           "Omit tax and taxes to keep the current selection. Set tax=null to inherit company rates.")
            if endpoint == "api.draft_customer":
                description += " Requires an editable draft. Use the returned customer on a subsequent draft update."
            result(op, ("Create a " if create else "Update a ") + key +
                   (" for a draft" if endpoint == "api.draft_customer" else ""), description, name, example, 201 if create else 200)


def synchronization(op, method, path):
    columns = {"/invoices": ["number", "issue_date", "due_date", "total"],
               "/payments": ["date", "amount"], "/customers": ["name", "email", "external_id"],
               "/products": ["name", "price", "sku", "external_id"]}
    if method == "GET" and path in columns:
        fields = ["id", "updated_at", *columns[path]]
        params(op, limit=interval(1, 100), offset=interval(0, 1000000),
               search={**text(160), "example": "Alpine"}, updated_since={**TIME, "example": STAMP},
               sort=enum(*fields, *["-" + f for f in fields]))
        if path == "/invoices":
            params(op, state=STATE)
        if path == "/products":
            params(op, sku={**text(128), "example": "DESIGN"})
        if path == "/payments":
            params(op, invoice_id=ID)
        op["description"] += (" Without limit or offset the full array is returned. With either, use X-Total-Count "
                              "and X-Next-Offset. updated_since is inclusive and requires a timezone. Prefix sort with - for descending.")
        op["responses"]["200"]["headers"] = {
            name: {"schema": COUNT, "description": description} for name, description in (
                ("X-Total-Count", "Matching rows for paginated responses."),
                ("X-Next-Offset", "Offset for the next page, omitted on the last page."))}
    if method in ("POST", "PUT") and (path in ("/invoices", "/invoices/{invoice_id}/issue", "/products", "/customers") or
            (path.startswith(("/products/", "/customers/")) and not path.endswith("/restore"))):
        op["parameters"].append({"name": "Idempotency-Key", "in": "header", "required": False,
            "schema": {**TEXT, "pattern": "^[A-Za-z0-9_.:-]{1,128}$"}, "example": "job-2027-0142",
            "description": "Replay identical JSON with the same key and path. Changed input returns 409."})
        if "201" in op["responses"] and "200" not in op["responses"]:
            op["responses"]["200"] = {**op["responses"]["201"], "description": "Replayed existing record."}


def schedules(op, method):
    if method == "GET":
        result(op, "List recurring invoice schedules", "Includes disabled schedules and current versions.",
               array("Schedule"), [SCHEDULE])
        return
    body(op, {"source": ID, "version": COUNT, "action": enum("start", "stop"), "first": DAY,
              "months": {**enum(1, 3, 6, 12), "default": 1}, "auto_issue": BOOL},
         {"source": 142, "version": 0, "action": "start", "first": "2027-05-01", "months": 1},
         ["source", "version", "action"], **{"if": {"properties": {"action": {"const": "start"}}},
                                            "then": {"required": ["first"]}})
    result(op, "Start or stop recurring invoicing",
           "Use version 0 for a new schedule. To start, supply an active source invoice with a customer and a "
           "first date of today or later. Automatic issue does not send email.", "Schedule", SCHEDULE)
