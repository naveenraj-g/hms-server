"""Router discovery.

Every router package is imported here and listed in `__all__`; which of them are
mounted is decided by `routes.enabled` in configs/config.yaml. To add one:

    from . import ward as ward
    __all__ = ["ward"]

where `ward` exposes `router = APIRouter(prefix="/wards", tags=["Wards"])`, and
add "ward" to `routes.enabled`.
"""

import inspect
import sys

from fastapi import APIRouter

from . import consultation_note as consultation_note
from . import files as files

__all__: list[str] = ["consultation_note", "files"]


def discover_routers() -> dict[str, APIRouter]:
    """The `router: APIRouter` of every name in `__all__`.

    Restricted to `__all__` rather than every submodule bound on the package:
    Python binds any imported submodule onto it, which would mount a router
    that was never meant to be discovered.
    """
    here = sys.modules[__name__]
    result: dict[str, APIRouter] = {}
    for name in __all__:
        mod = getattr(here, name, None)
        if inspect.ismodule(mod) and isinstance(
            getattr(mod, "router", None), APIRouter
        ):
            result[name] = mod.router
    return result
