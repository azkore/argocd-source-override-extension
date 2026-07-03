import pytest
import httpx
from httpx import ASGITransport, AsyncClient

from source_override_extension.server import create_app
from source_override_extension.settings import Settings


def make_application(
    name: str = "demo-app",
    namespace: str = "demo",
    *,
    sources: list[dict] | None = None,
    annotations: dict[str, str] | None = None,
) -> dict:
    return {
        "apiVersion": "argoproj.io/v1alpha1",
        "kind": "Application",
        "metadata": {
            "name": name,
            "namespace": namespace,
            "annotations": annotations or {},
        },
        "spec": {
            "sources": sources
            or [
                {
                    "repoURL": "https://github.com/example-org/demo-app.git",
                    "targetRevision": "main",
                    "path": "apps/demo-app/env",
                }
            ],
            "project": "demo-project",
            "destination": {"namespace": "demo", "server": "https://kubernetes.default.svc"},
        },
    }


class FakeKubernetesClient:
    def __init__(self, app: dict):
        self.app = app
        self.apps = [app]
        self.applied: list[tuple[dict, str, bool]] = []
        self.merge_patches: list[dict] = []
        self.json_patches: list[list[dict]] = []

    async def aclose(self) -> None:
        pass

    async def get_application(self, namespace: str, name: str) -> dict:
        for app in self.apps:
            if app["metadata"]["namespace"] == namespace and app["metadata"]["name"] == name:
                self.app = app
                return app
        raise AssertionError(f"unexpected app lookup {namespace}/{name}")

    async def list_applications(self) -> list[dict]:
        return self.apps

    async def apply_application(self, manifest: dict, *, field_manager: str, force: bool = True) -> dict:
        self.applied.append((manifest, field_manager, force))
        metadata = manifest.get("metadata") or {}
        annotations = metadata.get("annotations")
        if annotations:
            self.app.setdefault("metadata", {}).setdefault("annotations", {}).update(annotations)
        spec = manifest.get("spec")
        if spec:
            self.app.setdefault("spec", {}).update(spec)
        return self.app

    async def merge_patch_application(self, namespace: str, name: str, patch: dict) -> dict:
        self.merge_patches.append(patch)
        annotations = patch.get("metadata", {}).get("annotations", {})
        current = self.app.setdefault("metadata", {}).setdefault("annotations", {})
        for key, value in annotations.items():
            if value is None:
                current.pop(key, None)
            else:
                current[key] = value
        return self.app

    async def json_patch_application(self, namespace: str, name: str, patch: list[dict]) -> dict:
        self.json_patches.append(patch)
        current = self.app.setdefault("metadata", {}).setdefault("annotations", {})
        for op in patch:
            key = op["path"].removeprefix("/metadata/annotations/").replace("~1", "/").replace("~0", "~")
            if op["op"] == "test":
                if current.get(key) != op.get("value"):
                    request = httpx.Request("PATCH", "https://kubernetes.example/apis/applications")
                    response = httpx.Response(
                        409,
                        json={"kind": "Status", "message": "json patch test failed"},
                        request=request,
                    )
                    raise httpx.HTTPStatusError("conflict", request=request, response=response)
            elif op["op"] == "remove":
                current.pop(key, None)
        return self.app


@pytest.fixture
def settings() -> Settings:
    return Settings()


@pytest.fixture
def proxy_headers() -> dict[str, str]:
    return {
        "Argocd-Application-Name": "demo:demo-app",
        "Argocd-Project-Name": "demo-project",
        "Argocd-Username": "alice@example.com",
        "Argocd-User-Groups": "platform,developers",
    }


@pytest.fixture
async def client(settings: Settings):
    fake = FakeKubernetesClient(make_application())
    app = create_app(settings, fake)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as http:
        http.fake_kubernetes = fake  # type: ignore[attr-defined]
        http.settings = settings  # type: ignore[attr-defined]
        yield http
