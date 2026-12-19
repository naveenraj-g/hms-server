from typing import Any

# Shared sub-schemas (Pydantic `$defs`) collected from every response schema built with
# `inline_schema()`. app.main's custom OpenAPI hook publishes them under `components.schemas`, once
# each, so a large model is described once instead of
# being copied into every route that mentions it.
COMPONENT_SCHEMAS: dict[str, dict] = {}

_DEFS_PREFIX = "#/$defs/"
_COMPONENTS_PREFIX = "#/components/schemas/"


def _rewrite(node: Any) -> Any:
    """Point every `#/$defs/X` reference at `#/components/schemas/X`."""
    if isinstance(node, dict):
        out = {}
        for key, value in node.items():
            if (
                key == "$ref"
                and isinstance(value, str)
                and value.startswith(_DEFS_PREFIX)
            ):
                out[key] = _COMPONENTS_PREFIX + value[len(_DEFS_PREFIX) :]
            elif key != "$defs":
                out[key] = _rewrite(value)
        return out
    if isinstance(node, list):
        return [_rewrite(item) for item in node]
    return node


def inline_schema(schema: dict) -> dict:
    """
    Make a Pydantic `model_json_schema()` safe to embed in a route's `responses={}`.

    `$defs` references do not resolve once embedded, so the definitions move into
    COMPONENT_SCHEMAS (published as `components.schemas`) and references are rewritten.
    """
    for name, definition in schema.get("$defs", {}).items():
        rewritten = _rewrite(definition)
        existing = COMPONENT_SCHEMAS.get(name)
        if existing is not None and existing != rewritten:
            raise ValueError(
                f"Two different schemas are both named {name!r}; rename one of the Pydantic "
                "classes so OpenAPI can publish both."
            )
        COMPONENT_SCHEMAS[name] = rewritten
    return _rewrite(schema)
