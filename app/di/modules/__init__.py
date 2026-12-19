"""One module per domain: a `<Name>Container` with a Factory for its repository
and its service. Register it in app/di/container.py.

    class WardContainer(containers.DeclarativeContainer):
        core = providers.DependenciesContainer()

        ward_repository = providers.Factory(
            WardRepository, session_factory=core.database.provided.session
        )
        ward_service = providers.Factory(WardService, repository=ward_repository)
"""
