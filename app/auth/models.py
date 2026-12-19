from dataclasses import dataclass, field


@dataclass
class AuthUser:
    """Immutable snapshot of the authenticated caller's identity for a single
    request, built from the verified JWT after get_current_user succeeds.

    sub:    JWT `sub` claim — stable user id, used as created_by/updated_by
            on writes so audit fields can't be spoofed via the request body.
    org_id: JWT `activeOrganizationId` claim — the organization the caller is
            acting for, and the tenant every query is scoped to.
    """

    sub: str
    org_id: str
    # The caller's bearer token, forwarded to fhir-server. Never logged.
    token: str = field(default="", repr=False)
