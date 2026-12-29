"""OpenAPI 3.1 helpers shared by workspace operation descriptions."""
from .finance import PRECISIONS
from .i18n import DATE_FORMATS, LANGUAGES
from .public_api_schema import _input, _ref as ref

ID = {"type": "integer", "minimum": 1, "maximum": 2147483647}
VERSION = {**ID, "description": "Current record version. Reload the record after a 409."}
COUNT = {"type": "integer", "minimum": 0}
BOOL = {"type": "boolean"}
TEXT = {"type": "string"}
DAY = {**TEXT, "format": "date"}
TIME = {**TEXT, "format": "date-time"}
CURRENCY = {**TEXT, "enum": list(PRECISIONS)}
LANG = {**TEXT, "enum": list(LANGUAGES)}
DATE_FORMAT = {**TEXT, "enum": list(DATE_FORMATS)}
MONEY = {**TEXT, "pattern": r"^[0-9]{1,15}(\.[0-9]{1,3})?$",
         "description": "Decimal string in document currency. Use its minor unit precision."}
FILE = {**TEXT, "format": "binary"}
PDF = "application/pdf"
ZIP = "application/zip"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
JSON = "application/json"
DAY_1, DAY_2, STAMP = "2027-04-01", "2027-04-30", "2027-04-07T10:15:00Z"
MONTH = {**TEXT, "pattern": r"^\d{4}-(0[1-9]|1[0-2])$"}


def text(limit, required=False):
    return {**TEXT, "maxLength": limit, **({"pattern": r"\S"} if required else {})}


def enum(*values):
    return {"type": "string" if isinstance(values[0], str) else "integer", "enum": list(values)}


def interval(low, high):
    return {"type": "integer", "minimum": low, "maximum": high}


def model(schema):
    return ref(schema) if isinstance(schema, str) else schema


def optional(schema):
    return {"anyOf": [model(schema), {"type": "null"}]}


def array(schema, **bounds):
    return {"type": "array", "items": model(schema), **bounds}


def row(**fields):
    """A response with these fields guaranteed. Use extra() for conditional fields."""
    return {"type": "object", "required": list(fields), "properties": fields}


def extra(schema, **fields):
    return {**schema, "properties": {**schema["properties"], **fields}}


def params(op, *, required=(), **fields):
    for field, schema in fields.items():
        op["parameters"].append({"in": "query", "name": field, "required": field in required, "schema": schema})


def body(op, fields, example, required=(), *, mandatory=True, multipart=False, **rules):
    schema = model(fields) if isinstance(fields, str) else {**_input(list(required), fields), **rules}
    media = "multipart/form-data" if multipart else JSON
    op["requestBody"] = {"required": mandatory, "content": {media: {"schema": schema, "example": example}}}


def success(title, schema, example):
    return {"description": title, "content": {JSON: {"schema": model(schema), "example": example}}}


def result(op, title, description, schema=None, example=None, code=200):
    op.update(summary=title, description=description,
              responses={str(code): success(title, schema, example) if schema else {"description": title}})


def download(op, title, description, *media):
    result(op, title, description)
    op["responses"]["200"]["content"] = {mime: {"schema": FILE} for mime in media}


ERRORS = {
    "400": "Malformed request.",
    "401": "Missing, invalid, expired or revoked API key.",
    "403": "Check permissions, company settings and automation status.",
    "404": "Resource unavailable in this workspace.",
    "409": "Conflict. Check current record version and state before retrying.",
    "413": "Request exceeds the size limit.",
    "415": "Unsupported request media type.",
    "422": "Validation failed. Inspect the error and correct the input.",
    "429": "Rate limit reached. Wait before retrying.",
}


def finish(op):
    """Common errors stay in components so the contract remains small for clients."""
    for code in ERRORS:
        if code not in ("413", "415") or "requestBody" in op:
            op["responses"].setdefault(code, {"$ref": "#/components/responses/Failure" + code})
    for p in op["parameters"]:
        s = p["schema"]
        if "example" in p:
            continue
        if "example" in s or "default" in s or "enum" in s:
            p["example"] = s.get("example", s.get("default", (s.get("enum") or [None])[0]))
        elif s.get("type") == "integer":
            p["example"] = s.get("minimum", 1)
        elif s.get("format") == "date":
            p["example"] = DAY_2 if p["name"] in ("end", "to") else DAY_1
        elif s.get("pattern") == MONTH["pattern"]:
            p["example"] = "2027-04"
