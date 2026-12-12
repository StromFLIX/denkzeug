# Pane layout and copy

Use the existing design tokens instead of choosing page-specific margins and font sizes. Normal panes use `pane-head--unified`, `tabs--unified`, and `pane-body--unified`. A pane has one page heading and one visual primary action, if appropriate. Use `pane-head--task` to place actions below the identity on narrow detail screens. Keep DOM order in reading order. Settings uses the same title, section, and gutter tokens with its own destination navigation.

Use the `--type-*` roles for title, section, prose, control labels and metadata. Use `--space-*` for relationships: small gaps within a group, larger gaps between sections. Keep prose near `--measure-reading`; use `--measure-form` for settings and let code, output previews, tables and graphs use the space they need. The canvas and chat composer own their own layout and scrolling. Keep data-skin parts and use theme surface and text tokens. At smaller sizes, wrap or stack instead of clipping essential labels, and keep touch targets at least 44 CSS px.

**Workspace** is where the person and agent work together in a chat; published files are outputs inside it. **Device preferences** are local to the current browser or app. A workflow has **runs**, and a run returns a **result**. Format comparable timestamps the same way; make raw timestamps and identifiers available in technical details. Distinguish no data, no matches, and load failure, and only offer next steps the user can actually take.

`tests/unified-panes.spec.js` exercises those shared rules across the workflow → run → chat path and Device preferences. Keep separate coverage for short keyboard viewports, stylesheet skins, and full-bleed editors.
