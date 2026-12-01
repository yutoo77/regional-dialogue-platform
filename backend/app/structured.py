"""Strict transport schema, separate from survey schemas and domain validation."""
from copy import deepcopy


def strict_output_schema(model):
    document = deepcopy(model.model_json_schema())

    def visit(node):
        if isinstance(node, dict):
            node.pop("default", None)
            node.pop("title", None)
            if node.get("type") == "object":
                node["additionalProperties"] = False
                node["required"] = list(node.get("properties", {}))
            for child in node.values():
                visit(child)
        elif isinstance(node, list):
            for child in node:
                visit(child)

    visit(document)
    return document


def require_explicit_fields(value, schema):
    """Reject omitted defaulted fields before Pydantic applies defaults.

    Value types, bounds and business invariants are validated by Pydantic next.
    """
    def check(item, node):
        if "$ref" in node:
            return check(item, schema["$defs"][node["$ref"].removeprefix("#/$defs/")])
        if "enum" in node and item not in node["enum"]:
            raise ValueError("Strict output choice does not match the transport schema")
        if "anyOf" in node:
            # Union branches in the domain models have distinct primitive types.
            for branch in node["anyOf"]:
                kind = branch.get("type")
                if ((kind == "null" and item is None) or (kind == "string" and isinstance(item, str))
                        or (kind == "boolean" and type(item) is bool)
                        or (kind in ("integer", "number") and type(item) in (int, float))):
                    return check(item, branch)
            return
        if node.get("type") == "object" and isinstance(item, dict):
            if set(item) != set(node.get("properties", {})):
                raise ValueError("Strict output fields do not match the transport schema")
            for key, child in item.items():
                check(child, node["properties"][key])
        if node.get("type") == "array" and isinstance(item, list):
            for child in item:
                check(child, node["items"])
    check(value, schema)
