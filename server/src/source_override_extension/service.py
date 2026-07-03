from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from fastapi import HTTPException, status

from .auth import ProxyContext
from .kubernetes import KubernetesClient
from .models import OverrideRequest, OverrideStatus, utc_now
from .settings import Settings


REVISION_ANNOTATION = "revision"
REQUESTED_BY_ANNOTATION = "requested-by"
REQUESTED_AT_ANNOTATION = "requested-at"
EXPIRES_AT_ANNOTATION = "expires-at"
REASON_ANNOTATION = "reason"
SOURCE_INDEX_ANNOTATION = "source-index"
ORIGINAL_SOURCE_ANNOTATION = "original-source"
ORIGINAL_SOURCES_ANNOTATION = "original-sources"
ANNOTATION_PREFIX = "argocd-source-override"
# Persisted identity, not tuning: the field manager must match the Argo CD
# ignoreDifferences rule, and the annotation prefix is how status/reaper/UI find
# override state. Changing either is a migration because old overrides become
# invisible or stop being ignored.
FIELD_MANAGER = "argocd-source-override"
RESTORE_FIELD_MANAGER = "argocd-source-override-restore"

log = logging.getLogger(__name__)


class SourceOverrideService:
    def __init__(self, settings: Settings, kubernetes: KubernetesClient):
        self.settings = settings
        self.kubernetes = kubernetes

    def _annotation(self, name: str) -> str:
        return f"{ANNOTATION_PREFIX}/{name}"

    def _override_annotations(self, app: dict[str, Any]) -> dict[str, str]:
        annotations = app.get("metadata", {}).get("annotations") or {}
        prefix = f"{ANNOTATION_PREFIX}/"
        return {key.removeprefix(prefix): value for key, value in annotations.items() if key.startswith(prefix)}

    async def status(self, namespace: str, name: str, ctx: ProxyContext) -> OverrideStatus:
        app = await self.kubernetes.get_application(namespace, name)
        self._validate_proxy_context(app, ctx)
        return self._status_from_app(app)

    async def set_override(
        self,
        namespace: str,
        name: str,
        request: OverrideRequest,
        ctx: ProxyContext,
    ) -> OverrideStatus:
        app = await self.kubernetes.get_application(namespace, name)
        self._validate_proxy_context(app, ctx)
        ttl = min(
            request.ttl_seconds or self.settings.default_ttl_seconds,
            self.settings.max_ttl_seconds,
        )
        now = utc_now()
        expires_at = now + timedelta(seconds=ttl)
        manifest = self._build_apply_manifest(
            app,
            revision=request.revision,
            source_index=request.source_index,
            source_repo_url=request.source_repo_url,
            annotations={
                self._annotation(REVISION_ANNOTATION): request.revision,
                self._annotation(REQUESTED_BY_ANNOTATION): ctx.username or "unknown",
                self._annotation(REQUESTED_AT_ANNOTATION): now.isoformat(),
                self._annotation(EXPIRES_AT_ANNOTATION): expires_at.isoformat(),
                self._annotation(REASON_ANNOTATION): request.reason,
                **self._original_source_annotations(app),
            },
        )
        updated = await self.kubernetes.apply_application(
            manifest,
            field_manager=FIELD_MANAGER,
            force=True,
        )
        log.info(
            "set source override for %s/%s revision=%s ttl=%s requested_by=%s",
            namespace,
            name,
            request.revision,
            ttl,
            ctx.username or "unknown",
        )
        return self._status_from_app(updated)

    async def clear_override(self, namespace: str, name: str, ctx: ProxyContext) -> OverrideStatus:
        app = await self.kubernetes.get_application(namespace, name)
        self._validate_proxy_context(app, ctx)
        result = await self._clear_app(app)
        log.info(
            "cleared source override for %s/%s requested_by=%s",
            namespace,
            name,
            ctx.username or "unknown",
        )
        return result

    async def _clear_app(self, app: dict[str, Any]) -> OverrideStatus:
        metadata = app.get("metadata") or {}
        namespace = metadata["namespace"]
        name = metadata["name"]
        annotations = self._override_annotations(app)
        if (
            ORIGINAL_SOURCES_ANNOTATION not in annotations
            and ORIGINAL_SOURCE_ANNOTATION not in annotations
            and REVISION_ANNOTATION not in annotations
        ):
            updated = await self._release_override_manager(namespace, name)
            return self._status_from_app(updated)

        # Clear has to release FIELD_MANAGER's managedFields ownership, not just
        # restore the old targetRevision value. First give spec.source(s) to the
        # restore manager, then remove metadata, then apply an empty object as
        # FIELD_MANAGER so it owns nothing. Releasing before the restore handoff
        # can make SSA delete spec.source(s), because FIELD_MANAGER may be the
        # only manager still applying that field.
        try:
            restore_manifest = self._build_restore_manifest(app)
        except HTTPException as exc:
            if exc.status_code != status.HTTP_409_CONFLICT:
                raise
            return await self._salvage_unclearable_override(app)
        if not self._restore_snapshot_matches_live_source_shape(app, restore_manifest["spec"]):
            return await self._salvage_unclearable_override(app)
        await self.kubernetes.apply_application(
            restore_manifest,
            field_manager=RESTORE_FIELD_MANAGER,
            force=True,
        )
        await self._remove_override_annotations(namespace, name, annotations)
        updated = await self._release_override_manager(namespace, name)
        return self._status_from_app(updated)

    async def clear_expired_overrides(self) -> int:
        """Clear every override whose expires-at annotation is in the past.

        The list result is only a candidate set. Each app is re-read before clear,
        and revision/expires-at must still match, so replacing an override while a
        reaper pass is running does not clear the new override by accident.
        """

        cleared = 0
        now = utc_now()
        for candidate in await self.kubernetes.list_applications():
            metadata = candidate.get("metadata") or {}
            namespace = metadata.get("namespace")
            name = metadata.get("name")
            if not namespace or not name:
                continue
            try:
                annotations = self._override_annotations(candidate)
                expires_at = annotations.get(EXPIRES_AT_ANNOTATION)
                revision = annotations.get(REVISION_ANNOTATION)
                if not expires_at or not self._is_expired(expires_at, now):
                    continue

                app = await self.kubernetes.get_application(namespace, name)
                current = self._override_annotations(app)
                if (
                    current.get(EXPIRES_AT_ANNOTATION) != expires_at
                    or current.get(REVISION_ANNOTATION) != revision
                ):
                    continue

                await self._clear_app(app)
                cleared += 1
                log.info("cleared expired source override for %s/%s", namespace, name)
            except Exception as exc:
                log.warning(
                    "failed to clear expired source override for %s/%s: %s",
                    namespace,
                    name,
                    exc,
                )
        return cleared

    async def _release_override_manager(self, namespace: str, name: str) -> dict[str, Any]:
        return await self.kubernetes.apply_application(
            {
                "apiVersion": "argoproj.io/v1alpha1",
                "kind": "Application",
                "metadata": {"namespace": namespace, "name": name},
            },
            field_manager=FIELD_MANAGER,
            force=True,
        )

    async def _remove_override_annotations(
        self, namespace: str, name: str, annotations: dict[str, str]
    ) -> None:
        patch: list[dict[str, Any]] = []
        for key in (REVISION_ANNOTATION, EXPIRES_AT_ANNOTATION):
            if key in annotations:
                patch.append(
                    {
                        "op": "test",
                        "path": self._annotation_json_path(key),
                        "value": annotations[key],
                    }
                )
        for key in (
            REVISION_ANNOTATION,
            REQUESTED_BY_ANNOTATION,
            REQUESTED_AT_ANNOTATION,
            EXPIRES_AT_ANNOTATION,
            REASON_ANNOTATION,
            SOURCE_INDEX_ANNOTATION,
            ORIGINAL_SOURCE_ANNOTATION,
            ORIGINAL_SOURCES_ANNOTATION,
        ):
            if key in annotations:
                patch.append({"op": "remove", "path": self._annotation_json_path(key)})
        if not patch:
            return
        try:
            await self.kubernetes.json_patch_application(
                namespace,
                name,
                patch,
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (409, 422):
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    "override changed concurrently, retry",
                ) from exc
            raise

    def _annotation_json_path(self, name: str) -> str:
        return "/metadata/annotations/" + self._json_pointer_escape(self._annotation(name))

    @staticmethod
    def _json_pointer_escape(value: str) -> str:
        return value.replace("~", "~0").replace("/", "~1")

    async def _salvage_unclearable_override(self, app: dict[str, Any]) -> OverrideStatus:
        metadata = app.get("metadata") or {}
        namespace = metadata["namespace"]
        name = metadata["name"]
        spec = self._current_source_spec(app)
        log.warning(
            "clearing source override for %s/%s without restoring original source",
            namespace,
            name,
        )
        if spec:
            await self.kubernetes.apply_application(
                {
                    "apiVersion": "argoproj.io/v1alpha1",
                    "kind": "Application",
                    "metadata": {"namespace": namespace, "name": name},
                    "spec": spec,
                },
                field_manager=RESTORE_FIELD_MANAGER,
                force=True,
            )
        await self._remove_override_annotations(namespace, name, self._override_annotations(app))
        updated = await self._release_override_manager(namespace, name)
        return self._status_from_app(updated)

    def _original_source_annotations(self, app: dict[str, Any]) -> dict[str, str]:
        existing = self._override_annotations(app)
        original_sources = existing.get(ORIGINAL_SOURCES_ANNOTATION)
        if original_sources is not None:
            return {self._annotation(ORIGINAL_SOURCES_ANNOTATION): original_sources}
        original_source = existing.get(ORIGINAL_SOURCE_ANNOTATION)
        if original_source is not None:
            return {self._annotation(ORIGINAL_SOURCE_ANNOTATION): original_source}

        # Kubernetes tracks SSA ownership for Application spec.sources as one
        # atomic list, not individual targetRevision fields. Store the exact
        # pre-override source shape so clear can restore the list before
        # FIELD_MANAGER releases ownership.
        spec = app.get("spec") or {}
        if "sources" in spec:
            return {
                self._annotation(ORIGINAL_SOURCES_ANNOTATION): json.dumps(
                    spec.get("sources") or [], separators=(",", ":"), sort_keys=True
                )
            }
        if "source" in spec:
            return {
                self._annotation(ORIGINAL_SOURCE_ANNOTATION): json.dumps(
                    spec.get("source") or {}, separators=(",", ":"), sort_keys=True
                )
            }
        return {}

    def _build_restore_manifest(self, app: dict[str, Any]) -> dict[str, Any]:
        metadata = app.get("metadata") or {}
        spec = self._original_source_spec(app)
        if spec is None:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "override cannot be cleared because original source metadata is missing",
            )
        return {
            "apiVersion": "argoproj.io/v1alpha1",
            "kind": "Application",
            "metadata": {"namespace": metadata["namespace"], "name": metadata["name"]},
            "spec": spec,
        }

    def _validate_proxy_context(self, app: dict[str, Any], ctx: ProxyContext) -> None:
        metadata = app.get("metadata") or {}
        spec = app.get("spec") or {}
        if metadata.get("namespace") != ctx.app_namespace or metadata.get("name") != ctx.app_name:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "application identity does not match Argo CD proxy context",
            )
        if ctx.project and spec.get("project") and spec.get("project") != ctx.project:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "application project does not match Argo CD proxy context",
            )

    def _build_apply_manifest(
        self,
        app: dict[str, Any],
        *,
        revision: str,
        source_index: int | None,
        source_repo_url: str | None,
        annotations: dict[str, str],
    ) -> dict[str, Any]:
        metadata = app.get("metadata") or {}
        spec = self._base_source_spec_for_apply(app)
        app_name = metadata["name"]
        namespace = metadata["namespace"]
        new_spec: dict[str, Any]

        if "sources" in spec:
            sources = [dict(source) for source in spec.get("sources") or []]
            if not sources:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "application has empty spec.sources")
            target = self._select_source(sources, source_index, source_repo_url)
            # Applying sources gives FIELD_MANAGER ownership of the whole list.
            # The Argo CD ignoreDifferences rule is keyed to that manager; if a
            # wrapper later reapplies the list shape, the override can be reset
            # and status will report that the requested revision is not live.
            sources[target]["targetRevision"] = revision
            annotations[self._annotation(SOURCE_INDEX_ANNOTATION)] = str(target)
            new_spec = {"sources": sources}
        elif "source" in spec:
            if source_index is not None or source_repo_url is not None:
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST,
                    "source selector is only valid for multi-source applications",
                )
            source = dict(spec.get("source") or {})
            source["targetRevision"] = revision
            annotations[self._annotation(SOURCE_INDEX_ANNOTATION)] = "0"
            new_spec = {"source": source}
        else:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "application has no source or sources")

        return {
            "apiVersion": "argoproj.io/v1alpha1",
            "kind": "Application",
            "metadata": {"namespace": namespace, "name": app_name, "annotations": annotations},
            "spec": new_spec,
        }

    def _base_source_spec_for_apply(self, app: dict[str, Any]) -> dict[str, Any]:
        original_spec = self._original_source_spec(app)
        if original_spec is not None:
            annotations = self._override_annotations(app)
            compare_index = self._revision_compare_index(original_spec, annotations)
            current_spec = self._current_source_spec(app)
            if not self._source_shapes_match_for_compare(current_spec, original_spec, compare_index):
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    "override cannot be replaced because live source shape differs from the original snapshot; clear and set again",
                )
            return original_spec
        return app.get("spec") or {}

    def _restore_snapshot_matches_live_source_shape(
        self, app: dict[str, Any], original_spec: dict[str, Any]
    ) -> bool:
        try:
            compare_index = self._revision_compare_index(original_spec, self._override_annotations(app))
        except HTTPException as exc:
            if exc.status_code == status.HTTP_409_CONFLICT:
                return False
            raise
        return self._source_shapes_match_for_compare(
            self._current_source_spec(app), original_spec, compare_index
        )

    def _source_shapes_match_for_compare(
        self, current_spec: dict[str, Any], original_spec: dict[str, Any], compare_index: int
    ) -> bool:
        return self._source_shape_for_replacement_compare(
            current_spec, compare_index
        ) == self._source_shape_for_replacement_compare(original_spec, compare_index)

    def _original_source_spec(self, app: dict[str, Any]) -> dict[str, Any] | None:
        annotations = self._override_annotations(app)
        if ORIGINAL_SOURCES_ANNOTATION in annotations:
            parsed = self._parse_original_source_json(annotations[ORIGINAL_SOURCES_ANNOTATION])
            if not isinstance(parsed, list):
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    "original sources metadata is malformed",
                )
            return {"sources": parsed}
        if ORIGINAL_SOURCE_ANNOTATION in annotations:
            parsed = self._parse_original_source_json(annotations[ORIGINAL_SOURCE_ANNOTATION])
            if not isinstance(parsed, dict):
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    "original source metadata is malformed",
                )
            return {"source": parsed}
        return None

    @staticmethod
    def _parse_original_source_json(raw: str) -> Any:
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "original source metadata is malformed",
            ) from exc

    @staticmethod
    def _current_source_spec(app: dict[str, Any]) -> dict[str, Any]:
        spec = app.get("spec") or {}
        if "sources" in spec:
            return {"sources": spec.get("sources") or []}
        if "source" in spec:
            return {"source": spec.get("source") or {}}
        return {}

    def _revision_compare_index(self, spec: dict[str, Any], annotations: dict[str, str]) -> int:
        if "source" in spec:
            return 0
        if "sources" not in spec:
            raise HTTPException(status.HTTP_409_CONFLICT, "override source metadata is malformed")
        raw_index = annotations.get(SOURCE_INDEX_ANNOTATION)
        if raw_index is None:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "override cannot be replaced because source index metadata is missing; clear and set again",
            )
        try:
            index = int(raw_index)
        except ValueError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, "source index metadata is malformed") from exc
        if index < 0 or index >= len(spec.get("sources") or []):
            raise HTTPException(status.HTTP_409_CONFLICT, "source index metadata is out of range")
        return index

    @staticmethod
    def _source_shape_for_replacement_compare(spec: dict[str, Any], revision_index: int) -> dict[str, Any]:
        def strip_revision(source: Any, should_strip: bool) -> Any:
            if not isinstance(source, dict):
                return source
            if not should_strip:
                return dict(source)
            return {key: value for key, value in source.items() if key != "targetRevision"}

        if "sources" in spec:
            return {
                "sources": [
                    strip_revision(source, index == revision_index)
                    for index, source in enumerate(spec.get("sources") or [])
                ]
            }
        if "source" in spec:
            return {"source": strip_revision(spec.get("source") or {}, revision_index == 0)}
        return {}

    @staticmethod
    def _select_source(
        sources: list[dict[str, Any]], source_index: int | None, source_repo_url: str | None
    ) -> int:
        if source_index is not None:
            if source_index >= len(sources):
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "source_index is out of range")
            return source_index
        if source_repo_url is not None:
            matches = [
                index
                for index, source in enumerate(sources)
                if source.get("repoURL") == source_repo_url
            ]
            if len(matches) == 1:
                return matches[0]
            if not matches:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "source_repo_url not found")
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "source_repo_url is ambiguous")
        if len(sources) == 1:
            return 0
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "multi-source applications require source_index or source_repo_url",
        )

    def _status_from_app(self, app: dict[str, Any]) -> OverrideStatus:
        metadata = app.get("metadata") or {}
        annotations = self._override_annotations(app)
        requested_revision = annotations.get(REVISION_ANNOTATION)
        live_revisions = self._live_revisions(app)
        active = requested_revision is not None
        live_revision = self._live_revision_for_override(app, annotations)
        in_effect = bool(active and requested_revision == live_revision)
        warning = None
        expires_at = annotations.get(EXPIRES_AT_ANNOTATION)
        if active and expires_at and self._is_expired(expires_at):
            in_effect = False
            warning = "override has expired and is waiting to be cleared"
        elif active and not in_effect:
            warning = "override metadata is present but live targetRevision does not match"
        return OverrideStatus(
            app_namespace=metadata.get("namespace", ""),
            app_name=metadata.get("name", ""),
            active=active,
            requested_revision=requested_revision,
            live_revisions=live_revisions,
            requested_by=annotations.get(REQUESTED_BY_ANNOTATION),
            requested_at=annotations.get(REQUESTED_AT_ANNOTATION),
            expires_at=annotations.get(EXPIRES_AT_ANNOTATION),
            reason=annotations.get(REASON_ANNOTATION),
            in_effect=in_effect,
            warning=warning,
        )

    @staticmethod
    def _parse_datetime(value: str) -> datetime | None:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None

    @classmethod
    def _is_expired(cls, value: str, now: datetime | None = None) -> bool:
        parsed = cls._parse_datetime(value)
        if parsed is None:
            return False
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed <= (now or utc_now())

    @staticmethod
    def _live_revisions(app: dict[str, Any]) -> list[str]:
        spec = app.get("spec") or {}
        if "sources" in spec:
            return [source.get("targetRevision", "HEAD") for source in spec.get("sources") or []]
        if "source" in spec:
            return [(spec.get("source") or {}).get("targetRevision", "HEAD")]
        return []

    def _live_revision_for_override(self, app: dict[str, Any], annotations: dict[str, str]) -> str | None:
        source_index = annotations.get(SOURCE_INDEX_ANNOTATION)
        if source_index is None:
            requested_revision = annotations.get(REVISION_ANNOTATION)
            live_revisions = self._live_revisions(app)
            if len(live_revisions) == 1 and requested_revision == live_revisions[0]:
                return requested_revision
            return None
        try:
            index = int(source_index)
        except ValueError:
            return None
        live_revisions = self._live_revisions(app)
        if 0 <= index < len(live_revisions):
            return live_revisions[index]
        return None
