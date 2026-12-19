from filenest import AsyncFileNest

from app.core.config import settings


def create_filenest_client() -> AsyncFileNest:
    """The process-wide FileNest client. It holds the secret API key."""
    api_key = settings.FILENEST_API_KEY
    return AsyncFileNest(
        api_key=api_key.get_secret_value() if api_key else "",
        project_id=settings.FILENEST_PROJECT_ID or "",
        base_url=settings.filenest.base_url,
        timeout=settings.filenest.timeout_seconds,
        max_retries=settings.filenest.max_retries,
    )
