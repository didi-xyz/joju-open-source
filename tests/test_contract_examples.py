"""Run in CI with requirements-dev.txt. Reject broken refs, examples and formats."""

import json

from jsonschema import Draft202012Validator
from openapi_spec_validator import validate
import pytest

from test_backend import app  # noqa: F401


def validate_example(spec, schema, instance, label):
    validator = Draft202012Validator(
        {"components": spec["components"], **schema}, format_checker=Draft202012Validator.FORMAT_CHECKER
    )
    errors = list(validator.iter_errors(instance))
    assert not errors, [(label, e.json_path, e.message[:220]) for e in errors]


def check_examples(spec):
    count = 0
    for group in ("paths", "webhooks"):
        for route, methods in spec.get(group, {}).items():
            for method, op in methods.items():
                for param in op.get("parameters", []):
                    if "example" in param:
                        count += 1
                        validate_example(
                            spec, param["schema"], param["example"], (route, method, param["name"])
                        )
                parts = [("body", op.get("requestBody", {})), *op["responses"].items()]
                for status, part in parts:
                    if "$ref" in part:
                        part = spec["components"]["responses"][part["$ref"].split("/")[-1]]
                    for media, info in part.get("content", {}).items():
                        if media not in ("application/json", "multipart/form-data"):
                            continue
                        key = (route, method, status)
                        examples = [
                            entry["value"] for entry in info.get("examples", {}).values() if "value" in entry
                        ]
                        if "example" in info:
                            examples.append(info["example"])
                        assert examples, key
                        for example in examples:
                            validate_example(spec, info["schema"], example, key)
                            count += 1
    return count


@pytest.mark.parametrize("url", ["/openapi.json", "/api-docs/workspace.json"])
def test_entire_published_contract(app, url):
    spec = app.test_client().get(url).json
    validate(spec)
    assert check_examples(spec) >= 40
    print(url, sum(len(v) for v in spec["paths"].values()), "operations", len(json.dumps(spec)), "bytes")
