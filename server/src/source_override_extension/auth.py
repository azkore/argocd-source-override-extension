from dataclasses import dataclass

from fastapi import HTTPException, status


@dataclass(frozen=True)
class ProxyContext:
    app_namespace: str
    app_name: str
    project: str | None
    username: str | None
    groups: tuple[str, ...]


def parse_proxy_context(
    *,
    requested_namespace: str,
    requested_name: str,
    application_header: str | None,
    project_header: str | None,
    username_header: str | None,
    groups_header: str | None,
) -> ProxyContext:
    """Validate Argo proxy headers against the requested app identity.

    Argo proxy extensions inject application/project/user headers after RBAC.
    The backend does not authenticate direct callers; it trusts these headers
    only because argocd-server is expected to be the sole caller. Keep the
    backend localhost-only unless real authentication is added.

    This check only confirms the routed request matches the app named by the
    trusted proxy context, so a proxied request cannot ask the backend to mutate
    a different app.
    """

    for value in (requested_namespace, requested_name):
        if not value or "/" in value or ":" in value:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="application namespace and name must be simple resource names",
            )

    if not application_header:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="missing Argo CD application context header",
        )

    if ":" in application_header:
        header_namespace, header_name = application_header.split(":", 1)
    elif "/" in application_header:
        header_namespace, header_name = application_header.split("/", 1)
    else:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Argo CD application context header must include namespace",
        )

    if header_namespace != requested_namespace or header_name != requested_name:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="request app does not match Argo CD proxy context",
        )

    groups = tuple(
        group.strip()
        for group in (groups_header or "").split(",")
        if group.strip()
    )
    return ProxyContext(
        app_namespace=requested_namespace,
        app_name=requested_name,
        project=project_header,
        username=username_header,
        groups=groups,
    )
