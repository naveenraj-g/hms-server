"""Shared list-endpoint query parameters (`Depends(ListParams)`) and sort resolution."""

from __future__ import annotations

from typing import Literal

from fastapi import Query

from app.core.config import settings

# Read once at import time, same as every other config-driven default in this
# codebase (e.g. Database's slow_query_ms) — a config edit takes effect on
# restart, consistent with how configs/config.yaml is documented to work.
_DEFAULT_LIMIT = settings.pagination.default_limit
_MAX_LIMIT = settings.pagination.max_limit


class ListParams:
    """FastAPI class-based dependency for the universal list-endpoint params."""

    def __init__(
        self,
        limit: int = Query(
            _DEFAULT_LIMIT, ge=1, le=_MAX_LIMIT, description="Page size."
        ),
        offset: int = Query(0, ge=0, description="Number of rows to skip."),
        sort: str | None = Query(
            None,
            description="Field to sort by. Prefix with '-' for descending (e.g. '-birth_date').",
        ),
        total_mode: Literal["accurate", "none"] = Query(
            "accurate",
            description=(
                "'accurate' runs a COUNT(*) and returns the real total. "
                "'none' skips it entirely (total is returned as null) — use this "
                "on large tables when the caller only needs the current page."
            ),
        ),
    ):
        self.limit = limit
        self.offset = offset
        self.sort = sort
        self.total_mode = total_mode


def resolve_sort(
    sort: str | None,
    sortable_fields: dict[str, object],
    default_column,
    *,
    default_desc: bool = True,
):
    """
    Resolve a `sort` query string (e.g. "-birth_date") against a resource's
    map of {public field name: SQLAlchemy column}, returning (column, desc).

    Falls back to (default_column, default_desc) when `sort` is None or
    doesn't name a recognized field — an unrecognized sort field is silently
    ignored rather than raising, since a harmless typo in `sort` shouldn't
    fail an otherwise-valid list request.
    """
    if not sort:
        return default_column, default_desc
    desc = sort.startswith("-")
    field_name = sort[1:] if desc else sort
    column = sortable_fields.get(field_name)
    if column is None:
        return default_column, default_desc
    return column, desc
