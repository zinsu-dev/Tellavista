"""Keep exported schema IDs stable when their Python modules move."""

from typing import Any

from fastapi import FastAPI

# FastAPI qualifies duplicate class names with their Python module. The
# generated TypeScript client already uses these four published component IDs.
_PUBLISHED_COMPONENT_IDS = {
    "identity__schemas__PathIn": "app__api__v1__domains__identity__schemas__PathIn",
    "skills__content_routes__PathIn": "app__api__v1__domains__skills__content_routes__PathIn",
    "verification__schemas__ReviewOut": "app__api__v1__domains__verification__schemas__ReviewOut",
    "work__schemas__ReviewOut": "app__api__v1__domains__work__schemas__ReviewOut",
}
_SCHEMA_PREFIX = "#/components/schemas/"


def _rewrite_refs(value: Any, replacements: dict[str, str]) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if key == "$ref" and isinstance(child, str) and child in replacements:
                value[key] = replacements[child]
            else:
                _rewrite_refs(child, replacements)
    elif isinstance(value, list):
        for child in value:
            _rewrite_refs(child, replacements)


class NelavistaAPI(FastAPI):
    """FastAPI application with backward-compatible OpenAPI schema IDs."""

    def openapi(self) -> dict[str, Any]:
        if self.openapi_schema is not None:
            return self.openapi_schema

        document = super().openapi()
        schemas = document.get("components", {}).get("schemas", {})
        replacements = {}
        for generated_id, published_id in _PUBLISHED_COMPONENT_IDS.items():
            if generated_id not in schemas:
                continue
            if published_id in schemas:
                raise RuntimeError(f"Duplicate published schema ID: {published_id}")
            schemas[published_id] = schemas.pop(generated_id)
            replacements[_SCHEMA_PREFIX + generated_id] = _SCHEMA_PREFIX + published_id
        _rewrite_refs(document, replacements)
        return document
