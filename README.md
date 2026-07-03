# Argo CD Source Override Extension

Proof-of-concept Argo CD UI/proxy extension for temporary source revision
overrides.

The extension patches a live Argo CD `Application` with server-side apply using
the field manager `argocd-source-override`. Argo CD can then ignore only fields owned by
that manager, so a wrapper app can preserve a temporary source override while
still correcting unrelated drift.

This is separate from branch-alias/CMP workflows: no CMP is required for this
extension path. Git sources can be overridden to a branch, tag, or SHA; Helm
chart sources use a chart version.

## How it works (end to end)

1. A user opens an Application in the Argo CD UI. The **Source Override**
   Application resource tab is the primary entry point. A conditional status-panel
   item appears only when an override is active or not in effect.
2. The tab lets the user pick a source, set a target revision with a reason and a
   TTL, and clear an active override. Requests go through the Argo proxy at
   `/extensions/source-override`, so **argocd-server enforces `applications, get`
   on the target app and injects trusted identity headers** before forwarding to
   the backend sidecar.
3. The backend validates the proxy headers against the live Application, then
   **server-side-applies `spec.sources[].targetRevision`** (plus
    `argocd-source-override/*` annotations: `revision`, `source-index`,
    `requested-by`, `requested-at`, `expires-at`, `reason`, and original source snapshot) using the SSA field manager
    **`argocd-source-override`**.
4. A cluster-wide `ignoreDifferences` rule keyed on
   `managedFieldsManagers: [argocd-source-override]` makes Argo ignore exactly the field
   this extension owns, on exactly the apps it patched. The wrapper app-of-apps
   (with `RespectIgnoreDifferences=true` + `ServerSideApply=true`) therefore
   stops reverting the override while still correcting all other drift.
5. Because the live child Application now tracks the chosen revision, **Argo
   follows new commits on that branch natively** — no extra trigger.

The annotation key prefix is intentionally fixed to `argocd-source-override/*`.
The SSA field manager names are intentionally fixed to `argocd-source-override` and
`argocd-source-override-restore`. These names are part of the extension's persisted data
model; changing them after deployment can make active overrides invisible or
leave ownership behind.

Upgrade note: multi-source overrides created before the `source-index` annotation
existed are treated as not in effect until they are cleared and set again. This
avoids falsely reporting an override as active because the requested revision
happens to appear on a different source.

The backend returns an `OverrideStatus` (`active`, `in_effect`,
`requested_revision`, `live_revisions`, `warning`, plus metadata). The UI renders
`warning` verbatim and colours state off `active`/`in_effect`; it never recomputes
reset detection from raw app spec. The known reset case (a base source change
re-applying the whole atomic `spec.sources` list) surfaces as a `warning` with the
override marked **not in effect**.

The TTL is enforced by a small expiry reaper in the backend sidecar. The reaper
periodically lists Applications, re-reads each expired candidate, verifies the
same revision and expiry are still present, then runs the same safe clear path as
the UI. This prevents an old reaper pass from clearing a replacement override.
Application listing follows Kubernetes pagination and uses separate
`KUBERNETES_LIST_TIMEOUT_SECONDS` / `KUBERNETES_LIST_LIMIT` settings so large
clusters do not have to share the shorter interactive request timeout.

Clearing an override is more than restoring the original `targetRevision`: the
`argocd-source-override` field manager must also release ownership of `spec.sources`, or
Argo would keep ignoring that field on the app. The backend restores the saved
original source with a temporary `argocd-source-override-restore` field manager, removes
override annotations, and then applies an empty object as `argocd-source-override` so
that manager owns no fields.

Clear uses JSON Patch tests on the observed `revision` and `expires-at` values
before deleting annotations, so a concurrent replacement is not silently removed
between restore and annotation cleanup. A narrower race remains if a replacement
lands after annotation cleanup but before the final ownership-release apply; that
would require a larger operation-record design to close completely.
If a reaper restore races with a replacement before annotation cleanup, the new
override metadata survives and status reports not-in-effect until the override is
re-applied.

## UI extension

Plain JS (no JSX/transpile) using `React.createElement`. The `ui-extension/src/*.js`
files are concatenated **in filename order** into one bundle that shares a single
IIFE scope: `00-bootstrap.js` opens it, `90-register.js` closes it.

