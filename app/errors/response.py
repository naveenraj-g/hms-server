"""The one error body this API returns:

{"error": {"code": "...", "message": "...", "details": [...]}, "request_id": "..."}
"""

from typing import Any

from fastapi.responses import JSONResponse

from app.core.request_context import request_id_ctx_var


def error_response(
    status_code: int,
    code: str,
    message: str,
    details: list[dict[str, Any]] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    request_id = request_id_ctx_var.get()
    error: dict[str, Any] = {"code": code, "message": message}
    if details:
        error["details"] = details
    headers = dict(headers or {})
    if request_id:
        headers["X-Request-ID"] = request_id
    return JSONResponse(
        status_code=status_code,
        content={"error": error, "request_id": request_id},
        headers=headers,
    )
