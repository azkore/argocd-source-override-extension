((window) => {
  'use strict';

  // ────────────────────────────────────────────────────────────────────────────
  // Source Override UI extension — bootstrap.
  // Patches an Application's source revision (branch, tag, or SHA) via the
  // server-side `argocd-source-override` field manager; coexists with drift-detector.
  //
  // All ui-extension/src/*.js files are concatenated (in filename order) into a
  // single bundle and share this one IIFE scope: 00-bootstrap.js opens it,
  // 90-register.js closes it. Anything declared here is visible to the later
  // files. No JSX / no transpile step — use React.createElement.
  //
  // Assumed backend API contract (proxy-mounted at PROXY_BASE). Confirm with the
  // backend owner before freezing; the UI is defensive about missing fields.
  //
  //   GET    {PROXY_BASE}/api/v1/overrides?appNamespace=<ns>&app=<name>
  //          -> OverrideState (single app). 200 with {active:false} when none.
//   POST   {PROXY_BASE}/api/v1/overrides/<name>?appNamespace=<ns>
//          body {revision, reason, ttlSeconds} -> OverrideState
//   DELETE {PROXY_BASE}/api/v1/overrides/<name>?appNamespace=<ns>
//          -> OverrideState after restoring the original source and releasing
//             argocd-source-override managedFields ownership.
  //
  // OverrideStatus (backend-owned shape; all fields optional unless noted):
  //   { active: bool,             // an override is currently requested (annotation present)
  //     in_effect: bool,          // override is actually live (live revisions match request)
  //     requested_revision: str,  // requested override revision
  //     live_revisions: [str],    // current spec.sources[].targetRevision on the live app
  //     warning: str,             // backend-detected issue (e.g. reset / expired); shown verbatim
  //     requested_by, requested_at, expires_at, reason: str }
  //
  // The backend owns reset/degrade detection — the UI renders `warning` and keys
  // colour off `active`/`in_effect`; it does NOT recompute from raw app spec.
  //
  // Every request rides the Argo proxy headers so argocd-server enforces
  // `applications, get` and injects trusted identity before forwarding.
  // ────────────────────────────────────────────────────────────────────────────

  const { useState, useEffect, useCallback } = React;

  // ── Constants ───────────────────────────────────────────────────────────────
  const OVERRIDE_CACHE_TTL_MS = 30000;
  const FALLBACK_DEFAULT_TTL_SECONDS = 3600;

// FALLBACK TTL presets — used ONLY when GET /api/v1/config can't be reached
// (e.g. an older backend without the route). The backend's /api/v1/config is the
// single source of truth for TTL options + default; see fetchConfig/normalizeConfig
// below. Mirrors the backend defaults so even the degraded path stays within its
// accepted range.
  const FALLBACK_TTL_OPTIONS = [
    { label: '5 minutes', seconds: 300 },
    { label: '15 minutes', seconds: 900 },
    { label: '30 minutes', seconds: 1800 },
    { label: '1 hour', seconds: 3600 },
    { label: '4 hours', seconds: 14400 },
    { label: '6 hours', seconds: 21600 },
    { label: '8 hours', seconds: 28800 },
    { label: '1 day', seconds: 86400 },
  ];

  // ── Module-level cache: "ns/name" -> { data, timestamp } ─────────────────────
  const _overrideCache = {};

  function cacheKey(name, ns) {
    return ns + '/' + name;
  }

  function publishCacheUpdate(key) {
    window.dispatchEvent(new CustomEvent('source-override:cache-updated', { detail: { key: key } }));
  }

  // ── Utilities ────────────────────────────────────────────────────────────────
  function normalizeBasePath(path) {
    if (!path || path === '/') return '';
    return path.replace(/\/+$/, '');
  }

  function uiBasePath() {
    const path = window.location.pathname || '';
    const appIdx = path.indexOf('/applications');
    if (appIdx >= 0 && (path.length === appIdx + '/applications'.length || path[appIdx + '/applications'.length] === '/')) {
      return path.slice(0, appIdx) || '';
    }
    const extensionIdx = path.indexOf('/extensions/');
    if (extensionIdx >= 0) return path.slice(0, extensionIdx) || '';
    return path.replace(/\/$/, '');
  }

  function argoCdBasePath() {
    if (window.SOURCE_OVERRIDE_ARGOCD_BASE_PATH) {
      return normalizeBasePath(window.SOURCE_OVERRIDE_ARGOCD_BASE_PATH);
    }
    const base = document.querySelector('base[href]');
    if (base) {
      try {
        return normalizeBasePath(new URL(base.getAttribute('href'), window.location.origin).pathname);
      } catch (err) {
        // Fall through to route-derived best effort for unusual embedded pages.
      }
    }
    return normalizeBasePath(uiBasePath());
  }

  function proxyBase() {
    return argoCdBasePath() + '/extensions/source-override';
  }

  function errorDetail(resp, body) {
    const descriptions = { 401: 'not authenticated', 403: 'forbidden', 404: 'not found', 409: 'conflict', 502: 'backend unreachable', 503: 'service unavailable' };
    if (descriptions[resp.status]) return descriptions[resp.status];
    const text = typeof body === 'string' ? body.trim() : '';
    return text.length > 240 ? text.slice(0, 237) + '...' : text;
  }

  function isCacheFresh(cached) {
    return cached && cached.timestamp && (Date.now() - Date.parse(cached.timestamp) < OVERRIDE_CACHE_TTL_MS);
  }

  function overrideRelevantSignature(application) {
    // Argo re-renders extension props when an Application changes. Use only
    // override-relevant fields as the cache invalidation signal, instead of
    // polling or keying on resourceVersion, which also changes for status churn.
    if (!application) return '';
    const annotations = (application.metadata && application.metadata.annotations) || {};
    const overrideAnnotations = Object.keys(annotations)
      .filter(function(key) { return key.indexOf('argocd-source-override/') === 0; })
      .sort()
      .map(function(key) { return [key, annotations[key]]; });
    const spec = application.spec || {};
    const sources = spec.sources || (spec.source ? [spec.source] : []);
    const sourceRevisions = sources.map(function(source) {
      return {
        repoURL: source.repoURL || '',
        chart: source.chart || '',
        path: source.path || '',
        ref: source.ref || '',
        targetRevision: source.targetRevision || '',
      };
    });
    return JSON.stringify({ annotations: overrideAnnotations, sources: sourceRevisions });
  }

  function formatTime(iso) {
    if (!iso) return 'unknown';
    return new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  }

  function formatDateTime(iso) {
    if (!iso) return 'unknown';
    return new Date(iso).toLocaleString();
  }

  // Returns a human "in 3h 12m" / "expired" string for an ISO expiry, or '' if none.
  function formatExpiry(iso) {
    if (!iso) return '';
    const ms = Date.parse(iso) - Date.now();
    if (isNaN(ms)) return '';
    if (ms <= 0) return 'expired';
    const mins = Math.floor(ms / 60000);
    const h = Math.floor(mins / 60);
    const m = mins % 60;
    return 'in ' + (h > 0 ? h + 'h ' : '') + m + 'm';
  }

  function useExpiryRerender(state) {
    const [, setTick] = useState(0);
    const active = !!(state && state.active);
    const expiresAt = state && state.expires_at;

    useEffect(function() {
      if (!active || !expiresAt) return undefined;
      const ms = Date.parse(expiresAt) - Date.now();
      if (isNaN(ms) || ms <= 0) return undefined;
      // No polling for countdown text: wake once when the display should flip
      // from "expires ..." to "expired". The reaper then clears the override and
      // bumps the Application, which triggers the normal app-change refresh.
      const timer = window.setTimeout(function() {
        setTick(function(value) { return value + 1; });
      }, Math.min(ms + 250, 2147483647));
      return function() { window.clearTimeout(timer); };
    }, [active, expiresAt]);
  }

  // Override is requested and currently live.
  function overrideInEffect(state) {
    if (!state || !state.active) return false;
    if (typeof state.in_effect === 'boolean') return state.in_effect;
    return true; // backend didn't say; assume effective rather than alarm
  }

  // Override requested but not currently live — the spec.sources whole-list reset
  // we expect when the base source shape churns (backend confirms via `warning`).
  function overrideDegraded(state) {
    return !!(state && state.active && !overrideInEffect(state));
  }

  // Renders live_revisions (array) or a single string into a readable label.
  function liveRevisionLabel(state) {
    const live = state && state.live_revisions;
    if (Array.isArray(live)) return live.join(', ');
    return live || '';
  }

  // ── API client ───────────────────────────────────────────────────────────────
  function proxyHeaders(appNamespace, appName, project) {
    return {
      'Argocd-Application-Name': appNamespace + ':' + appName,
      'Argocd-Project-Name': project,
    };
  }

  async function handleJson(resp) {
    if (!resp.ok) {
      const body = await resp.text().catch(function() { return ''; });
      const detail = errorDetail(resp, body);
      throw new Error('HTTP ' + resp.status + (detail ? ': ' + detail : ''));
    }
    return resp.json();
  }

  async function fetchOverride(appName, appNamespace, project) {
    const url = proxyBase() + '/api/v1/overrides'
      + '?appNamespace=' + encodeURIComponent(appNamespace)
      + '&app=' + encodeURIComponent(appName);
    const resp = await fetch(url, {
      credentials: 'include',
      headers: proxyHeaders(appNamespace, appName, project),
    });
    return handleJson(resp);
  }

  async function setOverride(appName, appNamespace, project, body) {
    const url = proxyBase() + '/api/v1/overrides/' + encodeURIComponent(appName)
      + '?appNamespace=' + encodeURIComponent(appNamespace);
    const resp = await fetch(url, {
      method: 'POST',
      credentials: 'include',
      headers: Object.assign({ 'Content-Type': 'application/json' }, proxyHeaders(appNamespace, appName, project)),
      body: JSON.stringify(body),
    });
    return handleJson(resp);
  }

  async function clearOverride(appName, appNamespace, project) {
    const url = proxyBase() + '/api/v1/overrides/' + encodeURIComponent(appName)
      + '?appNamespace=' + encodeURIComponent(appNamespace);
    const resp = await fetch(url, {
      method: 'DELETE',
      credentials: 'include',
      headers: proxyHeaders(appNamespace, appName, project),
    });
    return handleJson(resp);
  }

  // ── Backend capabilities (single source of truth for TTL + clear) ───────────
  // GET /api/v1/config exposes backend-owned limits so the UI never hardcodes
  // them. It still sends the app proxy headers when available because Argo's
  // proxy-extension auth path may require the same per-app context as state calls.
  // Memoized because it is the same for every app; a failed fetch is not cached so
  // it can retry, and callers fall back to FALLBACK_TTL_OPTIONS.
  let _configPromise = null;
  function fetchConfig(appName, appNamespace, project) {
    if (_configPromise) return _configPromise;
    const opts = { credentials: 'include' };
    if (appName && appNamespace && project) {
      opts.headers = proxyHeaders(appNamespace, appName, project);
    }
    _configPromise = fetch(proxyBase() + '/api/v1/config', opts)
      .then(function(resp) {
        if (!resp.ok) throw new Error('HTTP ' + resp.status);
        return resp.json();
      })
      .catch(function(err) {
        _configPromise = null; // don't cache a failure — allow a later retry
        throw err;
      });
    return _configPromise;
  }

  // Normalizes a possibly-null/partial config into safe UI values.
  function normalizeConfig(cfg) {
    cfg = cfg || {};
    const ttlOptions = Array.isArray(cfg.ttl_options) && cfg.ttl_options.length
      ? cfg.ttl_options
      : FALLBACK_TTL_OPTIONS;
    return {
      ttlOptions: ttlOptions,
      defaultTtlSeconds: pickTtl(ttlOptions, cfg.default_ttl_seconds || FALLBACK_DEFAULT_TTL_SECONDS),
      maxTtlSeconds: typeof cfg.max_ttl_seconds === 'number' ? cfg.max_ttl_seconds : null,
    };
  }

  // Returns a seconds value guaranteed to be one of ttlOptions: the requested
  // default if present, else the nearest option at or below it, else the first.
  function pickTtl(ttlOptions, wanted) {
    const values = ttlOptions.map(function(o) { return o.seconds; });
    if (!values.length) return FALLBACK_DEFAULT_TTL_SECONDS;
    if (values.indexOf(wanted) >= 0) return wanted;
    const lower = values.filter(function(v) { return v <= wanted; });
    if (lower.length) return Math.max.apply(null, lower);
    return values[0];
  }

  // ── Shared styles ──────────────────────────────────────────────────────────
  function badgeStyle(bg, fg) {
    return {
      background: bg || '#ebf4ff',
      color: fg || '#2b6cb0',
      padding: '2px 8px',
      borderRadius: '10px',
      fontSize: '11px',
      fontWeight: '600',
      fontFamily: 'monospace',
    };
  }

  function primaryButtonStyle(disabled) {
    return {
      padding: '6px 14px', borderRadius: '5px', border: '1px solid #2b6cb0',
      background: disabled ? '#a0aec0' : '#3182ce', color: '#fff',
      cursor: disabled ? 'not-allowed' : 'pointer', fontSize: '13px', fontWeight: '600',
    };
  }

  function secondaryButtonStyle(disabled) {
    return {
      padding: '6px 14px', borderRadius: '5px', border: '1px solid #cbd5e0',
      background: '#fff', color: disabled ? '#a0aec0' : '#4a5568',
      cursor: disabled ? 'not-allowed' : 'pointer', fontSize: '13px', fontWeight: '600',
    };
  }

  function inputStyle() {
    return { padding: '6px 8px', borderRadius: '4px', border: '1px solid #cbd5e0', fontSize: '13px', width: '100%', boxSizing: 'border-box' };
  }
