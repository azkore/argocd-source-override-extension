  // ── StatusPanel ───────────────────────────────────────────────────────────
  // Passive, NON-primary signal on the Application status panel. Renders nothing
  // unless an override is active (or active-but-degraded), so it consumes zero
  // status-row width in the common no-override case. Click opens the native
  // flyout if Argo wires one. Setting/clearing overrides is not done here.
  function StatusPanel(props) {
    const application = props.application;
    const openFlyout = props.openFlyout;

    const appName = application && application.metadata && application.metadata.name;
    const appNamespace = application && application.metadata && application.metadata.namespace;
    const project = application && application.spec && application.spec.project;
    const appSignal = overrideRelevantSignature(application);

    const [state, setState] = useState(null);
    const [loading, setLoading] = useState(true);
    const [fetchError, setFetchError] = useState(null);
    useExpiryRerender(state);

    useEffect(function() {
      if (!appName || !appNamespace || !project) { setLoading(false); return; }
      const key = cacheKey(appName, appNamespace);
      const cached = _overrideCache[key];
      if (isCacheFresh(cached)) {
        setState(cached.data);
        setLoading(false);
      }

      function loadFresh(showLoading) {
        if (showLoading) setLoading(true);
        fetchOverride(appName, appNamespace, project)
          .then(function(data) {
            const ts = new Date().toISOString();
            _overrideCache[key] = { data: data, timestamp: ts };
            publishCacheUpdate(key);
            setState(data);
            setFetchError(null);
            setLoading(false);
          })
          .catch(function(err) {
            setFetchError(err.message);
            setLoading(false);
          });
      }

      loadFresh(!isCacheFresh(cached));
      function handleCacheUpdated(event) {
        if (!event || !event.detail || event.detail.key !== key || !_overrideCache[key]) return;
        const c = _overrideCache[key];
        setState(c.data);
        setFetchError(null);
        setLoading(false);
      }
      window.addEventListener('source-override:cache-updated', handleCacheUpdated);
      return function() {
        window.removeEventListener('source-override:cache-updated', handleCacheUpdated);
      };
    }, [appName, appNamespace, project, appSignal]);

    if (loading) return null;

    const active = !!(state && state.active);

    // No tile in the common case: not active, or a transient fetch error. Errors
    // surface in the flyout, not as a permanent per-app status tile.
    if (!active || fetchError) return null;

    const revision = (state && state.requested_revision) || liveRevisionLabel(state) || 'unknown';
    const live = liveRevisionLabel(state);
    const requestedBy = (state && state.requested_by) || 'unknown';
    const expiry = state && state.expires_at ? formatExpiry(state.expires_at) : '';
    const expired = active && (expiry === 'expired' || (state.warning || '').indexOf('expired') >= 0);
    const degraded = overrideDegraded(state) && !expired;
    const expiryLine = expired ? 'clearing soon' : (expiry ? 'expires ' + expiry : '');

    const icon = degraded ? 'fa fa-exclamation-triangle' : 'fa fa-arrow-alt-circle-up';
    const color = degraded ? 'rgb(220, 38, 38)' : (expired ? 'rgb(244, 192, 48)' : 'rgb(245, 130, 32)');
    const text = degraded ? 'Not in effect' : (expired ? 'Expired' : 'Overridden');
    const title = degraded
      ? 'Requested ' + revision + (live ? ', live ' + live : '') + ' — override not in effect'
      : (expired
        ? 'Override for ' + revision + ' expired and is waiting to be cleared'
        : 'Overridden to ' + revision + ' by ' + requestedBy + (expiryLine ? ', ' + expiryLine : ''));

    const labelEl = React.createElement('label', null, 'SOURCE OVERRIDE');

    return React.createElement('div', { className: 'application-status-panel__item', title: title },
      labelEl,
      React.createElement('div', { className: 'application-status-panel__item-value' },
        React.createElement('a', { onClick: openFlyout, style: { cursor: openFlyout ? 'pointer' : 'default' } },
          React.createElement('i', { className: icon, style: { color: color } }),
          ' ' + text
        )
      ),
      React.createElement('div', {
        className: 'application-status-panel__item-name',
      }, degraded ? 'requested ' + revision : 'to ' + revision),
      React.createElement('div', {
        className: 'application-status-panel__item-name',
      }, degraded && live ? 'live ' + live : 'by ' + requestedBy),
      expiryLine && React.createElement('div', {
        className: 'application-status-panel__item-name',
      }, expiryLine)
    );
  }
