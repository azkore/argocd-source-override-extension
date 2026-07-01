import respx
from httpx import Response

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
