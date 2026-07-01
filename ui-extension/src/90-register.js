  // ── Register extensions ───────────────────────────────────────────────────
  // Status panel item on the Application view + a flyout to set/clear overrides.
  // The id `source-override` must be unique across installed extensions so it
  // coexists with drift-detector.
  window.extensionsAPI.registerStatusPanelExtension(
    StatusPanel,
    'Source Override',
    'source-override',
    OverrideFlyout
  );

  if (window.extensionsAPI.registerResourceExtension) {
    window.extensionsAPI.registerResourceExtension(
      SourceOverrideResourceTab,
      'argoproj.io',
      'Application',
      'Source Override'
    );
  }

})(window);
