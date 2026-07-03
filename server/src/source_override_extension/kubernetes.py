from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import yaml

from .settings import Settings


class KubernetesClient:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._client: httpx.AsyncClient | None = None

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _token(self) -> str:
        # Projected service-account tokens rotate during normal pod lifetime, so
        # read the token for each request instead of baking it into the client.
        return Path(self.settings.kubernetes_token_path).read_text(encoding="utf-8").strip()

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.settings.k8s_api_url,
                verify=self.settings.k8s_verify,
                timeout=self.settings.api_timeout_seconds,
            )
        return self._client

    def _headers(self, content_type: str | None = None) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {self._token()}"}
        if content_type is not None:
            headers["Content-Type"] = content_type
        return headers

    @staticmethod
    def _app_path(namespace: str, name: str) -> str:
        return f"/apis/argoproj.io/v1alpha1/namespaces/{namespace}/applications/{name}"

    async def get_application(self, namespace: str, name: str) -> dict[str, Any]:
        resp = await self._http().get(
            self._app_path(namespace, name),
            headers=self._headers(),
        )
        resp.raise_for_status()
        return resp.json()

    async def list_applications(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        continue_token: str | None = None
        while True:
            params: dict[str, str | int] = {"limit": self.settings.kubernetes_list_limit}
            if continue_token:
                params["continue"] = continue_token
            resp = await self._http().get(
                "/apis/argoproj.io/v1alpha1/applications",
                params=params,
                headers=self._headers(),
                timeout=self.settings.kubernetes_list_timeout_seconds,
            )
            resp.raise_for_status()
            body = resp.json()
            items.extend(body.get("items") or [])
            continue_token = (body.get("metadata") or {}).get("continue")
            if not continue_token:
                return items

    async def apply_application(
        self,
        manifest: dict[str, Any],
        *,
        field_manager: str,
        force: bool = True,
    ) -> dict[str, Any]:
        metadata = manifest.get("metadata") or {}
        namespace = metadata["namespace"]
        name = metadata["name"]
        resp = await self._http().patch(
            self._app_path(namespace, name),
            params={"fieldManager": field_manager, "force": str(force).lower()},
            content=yaml.safe_dump(manifest),
            headers=self._headers("application/apply-patch+yaml"),
        )
        resp.raise_for_status()
        return resp.json()

    async def merge_patch_application(
        self, namespace: str, name: str, patch: dict[str, Any]
    ) -> dict[str, Any]:
        resp = await self._http().patch(
            self._app_path(namespace, name),
            json=patch,
            headers=self._headers("application/merge-patch+json"),
        )
        resp.raise_for_status()
        return resp.json()

    async def json_patch_application(
        self, namespace: str, name: str, patch: list[dict[str, Any]]
    ) -> dict[str, Any]:
        resp = await self._http().patch(
            self._app_path(namespace, name),
            json=patch,
            headers=self._headers("application/json-patch+json"),
        )
        resp.raise_for_status()
        return resp.json()
