  // ── Application resource tab ───────────────────────────────────────────────
  // Primary per-app entry point. Argo renders this in the right-side resource
  // details panel for Application resources. The normal Application page passes
  // the full current Application as `application`; resource nodes may only carry
  // name/namespace, so this first version targets the current app cleanly and
  // falls back to the resource identity when available.
  function SourceOverrideResourceTab(props) {
    const app = applicationForResourceTab(props || {});
    if (!app || !app.metadata || !app.spec || !app.spec.project) {
      return React.createElement('div', { style: { padding: '16px', color: '#718096', fontSize: '13px' } },
        'Source override needs the full Application context. Open the Application page to set an override.'
      );
    }
    return React.createElement(OverrideFlyout, { application: app });
  }

  function applicationForResourceTab(props) {
    const application = props.application;
    const resource = props.resource;

    // Best case: Argo gives the selected Application object with spec.project.
    if (resource && resource.kind === 'Application' && resource.metadata && resource.spec && resource.spec.project) {
      return resource;
    }

    // Current app page: use the full Application object Argo already passes.
    if (application && application.metadata && application.spec && application.spec.project) {
      return application;
    }

    return null;
  }
