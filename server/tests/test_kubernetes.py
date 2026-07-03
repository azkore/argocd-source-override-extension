import respx
from httpx import Request, Response

from source_override_extension.kubernetes import KubernetesClient
from source_override_extension.settings import Settings


async def test_kubernetes_client_reads_service_account_token_per_request(tmp_path):
    token_path = tmp_path / "token"
    token_path.write_text("token-one", encoding="utf-8")
    settings = Settings(
        KUBERNETES_API_URL="https://kubernetes.example.test",
        KUBERNETES_TOKEN_PATH=str(token_path),
        KUBERNETES_CA_PATH=str(tmp_path / "missing-ca.crt"),
    )
    client = KubernetesClient(settings)

    with respx.mock(base_url="https://kubernetes.example.test") as router:
        route = router.get("/apis/argoproj.io/v1alpha1/namespaces/demo/applications/demo-app")
        route.side_effect = [
            Response(200, json={"kind": "Application"}),
            Response(200, json={"kind": "Application"}),
        ]

        await client.get_application("demo", "demo-app")
        token_path.write_text("token-two", encoding="utf-8")
        await client.get_application("demo", "demo-app")

    await client.aclose()

    assert route.calls[0].request.headers["authorization"] == "Bearer token-one"
    assert route.calls[1].request.headers["authorization"] == "Bearer token-two"


async def test_kubernetes_client_paginates_application_lists_and_uses_list_timeout(tmp_path):
    token_path = tmp_path / "token"
    token_path.write_text("token", encoding="utf-8")
    settings = Settings(
        KUBERNETES_API_URL="https://kubernetes.example.test",
        KUBERNETES_TOKEN_PATH=str(token_path),
        KUBERNETES_CA_PATH=str(tmp_path / "missing-ca.crt"),
        KUBERNETES_LIST_TIMEOUT_SECONDS=45,
        KUBERNETES_LIST_LIMIT=2,
    )
    client = KubernetesClient(settings)

    class CapturingHTTPClient:
        def __init__(self):
            self.calls = []

        async def get(self, path, **kwargs):
            self.calls.append((path, kwargs))
            request = Request("GET", f"https://kubernetes.example.test{path}")
            if len(self.calls) == 1:
                return Response(
                    200,
                    json={
                        "metadata": {"continue": "next-page"},
                        "items": [{"metadata": {"name": "one"}}],
                    },
                    request=request,
                )
            return Response(
                200,
                json={"metadata": {}, "items": [{"metadata": {"name": "two"}}]},
                request=request,
            )

        async def aclose(self):
            pass

    capture = CapturingHTTPClient()
    client._client = capture

    apps = await client.list_applications()

    await client.aclose()
    assert [app["metadata"]["name"] for app in apps] == ["one", "two"]
    assert capture.calls[0][1]["params"] == {"limit": 2}
    assert capture.calls[1][1]["params"] == {"limit": 2, "continue": "next-page"}
    assert capture.calls[0][1]["timeout"] == 45
    assert capture.calls[1][1]["timeout"] == 45
