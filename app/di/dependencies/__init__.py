"""One module per domain: the FastAPI dependency that hands a router its service.

@inject
def get_ward_service(
    service: WardService = Depends(Provide[Container.ward.ward_service]),
) -> WardService:
    return service
"""
