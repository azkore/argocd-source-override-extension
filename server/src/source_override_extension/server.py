import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, Header, Query, Request, status
from fastapi.responses import JSONResponse

from .auth import ProxyContext, parse_proxy_context
from .kubernetes import KubernetesClient
from .models import ExtensionConfig, OverrideRequest, OverrideStatus, TTLOption
from .service import SourceOverrideService
from .settings import Settings


log = logging.getLogger(__name__)


def create_app(settings: Settings | None = None, kubernetes: KubernetesClient | None = None) -> FastAPI:
    settings = settings or Settings()
    kubernetes = kubernetes or KubernetesClient(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        reaper_task = None
        if app.state.settings.expiry_reaper_enabled:
            reaper_task = asyncio.create_task(_run_expiry_reaper(app.state.settings, app.state.kubernetes))
        try:
            yield
        finally:
            if reaper_task is not None:
                reaper_task.cancel()
                with suppress(asyncio.CancelledError):
                    await reaper_task
            await app.state.kubernetes.aclose()

    app = FastAPI(
        title="Argo CD Source Override Extension",
        description="Temporarily pin Argo CD Applications to a source revision via SSA ownership.",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.kubernetes = kubernetes

    @app.exception_handler(httpx.HTTPStatusError)
    async def kubernetes_http_error_handler(request: Request, exc: httpx.HTTPStatusError):
        del request
        message = exc.response.text or exc.response.reason_phrase
        try:
            body = exc.response.json()
        except ValueError:
            body = None
        if isinstance(body, dict):
            message = body.get("message") or body.get("reason") or message
        return JSONResponse(status_code=exc.response.status_code, content={"detail": message})

    def get_settings(request: Request) -> Settings:
        return request.app.state.settings

    def get_kubernetes(request: Request) -> KubernetesClient:
        return request.app.state.kubernetes

    def get_proxy_context(
        app_namespace: Annotated[str, Query(alias="appNamespace")],
        app_name: str | None = None,
        app: Annotated[str | None, Query(alias="app")] = None,
        argocd_application_name: Annotated[str | None, Header()] = None,
        argocd_project_name: Annotated[str | None, Header()] = None,
        argocd_username: Annotated[str | None, Header()] = None,
        argocd_user_groups: Annotated[str | None, Header()] = None,
    ) -> ProxyContext:
        requested_name = app_name or app
        return parse_proxy_context(
            requested_namespace=app_namespace,
            requested_name=requested_name or "",
            application_header=argocd_application_name,
            project_header=argocd_project_name,
            username_header=argocd_username,
            groups_header=argocd_user_groups,
        )

    SettingsDep = Annotated[Settings, Depends(get_settings)]
    KubernetesDep = Annotated[KubernetesClient, Depends(get_kubernetes)]
    ProxyDep = Annotated[ProxyContext, Depends(get_proxy_context)]

    @app.get("/healthz", status_code=status.HTTP_200_OK)
    async def healthz():
        return {"status": "ok"}

    @app.get("/api/v1/config", response_model=ExtensionConfig)
    async def get_config(cfg: SettingsDep):
        return ExtensionConfig(
            default_ttl_seconds=cfg.default_ttl_seconds,
            max_ttl_seconds=cfg.max_ttl_seconds,
            ttl_options=[
                TTLOption(label=cfg.ttl_option_label(seconds), seconds=seconds)
                for seconds in cfg.ttl_options
            ],
        )

    @app.get("/api/v1/overrides/{app_name}", response_model=OverrideStatus)
    async def get_override(
        app_name: str,
        app_namespace: Annotated[str, Query(alias="appNamespace")],
        cfg: SettingsDep,
        kube: KubernetesDep,
        ctx: ProxyDep,
    ):
        return await SourceOverrideService(cfg, kube).status(app_namespace, app_name, ctx)

    @app.get("/api/v1/overrides", response_model=OverrideStatus)
    async def get_override_query(
        app: Annotated[str, Query(alias="app")],
        app_namespace: Annotated[str, Query(alias="appNamespace")],
        cfg: SettingsDep,
        kube: KubernetesDep,
        ctx: ProxyDep,
    ):
        return await SourceOverrideService(cfg, kube).status(app_namespace, app, ctx)

    @app.post("/api/v1/overrides/{app_name}", response_model=OverrideStatus)
    async def set_override(
        app_name: str,
        request: OverrideRequest,
        app_namespace: Annotated[str, Query(alias="appNamespace")],
        cfg: SettingsDep,
        kube: KubernetesDep,
        ctx: ProxyDep,
    ):
        return await SourceOverrideService(cfg, kube).set_override(
            app_namespace, app_name, request, ctx
        )

    @app.delete("/api/v1/overrides/{app_name}", response_model=OverrideStatus)
    async def clear_override(
        app_name: str,
        app_namespace: Annotated[str, Query(alias="appNamespace")],
        cfg: SettingsDep,
        kube: KubernetesDep,
        ctx: ProxyDep,
    ):
        return await SourceOverrideService(cfg, kube).clear_override(app_namespace, app_name, ctx)

    return app


async def _run_expiry_reaper(settings: Settings, kubernetes: KubernetesClient) -> None:
    service = SourceOverrideService(settings, kubernetes)
    while True:
        try:
            cleared = await service.clear_expired_overrides()
            if cleared:
                log.info("cleared %d expired source override(s)", cleared)
        except Exception:  # pragma: no cover - defensive log for long-running sidecar
            log.exception("source override expiry reaper failed")
        await asyncio.sleep(settings.expiry_reaper_interval_seconds)