| File | Role |
| :--- | :--- |
| `00-bootstrap.js` | Constants, proxy API client (`fetchOverride`/`setOverride`/`clearOverride`), helpers, shared styles. Opens the IIFE. |
| `10-flyout.js` | `OverrideFlyout` — current state, source picker, set/clear form, warning banner. |
| `20-status-panel.js` | `StatusPanel` — active/degraded-only status indicator. |
| `25-resource-tab.js` | `SourceOverrideResourceTab` — Application resource tab that hosts the primary UI. |
| `90-register.js` | Registers the status-panel and Application resource-tab extensions. Closes the IIFE. |

Names (proxy path, event names, window base-path override, bundle filename, and
the registered id `source-override`) are all unique so the extension coexists with
drift-detector in the same Argo CD install.

### Building the UI bundle

```sh
sh scripts/build-ui-extension.sh            # -> ui-extension/dist/extension-source-override.js
sh scripts/build-ui-extension.sh /out.js    # or an explicit output path
```

The Dockerfile runs this and copies the bundle to
`/tmp/extensions/source-override/` for argocd-server to serve.

The image runs as the same non-root numeric identity used by the upstream Argo
CD image (`999:999`). Use the same UID/GID in the sidecar security context so
multiple Argo UI extensions can share `/tmp/extensions` predictably.

## Deploying

Examples live in [`deploy/`](deploy). They are generic examples based on the
validated deployment shape; replace image, namespace, role, and group names for
your cluster:

- [`deploy/argocd-values.example.yaml`](deploy/argocd-values.example.yaml) — enable
  proxy extensions, register the sidecar (port **8089**), and the **core global
  `managedFieldsManagers` ignore rule**.
- [`deploy/argocd-rbac.example.yaml`](deploy/argocd-rbac.example.yaml) — example
  global Argo CD RBAC policy for invoking the proxy extension.
- [`deploy/appproject-role.example.yaml`](deploy/appproject-role.example.yaml) —
  example AppProject role for the same group that is allowed to invoke Source
  Override.
- [`deploy/wrapper-syncpolicy.example.yaml`](deploy/wrapper-syncpolicy.example.yaml)
  — the one-time per-wrapper `RespectIgnoreDifferences` + `ServerSideApply`
  syncOptions (no child-app changes needed).
- [`deploy/rbac.example.yaml`](deploy/rbac.example.yaml) — backend Kubernetes RBAC
  (get/list/patch on applications) granted additively to the `argocd-server` pod
  ServiceAccount, which the sidecar uses. The example is cluster-scoped because
  Application resources may live outside the `argocd` namespace and the expiry
  reaper lists Applications cluster-wide.

### Authorization model

Source Override relies on Argo CD's proxy-extension authorization instead of
implementing a second RBAC engine in the backend:

1. `argocd-server` authenticates the user and checks `extensions, invoke` for the
   `source-override` extension plus read access to the Application context before
   proxying the request.
2. The backend validates that `Argocd-Application-Name` and `Argocd-Project-Name`
   match the Application named in the request.
3. The backend uses Kubernetes RBAC only as its execution permission to patch the
   `Application` object.

Because Argo CD does not delegate the user's token to proxy-extension backends,
the backend does not try to re-evaluate Argo CD RBAC. The `extensions, invoke`
permission is global to the extension name; it is not scoped to a project/app.
Deployments should grant it only to groups that already have update/manage
permissions for the Applications where Source Override should be usable.

Residual risk: Argo's proxy-extension gate checks invoke + Application read, not
Application update. If a user can invoke `source-override` and can read an
Application, the backend can patch that Application. Keep invoke grants aligned
with existing app-admin groups, or use a different Argo-native mechanism if exact
per-app update-RBAC enforcement is required.

The backend has no standalone authentication layer. It trusts that requests arrive
through `argocd-server`, which strips client credentials, checks RBAC, and injects
the `Argocd-*` context headers. Keep the backend bound to `127.0.0.1`, do not
expose its port directly, and consider NetworkPolicy as defense in depth. Anyone
who can reach the backend directly can forge the proxy headers and act with the
backend pod's Kubernetes RBAC.

The expiry reaper runs in the same backend process. It uses the backend pod's
Kubernetes RBAC and does not need user proxy headers because it only clears
overrides that already expired.

Restart `argocd-server` after enabling proxy extensions or shipping a new bundled
UI image:

```sh
kubectl -n argocd rollout restart deployment/argocd-server
```
