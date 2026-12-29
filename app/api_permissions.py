"""Permission names are stable OpenAPI operation IDs, never caller-supplied paths."""
import re

from flask import abort, current_app, request

from .public_urls import public_origin

SCOPES = {"invoiceKey": "invoices", "expensesKey": "expenses", "reportsKey": "reports",
          "bankKey": "bank", "payrollKey": "payroll", "receiptUploadKey": "receipt_upload",
          "assistantKey": "assistant", "workspaceKey": "workspace"}


def describe_permissions(spec, *, workspace=False):
    from .api_protocol import CODES
    spec["info"]["version"] = "1.2.0"
    spec["components"]["schemas"]["Error"]["properties"].update(
        code={"type": "string", "description": "Machine-readable error category."},
        request_id={"type": "string", "description": "Same as the X-Request-ID header."})
    if workspace:
        spec["components"]["securitySchemes"]["partnerOAuth"] = {
            "type": "oauth2", "description": "Confidential clients. Authorization code and S256 PKCE.",
            "flows": {"authorizationCode": {
                "authorizationUrl": public_origin() + "/api/oauth/authorize",
                "tokenUrl": public_origin() + "/api/oauth/token",
                "scopes": {op["operationId"]: op["summary"] for methods in spec["paths"].values()
                           for op in methods.values()}}}}
    for path, methods in spec["paths"].items():
        for method, op in methods.items():
            security = op.get("security", spec["security"])
            scope = SCOPES[next(iter(security[0]))]
            op["x-key-scope"] = scope
            if scope != "assistant":
                op["x-permission"] = op["operationId"]
            if workspace:
                op["x-key-scope"] = "workspace"
                op["security"] = [{"workspaceKey": []}, {"partnerOAuth": [op["operationId"]]}]
            for code, response in op["responses"].items():
                if "$ref" in response:
                    response = spec["components"]["responses"][response["$ref"].split("/")[-1]]
                if code != "204":
                    response.setdefault("headers", {})["X-Request-ID"] = {
                        "schema": {"type": "string"}, "description": "ID for support and troubleshooting."}
                if code == "429":
                    response["headers"]["Retry-After"] = {"schema": {"type": "integer", "minimum": 1},
                                                          "description": "Wait this many seconds before retrying."}
                if code.isdigit() and int(code) >= 400:
                    media = response.get("content", {}).get("application/json", {})
                    if media.get("schema", {}).get("$ref") == "#/components/schemas/Error":
                        media["example"] = {"error": response["description"],
                            "code": CODES.get(int(code), "request_failed"), "request_id": "a" * 32}
            op.setdefault("tags", [path.removeprefix("/api/v1/").strip("/").split("/")[0]])
    return spec


def catalog():
    """Use the same static route and method pairs for the chooser and enforcement."""
    from .public_api_schema import invoice_api_schema
    from .workspace_api import workspace_spec, PREFIX

    if "permission_catalog" not in current_app.extensions:
        entries = {}
        for prefix, spec in (("", invoice_api_schema()), (PREFIX, workspace_spec())):
            for path, methods in spec["paths"].items():
                for method, operation in methods.items():
                    ident = operation.get("x-permission")
                    if not ident:
                        continue
                    scope = operation["x-key-scope"] if not prefix else "custom"
                    pattern = re.sub(r"\{[^}]+\}", "{}", prefix + path)
                    index = (method.upper(), pattern)
                    if index in entries:
                        raise RuntimeError("Ambiguous API permission.")
                    entries[index] = dict(id=ident, scope=scope, method=method.upper(), path=path,
                                          label=operation.get("summary", ident))
        current_app.extensions["permission_catalog"] = entries
    return current_app.extensions["permission_catalog"]


def validate_grants(scope, grants):
    options = {row["id"] for row in catalog().values() if row["scope"] == scope}
    if (not isinstance(grants, list) or not grants or len(grants) > len(options)
            or any(not isinstance(name, str) or name not in options for name in grants)
            or len(set(grants)) != len(grants)):
        abort(422, "Choose valid operations for this API key.")
    return grants


def check_operation(key, scope):
    if scope == "assistant" or (scope != "custom" and key.permissions is None):
        return
    # Match the server's registered URL rule, including the exact export format.
    rule = request.url_rule.rule
    if "<extension>" in rule:
        extension = request.view_args.get("extension")
        if extension not in {"csv", "zip", "pdf", "xlsx"}:
            abort(403)
        rule = rule.replace("<extension>", extension)
    pattern = re.sub(r"<int:\w+>", "{}", rule)
    method = "GET" if request.method == "HEAD" else request.method
    entry = catalog().get((method, pattern))
    if (not entry or entry["scope"] != scope or not isinstance(key.permissions, list)
            or entry["id"] not in key.permissions or (scope == "custom" and not key.expires_at)):
        abort(403, "This key does not grant this operation.")
