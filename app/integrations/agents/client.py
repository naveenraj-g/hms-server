"""Client for the AI agents service. Only this package talks HTTP to it."""

from typing import Any

import httpx

from app.auth.models import AuthUser
from app.core.config import AgentsConfig, settings
from app.core.logging import get_logger
from app.errors.infrastructure import AgentServiceError

logger = get_logger(__name__)


class AgentsClient:
    def __init__(self, config: AgentsConfig):
        self._http = httpx.AsyncClient(
            base_url=config.base_url, timeout=config.timeout_seconds
        )

    async def consultation_workflow(
        self, actor: AuthUser, conversation: list[str]
    ) -> dict[str, Any]:
        """SOAP note, assessment and clinical extraction from one conversation.

        `conversation` is one string per turn, e.g. "Doctor: What brings you in?".
        Returns `{soap, assessment, clinicalExtraction}` as the agent sent it.
        """
        try:
            response = await self._http.post(
                "/api/agent/consultation-workflow",
                json={"conversation": conversation},
                headers={"Authorization": f"Bearer {actor.token}"},
            )
        except httpx.HTTPError as exc:
            raise AgentServiceError(cause=exc) from exc
        if not response.is_success:
            # The body can echo the patient's words, so only the status is kept.
            logger.warning(
                "Agent refused a request",
                extra={"event": "agents.refused", "status": response.status_code},
            )
            raise AgentServiceError(detail=f"HTTP {response.status_code}")
        try:
            body = response.json()
        except ValueError as exc:
            raise AgentServiceError(cause=exc) from exc
        if not isinstance(body, dict):
            raise AgentServiceError(detail="unexpected answer")
        return body


def create_agents_client() -> AgentsClient:
    return AgentsClient(settings.agents)
