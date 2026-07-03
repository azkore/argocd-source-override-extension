from datetime import timedelta

import httpx

from conftest import make_application

from source_override_extension.models import utc_now
from source_override_extension.service import EXPIRES_AT_ANNOTATION, REVISION_ANNOTATION, SourceOverrideService


async def test_config_exposes_backend_capabilities(client):
    resp = await client.get("/api/v1/config")

    assert resp.status_code == 200
    assert resp.json() == {
        "default_ttl_seconds": 3600,
        "max_ttl_seconds": 86400,
        "ttl_options": [
            {"label": "5 minutes", "seconds": 300},
            {"label": "15 minutes", "seconds": 900},
            {"label": "30 minutes", "seconds": 1800},
            {"label": "1 hour", "seconds": 3600},
            {"label": "4 hours", "seconds": 14400},
            {"label": "6 hours", "seconds": 21600},
            {"label": "8 hours", "seconds": 28800},
            {"label": "1 day", "seconds": 86400},
        ],
    }


async def test_set_override_applies_sources_with_source_override_manager(client, proxy_headers):
    resp = await client.post(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
        json={"revision": "feat/test-source-override", "reason": "testing PR 123"},
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["active"] is True
    assert body["in_effect"] is True
    assert body["requested_revision"] == "feat/test-source-override"
    assert body["live_revisions"] == ["feat/test-source-override"]

    fake = client.fake_kubernetes
    assert len(fake.applied) == 1
    manifest, manager, force = fake.applied[0]
    assert manager == "argocd-source-override"
    assert force is True
    assert manifest["spec"]["sources"][0]["targetRevision"] == "feat/test-source-override"
    annotations = manifest["metadata"]["annotations"]
    assert annotations["argocd-source-override/revision"] == "feat/test-source-override"
    assert annotations["argocd-source-override/requested-by"] == "alice@example.com"
    assert annotations["argocd-source-override/reason"] == "testing PR 123"
    assert annotations["argocd-source-override/source-index"] == "0"


async def test_set_override_supports_single_source_applications(client, proxy_headers):
    fake = client.fake_kubernetes
    fake.app["spec"].pop("sources")
    fake.app["spec"]["source"] = {
        "repoURL": "https://github.com/example-org/demo-app.git",
        "targetRevision": "main",
        "path": "apps/demo-app/env",
    }

    resp = await client.post(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
        json={"revision": "feat/single-source"},
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["in_effect"] is True
    assert body["live_revisions"] == ["feat/single-source"]
    applied = fake.applied[0][0]
    assert applied["spec"]["source"]["targetRevision"] == "feat/single-source"
    assert applied["metadata"]["annotations"]["argocd-source-override/original-source"]
    assert applied["metadata"]["annotations"]["argocd-source-override/source-index"] == "0"


async def test_status_checks_only_recorded_source_index(client, proxy_headers):
    fake = client.fake_kubernetes
    fake.app["spec"]["sources"] = [
        {"repoURL": "https://example.com/one.git", "targetRevision": "main"},
        {"repoURL": "https://example.com/two.git", "targetRevision": "feat/test-source-override"},
    ]
    fake.app["metadata"]["annotations"] = {
        "argocd-source-override/revision": "feat/test-source-override",
        "argocd-source-override/source-index": "0",
    }

    resp = await client.get(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["in_effect"] is False
    assert body["warning"] == "override metadata is present but live targetRevision does not match"


async def test_status_without_source_index_is_not_in_effect_for_multi_source_apps(
    client, proxy_headers
):
    fake = client.fake_kubernetes
    fake.app["spec"]["sources"] = [
        {"repoURL": "https://example.com/one.git", "targetRevision": "main"},
        {"repoURL": "https://example.com/two.git", "targetRevision": "feat/test-source-override"},
    ]
    fake.app["metadata"]["annotations"] = {
        "argocd-source-override/revision": "feat/test-source-override",
    }

    resp = await client.get(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
    )

    assert resp.status_code == 200
    assert resp.json()["in_effect"] is False


async def test_status_reports_reset_when_annotation_and_live_revision_disagree(client, proxy_headers):
    fake = client.fake_kubernetes
    fake.app["metadata"]["annotations"] = {
        "argocd-source-override/revision": "feat/test-source-override",
        "argocd-source-override/requested-by": "alice@example.com",
    }
    fake.app["spec"]["sources"][0]["targetRevision"] = "main"

    resp = await client.get(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["active"] is True
    assert body["in_effect"] is False
    assert body["warning"] == "override metadata is present but live targetRevision does not match"


async def test_status_marks_expired_override_as_not_in_effect(client, proxy_headers):
    fake = client.fake_kubernetes
    fake.app["metadata"]["annotations"] = {
        "argocd-source-override/revision": "feat/test-source-override",
        "argocd-source-override/expires-at": (utc_now() - timedelta(minutes=1)).isoformat(),
    }
    fake.app["spec"]["sources"][0]["targetRevision"] = "feat/test-source-override"

    resp = await client.get(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["active"] is True
    assert body["in_effect"] is False
    assert body["warning"] == "override has expired and is waiting to be cleared"


async def test_status_query_route_matches_ui_contract(client, proxy_headers):
    resp = await client.get(
        "/api/v1/overrides",
        params={"appNamespace": "demo", "app": "demo-app"},
        headers=proxy_headers,
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["app_namespace"] == "demo"
    assert body["app_name"] == "demo-app"
    assert body["active"] is False


async def test_set_override_accepts_ui_camel_case_request_fields(client, proxy_headers):
    fake = client.fake_kubernetes
    fake.app["spec"]["sources"] = [
        {"repoURL": "https://example.com/one.git", "targetRevision": "main"},
        {"repoURL": "https://example.com/two.git", "targetRevision": "main"},
    ]

    resp = await client.post(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
        json={
            "revision": "feat/test-source-override",
            "sourceRepoURL": "https://example.com/two.git",
            "ttlSeconds": 3600,
        },
    )

    assert resp.status_code == 200
    applied = client.fake_kubernetes.applied[0][0]
    assert applied["spec"]["sources"][1]["targetRevision"] == "feat/test-source-override"


async def test_multi_source_requires_source_selector(client, proxy_headers):
    fake = client.fake_kubernetes
    fake.app["spec"]["sources"] = [
        {"repoURL": "https://example.com/one.git", "targetRevision": "main"},
        {"repoURL": "https://example.com/two.git", "targetRevision": "main"},
    ]

    resp = await client.post(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
        json={"revision": "feat/test-source-override"},
    )

    assert resp.status_code == 400
    assert "source_index or source_repo_url" in resp.text


async def test_source_repo_selector_updates_matching_source(client, proxy_headers):
    fake = client.fake_kubernetes
    fake.app["spec"]["sources"] = [
        {"repoURL": "https://example.com/one.git", "targetRevision": "main"},
        {"repoURL": "https://example.com/two.git", "targetRevision": "main"},
    ]

    resp = await client.post(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
        json={
            "revision": "feat/test-source-override",
            "source_repo_url": "https://example.com/two.git",
        },
    )

    assert resp.status_code == 200
    applied = client.fake_kubernetes.applied[0][0]
    assert applied["spec"]["sources"] == [
        {"repoURL": "https://example.com/one.git", "targetRevision": "main"},
        {"repoURL": "https://example.com/two.git", "targetRevision": "feat/test-source-override"},
    ]


async def test_replace_override_uses_original_sources_as_base(client, proxy_headers):
    fake = client.fake_kubernetes
    fake.app["spec"]["sources"] = [
        {"repoURL": "https://example.com/one.git", "targetRevision": "main"},
        {"repoURL": "https://example.com/two.git", "targetRevision": "main"},
    ]

    first = await client.post(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
        json={"revision": "feat/one", "sourceIndex": 0},
    )
    assert first.status_code == 200

    second = await client.post(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
        json={"revision": "feat/two", "sourceIndex": 1},
    )
    assert second.status_code == 200

    manifest = fake.applied[-1][0]
    assert manifest["spec"]["sources"] == [
        {"repoURL": "https://example.com/one.git", "targetRevision": "main"},
        {"repoURL": "https://example.com/two.git", "targetRevision": "feat/two"},
    ]


async def test_replace_override_rejects_stale_original_source_snapshot(client, proxy_headers):
    fake = client.fake_kubernetes
    fake.app["spec"]["sources"] = [
        {"repoURL": "https://example.com/one.git", "targetRevision": "main", "path": "old"},
    ]
    first = await client.post(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
        json={"revision": "feat/one"},
    )
    assert first.status_code == 200
    fake.app["spec"]["sources"] = [
        {"repoURL": "https://example.com/one.git", "targetRevision": "main", "path": "new"},
    ]

    second = await client.post(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
        json={"revision": "feat/two"},
    )

    assert second.status_code == 409
    assert "live source shape differs" in second.text


async def test_replace_override_rejects_non_overridden_source_revision_drift(
    client, proxy_headers
):
    fake = client.fake_kubernetes
    fake.app["spec"]["sources"] = [
        {"repoURL": "https://example.com/one.git", "targetRevision": "main"},
        {"repoURL": "https://example.com/two.git", "targetRevision": "main"},
    ]
    first = await client.post(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
        json={"revision": "feat/one", "sourceIndex": 0},
    )
    assert first.status_code == 200
    fake.app["spec"]["sources"] = [
        {"repoURL": "https://example.com/one.git", "targetRevision": "feat/one"},
        {"repoURL": "https://example.com/two.git", "targetRevision": "release/new"},
    ]

    second = await client.post(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
        json={"revision": "feat/two", "sourceIndex": 0},
    )

    assert second.status_code == 409
    assert "live source shape differs" in second.text


async def test_replace_override_rejects_missing_source_index_on_multi_source_snapshot(
    client, proxy_headers
):
    fake = client.fake_kubernetes
    fake.app["spec"]["sources"] = [
        {"repoURL": "https://example.com/one.git", "targetRevision": "feat/one"},
        {"repoURL": "https://example.com/two.git", "targetRevision": "main"},
    ]
    fake.app["metadata"]["annotations"] = {
        "argocd-source-override/revision": "feat/one",
        "argocd-source-override/original-sources": '[{"repoURL":"https://example.com/one.git","targetRevision":"main"},{"repoURL":"https://example.com/two.git","targetRevision":"main"}]',
    }

    resp = await client.post(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
        json={"revision": "feat/replace", "sourceIndex": 0},
    )

    assert resp.status_code == 409
    assert "source index metadata is missing" in resp.text


async def test_replace_override_rejects_wrong_type_original_source_snapshot(client, proxy_headers):
    fake = client.fake_kubernetes
    fake.app["metadata"]["annotations"] = {
        "argocd-source-override/revision": "feat/test-source-override",
        "argocd-source-override/original-sources": '{"not":"a list"}',
    }

    resp = await client.post(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
        json={"revision": "feat/replace"},
    )

    assert resp.status_code == 409
    assert "original sources metadata is malformed" in resp.text


async def test_clear_override_restores_original_sources_and_releases_manager(client, proxy_headers):
    await client.post(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
        json={"revision": "feat/test-source-override"},
    )

    resp = await client.delete(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
    )

    assert resp.status_code == 200
    fake = client.fake_kubernetes
    assert len(fake.applied) == 3
    set_manifest, set_manager, _ = fake.applied[0]
    restore_manifest, restore_manager, _ = fake.applied[1]
    release_manifest, release_manager, _ = fake.applied[2]
    assert set_manager == "argocd-source-override"
    assert restore_manager == "argocd-source-override-restore"
    assert release_manager == "argocd-source-override"
    assert set_manifest["metadata"]["annotations"]["argocd-source-override/original-sources"]
    assert restore_manifest["spec"]["sources"][0]["targetRevision"] == "main"
    assert release_manifest == {
        "apiVersion": "argoproj.io/v1alpha1",
        "kind": "Application",
        "metadata": {"namespace": "demo", "name": "demo-app"},
    }
    assert fake.app["spec"]["sources"][0]["targetRevision"] == "main"
    assert "argocd-source-override/revision" not in fake.app["metadata"]["annotations"]


async def test_clear_override_salvages_when_live_source_shape_changed(client, proxy_headers):
    fake = client.fake_kubernetes
    fake.app["spec"]["sources"] = [
        {"repoURL": "https://example.com/app.git", "targetRevision": "main", "path": "old"},
    ]
    first = await client.post(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
        json={"revision": "feat/source-override"},
    )
    assert first.status_code == 200
    fake.app["spec"]["sources"] = [
        {
            "repoURL": "https://example.com/app.git",
            "targetRevision": "main",
            "path": "new",
        },
    ]
    fake.applied.clear()

    resp = await client.delete(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
    )

    assert resp.status_code == 200
    salvage_manifest, salvage_manager, _ = fake.applied[0]
    assert salvage_manager == "argocd-source-override-restore"
    assert salvage_manifest["spec"]["sources"][0]["path"] == "new"
    assert salvage_manifest["spec"]["sources"][0]["targetRevision"] == "main"
    assert fake.applied[1][1] == "argocd-source-override"


async def test_clear_override_restores_single_source_applications(client, proxy_headers):
    fake = client.fake_kubernetes
    fake.app["spec"].pop("sources")
    fake.app["spec"]["source"] = {
        "repoURL": "https://github.com/example-org/demo-app.git",
        "targetRevision": "main",
        "path": "apps/demo-app/env",
    }
    await client.post(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
        json={"revision": "feat/single-source"},
    )

    resp = await client.delete(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
    )

    assert resp.status_code == 200
    restore_manifest = fake.applied[1][0]
    assert restore_manifest["spec"]["source"]["targetRevision"] == "main"
    assert "argocd-source-override/source-index" not in fake.app["metadata"]["annotations"]


async def test_clear_override_detects_concurrent_replacement_before_annotation_removal(
    client, proxy_headers
):
    await client.post(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
        json={"revision": "feat/old"},
    )
    fake = client.fake_kubernetes
    original_apply = fake.apply_application

    async def apply_and_replace_after_restore(manifest, *, field_manager, force=True):
        result = await original_apply(manifest, field_manager=field_manager, force=force)
        if field_manager == "argocd-source-override-restore":
            fake.app["metadata"]["annotations"]["argocd-source-override/revision"] = "feat/new"
            fake.app["metadata"]["annotations"]["argocd-source-override/expires-at"] = (
                utc_now() + timedelta(hours=1)
            ).isoformat()
        return result

    fake.apply_application = apply_and_replace_after_restore

    resp = await client.delete(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
    )

    assert resp.status_code == 409
    assert "override changed concurrently, retry" in resp.text
    assert fake.app["metadata"]["annotations"]["argocd-source-override/revision"] == "feat/new"


async def test_clear_override_salvages_missing_original_source_metadata(client, proxy_headers):
    fake = client.fake_kubernetes
    fake.app["metadata"]["annotations"] = {
        "argocd-source-override/revision": "feat/test-source-override"
    }
    fake.app["spec"]["sources"][0]["targetRevision"] = "feat/test-source-override"

    resp = await client.delete(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
    )

    assert resp.status_code == 200
    assert resp.json()["active"] is False
    salvage_manifest, salvage_manager, _ = fake.applied[0]
    release_manifest, release_manager, _ = fake.applied[1]
    assert salvage_manager == "argocd-source-override-restore"
    assert salvage_manifest["spec"]["sources"][0]["targetRevision"] == "feat/test-source-override"
    assert release_manager == "argocd-source-override"
    assert release_manifest == {
        "apiVersion": "argoproj.io/v1alpha1",
        "kind": "Application",
        "metadata": {"namespace": "demo", "name": "demo-app"},
    }
    assert "argocd-source-override/revision" not in fake.app["metadata"]["annotations"]


async def test_clear_override_salvages_malformed_original_source_metadata(client, proxy_headers):
    fake = client.fake_kubernetes
    fake.app["metadata"]["annotations"] = {
        "argocd-source-override/revision": "feat/test-source-override",
        "argocd-source-override/original-sources": "not-json",
    }
    fake.app["spec"]["sources"][0]["targetRevision"] = "feat/test-source-override"

    resp = await client.delete(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
    )

    assert resp.status_code == 200
    assert resp.json()["active"] is False
    assert fake.applied[0][1] == "argocd-source-override-restore"
    assert fake.applied[1][1] == "argocd-source-override"
    assert "argocd-source-override/revision" not in fake.app["metadata"]["annotations"]


async def test_clear_override_salvages_wrong_type_original_source_metadata(client, proxy_headers):
    fake = client.fake_kubernetes
    fake.app["metadata"]["annotations"] = {
        "argocd-source-override/revision": "feat/test-source-override",
        "argocd-source-override/original-sources": '{"not":"a list"}',
    }
    fake.app["spec"]["sources"][0]["targetRevision"] = "feat/test-source-override"

    resp = await client.delete(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
    )

    assert resp.status_code == 200
    assert resp.json()["active"] is False
    assert fake.applied[0][1] == "argocd-source-override-restore"
    assert fake.applied[1][1] == "argocd-source-override"


async def test_clear_override_is_idempotent_when_no_override_is_present(client, proxy_headers):
    resp = await client.delete(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
    )

    assert resp.status_code == 200
    assert resp.json()["active"] is False
    release_manifest, release_manager, force = client.fake_kubernetes.applied[0]
    assert release_manager == "argocd-source-override"
    assert force is True
    assert release_manifest == {
        "apiVersion": "argoproj.io/v1alpha1",
        "kind": "Application",
        "metadata": {"namespace": "demo", "name": "demo-app"},
    }


async def test_reaper_clears_expired_overrides(client, proxy_headers):
    await client.post(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
        json={"revision": "feat/test-source-override", "ttlSeconds": 3600},
    )
    client.fake_kubernetes.app["metadata"]["annotations"][
        "argocd-source-override/expires-at"
    ] = (utc_now() - timedelta(minutes=1)).isoformat()

    cleared = await SourceOverrideService(client.settings, client.fake_kubernetes).clear_expired_overrides()

    assert cleared == 1
    assert client.fake_kubernetes.app["spec"]["sources"][0]["targetRevision"] == "main"
    assert "argocd-source-override/revision" not in client.fake_kubernetes.app["metadata"]["annotations"]


async def test_reaper_leaves_unexpired_overrides(client, proxy_headers):
    await client.post(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
        json={"revision": "feat/test-source-override", "ttlSeconds": 3600},
    )
    client.fake_kubernetes.applied.clear()

    cleared = await SourceOverrideService(client.settings, client.fake_kubernetes).clear_expired_overrides()

    assert cleared == 0
    assert client.fake_kubernetes.applied == []
    assert client.fake_kubernetes.app["spec"]["sources"][0]["targetRevision"] == "feat/test-source-override"


async def test_reaper_skips_replaced_override(client, proxy_headers):
    expired_expires_at = (utc_now() - timedelta(minutes=1)).isoformat()
    app_from_list = make_application(
        annotations={
            "argocd-source-override/revision": "old-branch",
            "argocd-source-override/expires-at": expired_expires_at,
            "argocd-source-override/original-sources": '[{"path":"apps/demo-app/env","repoURL":"https://github.com/example-org/demo-app.git","targetRevision":"main"}]',
        }
    )
    current_app = make_application(
        annotations={
            "argocd-source-override/revision": "new-branch",
            "argocd-source-override/expires-at": (utc_now() + timedelta(hours=1)).isoformat(),
            "argocd-source-override/original-sources": '[{"path":"apps/demo-app/env","repoURL":"https://github.com/example-org/demo-app.git","targetRevision":"main"}]',
        }
    )
    client.fake_kubernetes.apps = [app_from_list]

    async def get_current(namespace, name):
        return current_app

    client.fake_kubernetes.get_application = get_current

    cleared = await SourceOverrideService(client.settings, client.fake_kubernetes).clear_expired_overrides()

    assert cleared == 0
    assert client.fake_kubernetes.applied == []


async def test_reaper_continues_after_candidate_error(client, proxy_headers):
    expired_expires_at = (utc_now() - timedelta(minutes=1)).isoformat()
    failing_app = make_application(
        name="deleted-app",
        annotations={
            "argocd-source-override/revision": "old-branch",
            "argocd-source-override/expires-at": expired_expires_at,
            "argocd-source-override/source-index": "0",
            "argocd-source-override/original-sources": '[{"path":"apps/demo-app/env","repoURL":"https://github.com/example-org/demo-app.git","targetRevision":"main"}]',
        },
    )
    expired_app = make_application(
        name="expired-app",
        annotations={
            "argocd-source-override/revision": "old-branch",
            "argocd-source-override/expires-at": expired_expires_at,
            "argocd-source-override/source-index": "0",
            "argocd-source-override/original-sources": '[{"path":"apps/demo-app/env","repoURL":"https://github.com/example-org/demo-app.git","targetRevision":"main"}]',
        },
    )
    expired_app["spec"]["sources"][0]["targetRevision"] = "old-branch"
    client.fake_kubernetes.apps = [failing_app, expired_app]

    async def get_with_deleted(namespace, name):
        if name == "deleted-app":
            raise RuntimeError("not found")
        client.fake_kubernetes.app = expired_app
        return expired_app

    client.fake_kubernetes.get_application = get_with_deleted

    cleared = await SourceOverrideService(client.settings, client.fake_kubernetes).clear_expired_overrides()

    assert cleared == 1
    assert expired_app["spec"]["sources"][0]["targetRevision"] == "main"


async def test_reaper_salvages_expired_override_without_restore_metadata(client, proxy_headers):
    expired_expires_at = (utc_now() - timedelta(minutes=1)).isoformat()
    expired_app = make_application(
        annotations={
            "argocd-source-override/revision": "old-branch",
            "argocd-source-override/expires-at": expired_expires_at,
        },
    )
    expired_app["spec"]["sources"][0]["targetRevision"] = "old-branch"
    client.fake_kubernetes.app = expired_app
    client.fake_kubernetes.apps = [expired_app]

    cleared = await SourceOverrideService(client.settings, client.fake_kubernetes).clear_expired_overrides()

    assert cleared == 1
    assert client.fake_kubernetes.applied[0][1] == "argocd-source-override-restore"
    assert client.fake_kubernetes.applied[1][1] == "argocd-source-override"
    assert "argocd-source-override/revision" not in expired_app["metadata"]["annotations"]


async def test_naive_expires_at_does_not_break_status(client, proxy_headers):
    fake = client.fake_kubernetes
    fake.app["metadata"]["annotations"] = {
        "argocd-source-override/revision": "feat/test-source-override",
        "argocd-source-override/expires-at": "2000-01-01T00:00:00",
    }
    fake.app["spec"]["sources"][0]["targetRevision"] = "feat/test-source-override"

    resp = await client.get(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
    )

    assert resp.status_code == 200
    assert resp.json()["warning"] == "override has expired and is waiting to be cleared"


async def test_malformed_timestamp_annotation_does_not_break_status(client, proxy_headers):
    fake = client.fake_kubernetes
    fake.app["metadata"]["annotations"] = {
        "argocd-source-override/revision": "feat/test-source-override",
        "argocd-source-override/requested-at": "banana",
        "argocd-source-override/expires-at": "banana",
    }
    fake.app["spec"]["sources"][0]["targetRevision"] = "feat/test-source-override"

    resp = await client.get(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["requested_at"] == "banana"
    assert body["expires_at"] == "banana"


async def test_kubernetes_status_errors_are_returned_to_client(client, proxy_headers):
    async def get_forbidden(namespace, name):
        request = httpx.Request("GET", f"https://kubernetes.example/apis/{namespace}/{name}")
        response = httpx.Response(
            403,
            json={"kind": "Status", "message": "applications.argoproj.io is forbidden"},
            request=request,
        )
        raise httpx.HTTPStatusError("forbidden", request=request, response=response)

    client.fake_kubernetes.get_application = get_forbidden

    resp = await client.get(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
    )

    assert resp.status_code == 403
    assert resp.json() == {"detail": "applications.argoproj.io is forbidden"}


async def test_rejects_spoofed_application_context(client, proxy_headers):
    headers = dict(proxy_headers)
    headers["Argocd-Application-Name"] = "demo:other"

    resp = await client.post(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=headers,
        json={"revision": "feat/test-source-override"},
    )

    assert resp.status_code == 403


async def test_rejects_application_context_without_namespace(client, proxy_headers):
    headers = dict(proxy_headers)
    headers["Argocd-Application-Name"] = "demo-app"

    resp = await client.post(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=headers,
        json={"revision": "feat/test-source-override"},
    )

    assert resp.status_code == 403


async def test_rejects_non_resource_application_names(client, proxy_headers):
    headers = dict(proxy_headers)
    headers["Argocd-Application-Name"] = "demo:bad/name"

    resp = await client.get(
        "/api/v1/overrides",
        params={"appNamespace": "demo", "app": "bad/name"},
        headers=headers,
    )

    assert resp.status_code == 400


async def test_rejects_spoofed_project_context(client, proxy_headers):
    headers = dict(proxy_headers)
    headers["Argocd-Project-Name"] = "other-project"

    resp = await client.post(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=headers,
        json={"revision": "feat/test-source-override"},
    )

    assert resp.status_code == 403


async def test_rejects_revision_with_control_characters(client, proxy_headers):
    resp = await client.post(
        "/api/v1/overrides/demo-app",
        params={"appNamespace": "demo"},
        headers=proxy_headers,
        json={"revision": "feat/test\nsource-override"},
    )

    assert resp.status_code == 422
