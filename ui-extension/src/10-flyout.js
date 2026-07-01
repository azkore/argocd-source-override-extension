  // ── OverrideFlyout ───────────────────────────────────────────────────────────
  // Opened from the status panel. Shows the current override, lets the user set a
  // new revision (with reason + TTL) or clear it, and flags the reset-to-base case.
  function OverrideFlyout(props) {
    const application = props.application;

    const appName = application && application.metadata && application.metadata.name;
    const appNamespace = application && application.metadata && application.metadata.namespace;
    const project = application && application.spec && application.spec.project;
    const appSignal = overrideRelevantSignature(application);

    // Sources for the multi-source picker. The backend selects by index into the
    // live spec.sources; single-source apps send no selector at all.
    const sources = (application && application.spec && application.spec.sources) || [];
    const multiSource = sources.length > 1;

    const [state, setState] = useState(null);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState(null);
    const [busy, setBusy] = useState(false);
    const [checkedAt, setCheckedAt] = useState(null);
    useExpiryRerender(state);

    // Form fields.
    const [revision, setRevision] = useState('');
    const [reason, setReason] = useState('');
    const [ttlSeconds, setTtlSeconds] = useState(null); // null until the user picks; defaults from config
    const [sourceIndex, setSourceIndex] = useState(0);  // which spec.sources entry to override (multi-source only)

    // Backend capabilities (TTL options). null until loaded, then normalizeConfig
    // falls back to FALLBACK_TTL_OPTIONS.
    const [config, setConfig] = useState(null);
    const cfg = normalizeConfig(config);
    const effectiveTtl = ttlSeconds != null ? ttlSeconds : cfg.defaultTtlSeconds;
    const selectedSource = multiSource ? sources[sourceIndex] : (sources[0] || (application && application.spec && application.spec.source) || {});

    const load = useCallback(function() {
      if (!appName || !appNamespace || !project) return;
      setLoading(true);
      setError(null);
      fetchOverride(appName, appNamespace, project)
        .then(function(data) {
          const key = cacheKey(appName, appNamespace);
          const ts = new Date().toISOString();
          _overrideCache[key] = { data: data, timestamp: ts };
          publishCacheUpdate(key);
          setState(data);
          setCheckedAt(ts);
          setLoading(false);
        })
        .catch(function(err) {
          setError(err.message);
          setLoading(false);
        });
    }, [appName, appNamespace, project]);

    useEffect(function() {
      const key = cacheKey(appName, appNamespace);
      const cached = _overrideCache[key];
      if (isCacheFresh(cached)) {
        setState(cached.data);
        setCheckedAt(cached.timestamp);
        setLoading(false);
      }
      load();
    }, [load, appSignal]);

    useEffect(function() {
      let cancelled = false;
      fetchConfig(appName, appNamespace, project)
        .then(function(c) { if (!cancelled) setConfig(c); })
        .catch(function() { /* keep null -> normalizeConfig falls back */ });
      return function() { cancelled = true; };
    }, [appName, appNamespace, project]);

    function apply() {
      const rev = revision.trim();
      if (!rev || busy) return;
      setBusy(true);
      setError(null);
      const body = { revision: rev, reason: reason.trim(), ttlSeconds: effectiveTtl };
      if (multiSource) body.sourceIndex = sourceIndex; // single-source: send no selector
      setOverride(appName, appNamespace, project, body)
        .then(function(data) {
          const key = cacheKey(appName, appNamespace);
          _overrideCache[key] = { data: data, timestamp: new Date().toISOString() };
          publishCacheUpdate(key);
          setState(data);
          setRevision('');
          setReason('');
          setBusy(false);
        })
        .catch(function(err) {
          setError(err.message);
          setBusy(false);
        });
    }

    function clear() {
      if (busy) return;
      setBusy(true);
      setError(null);
      clearOverride(appName, appNamespace, project)
        .then(function(data) {
          const key = cacheKey(appName, appNamespace);
          _overrideCache[key] = { data: data, timestamp: new Date().toISOString() };
          publishCacheUpdate(key);
          setState(data);
          setBusy(false);
        })
        .catch(function(err) {
          setError(err.message);
          setBusy(false);
        });
    }

    const active = !!(state && state.active);
    const degraded = overrideDegraded(state);

    function fieldRow(label, valueEl) {
      return React.createElement('div', { style: { display: 'flex', gap: '10px', marginBottom: '6px', fontSize: '13px' } },
        React.createElement('div', { style: { minWidth: '92px', color: '#718096', textAlign: 'right', flexShrink: '0' } }, label),
        React.createElement('div', { style: { color: '#2d3748', overflowWrap: 'anywhere' } }, valueEl)
      );
    }

    function currentSection() {
      if (!active) {
        return React.createElement('div', {
          style: { display: 'flex', alignItems: 'center', gap: '6px', color: '#718096', fontSize: '13px', background: '#f7fafc', border: '1px solid #e2e8f0', borderRadius: '6px', padding: '10px 12px', marginBottom: '16px' },
        },
          React.createElement('i', { className: 'fa fa-code-branch' }),
          React.createElement('span', null, 'No override active — tracking the app’s configured revision.')
        );
      }

      const live = liveRevisionLabel(state);
      const rows = [
        fieldRow('Requested', React.createElement('span', { style: badgeStyle() }, state.requested_revision || 'unknown')),
        live && fieldRow('Live', React.createElement('span', { style: badgeStyle(degraded ? '#fed7d7' : '#c6f6d5', degraded ? '#c53030' : '#276749') }, live)),
        state.requested_by && fieldRow('By', state.requested_by),
        state.requested_at && fieldRow('At', formatDateTime(state.requested_at)),
        state.expires_at && fieldRow('Expires', formatDateTime(state.expires_at) + (formatExpiry(state.expires_at) ? ' · ' + formatExpiry(state.expires_at) : '')),
        state.reason && fieldRow('Reason', state.reason),
      ].filter(Boolean);

      return React.createElement('div', { style: { background: '#fff', border: '1px solid ' + (degraded ? '#feb2b2' : '#9ae6b4'), borderRadius: '6px', padding: '12px', marginBottom: '16px' } },
        rows,
        React.createElement('div', { style: { marginTop: '10px' } },
          React.createElement('button', {
            onClick: clear,
            disabled: busy,
            style: secondaryButtonStyle(busy),
          }, 'Clear override')
        )
      );
    }

    function warningBanner() {
      const msg = state && state.warning;
      if (!msg) return null;
      return React.createElement('div', {
        style: { background: '#fffaf0', border: '1px solid #fbd38d', borderRadius: '6px', padding: '10px 12px', marginBottom: '16px', fontSize: '12px', color: '#7b341e', lineHeight: '1.45' },
      },
        React.createElement('div', { style: { fontWeight: '700', marginBottom: '4px' } }, '⚠ ' + (degraded ? 'Override not in effect' : 'Heads up')),
        msg
      );
    }

    function sourceOptionLabel(src, i) {
      const parts = ['[' + i + ']'];
      if (src.repoURL) parts.push(String(src.repoURL).replace(/^https?:\/\//, '').replace(/\.git$/, ''));
      if (src.chart) parts.push('chart: ' + src.chart);
      else if (src.path) parts.push('path: ' + src.path);
      if (src.ref) parts.push('ref: ' + src.ref);
      parts.push('→ ' + (src.targetRevision || 'HEAD'));
      return parts.join(' · ');
    }

    function revisionFieldMeta(src) {
      if (src && src.chart) {
        return {
          label: 'Chart version',
          help: 'Helm chart version from the selected chart repository.',
          placeholder: src.targetRevision || '0.13.8',
        };
      }
      if (src && (src.repoURL || src.path || src.ref)) {
        return {
          label: 'Revision',
          help: 'Branch, tag, or commit SHA from the selected Git repository.',
          placeholder: 'feat/my-branch',
        };
      }
      return {
        label: 'Target revision',
        help: 'Revision value for the selected source.',
        placeholder: 'main',
      };
    }

    function formSection() {
      const revisionMeta = revisionFieldMeta(selectedSource);
      return React.createElement('div', { style: { borderTop: '1px solid #edf2f7', paddingTop: '16px' } },
        React.createElement('div', { style: { fontSize: '11px', fontWeight: '700', textTransform: 'uppercase', letterSpacing: '0.08em', color: '#a0aec0', marginBottom: '12px' } },
          active ? 'Change override' : 'Set override'),
        multiSource && React.createElement('div', { style: { marginBottom: '10px' } },
          React.createElement('label', { style: { display: 'block', fontSize: '12px', color: '#718096', marginBottom: '4px' } }, 'Source to override'),
          React.createElement('select', {
            value: String(sourceIndex),
            onChange: function(e) { setSourceIndex(Number(e.target.value)); },
            style: inputStyle(),
          },
            sources.map(function(src, i) {
              return React.createElement('option', { key: i, value: String(i) }, sourceOptionLabel(src, i));
            })
          )
        ),
        React.createElement('div', { style: { marginBottom: '10px' } },
          React.createElement('label', { style: { display: 'block', fontSize: '12px', color: '#718096', marginBottom: '4px' } }, revisionMeta.label),
          React.createElement('input', {
            type: 'text', value: revision, placeholder: revisionMeta.placeholder,
            onChange: function(e) { setRevision(e.target.value); },
            onKeyDown: function(e) { if (e.key === 'Enter') apply(); },
            style: inputStyle(),
          }),
          React.createElement('div', { style: { marginTop: '4px', fontSize: '11px', color: '#a0aec0', lineHeight: '1.35' } }, revisionMeta.help)
        ),
        React.createElement('div', { style: { marginBottom: '10px' } },
          React.createElement('label', { style: { display: 'block', fontSize: '12px', color: '#718096', marginBottom: '4px' } }, 'Reason'),
          React.createElement('input', {
            type: 'text', value: reason, placeholder: 'e.g. testing PR #123',
            onChange: function(e) { setReason(e.target.value); },
            style: inputStyle(),
          })
        ),
        React.createElement('div', { style: { marginBottom: '14px' } },
          React.createElement('label', { style: { display: 'block', fontSize: '12px', color: '#718096', marginBottom: '4px' } }, 'Expires after'),
          React.createElement('select', {
            value: String(effectiveTtl),
            onChange: function(e) { setTtlSeconds(Number(e.target.value)); },
            style: inputStyle(),
          },
            cfg.ttlOptions.map(function(opt) {
              return React.createElement('option', { key: opt.seconds, value: String(opt.seconds) }, opt.label);
            })
          )
        ),
        React.createElement('button', { onClick: apply, disabled: busy || !revision.trim(), style: primaryButtonStyle(busy || !revision.trim()) },
          busy ? 'Applying…' : (active ? 'Replace override' : 'Apply override'))
      );
    }

    return React.createElement('div', { style: { padding: '16px', fontFamily: 'inherit', maxWidth: '720px' } },
      React.createElement('div', { style: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '20px' } },
        !loading
          ? React.createElement('div', { style: { fontSize: '12px', color: '#a0aec0' } }, 'Checked ' + formatTime(checkedAt))
          : React.createElement('div', null),
        React.createElement('button', {
          onClick: load, disabled: loading || busy,
          style: { padding: '4px 10px', fontSize: '12px', cursor: 'pointer', border: '1px solid #ccc', borderRadius: '4px', background: '#fff' },
        }, loading ? '…' : '↻ Refresh')
      ),

      error && React.createElement('div', {
        style: { background: '#fff5f5', border: '1px solid #feb2b2', borderRadius: '4px', padding: '10px', color: '#e53e3e', marginBottom: '16px', fontSize: '13px' },
      }, error),

      loading
        ? React.createElement('div', { style: { color: '#888', fontSize: '13px' } }, 'Loading…')
        : React.createElement('div', null,
            warningBanner(),
            currentSection(),
            formSection()
          )
    );
  }
