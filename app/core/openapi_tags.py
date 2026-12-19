"""Tag descriptions for the docs. Only tags of mounted routers are published."""

OPENAPI_TAGS: list[dict[str, str]] = [
    {"name": "Health", "description": "Liveness and readiness probes."},
    {"name": "Files", "description": "Upload tokens and download URLs (FileNest)."},
    {
        "name": "Consultation notes",
        "description": "The doctor's draft note, its items and the AI suggestions.",
    },
]
