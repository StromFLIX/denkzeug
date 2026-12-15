// Observable Plot + D3 sandbox runner.
//
// Accepts EITHER:
//   1. Full JavaScript using the full `@observablehq/plot` (`Plot`) and `d3`
//      APIs — either an expression (`Plot.plot(...)`, `d3.create('svg')...`) or
//      multi-statement code returning an Element (or calling `render(node)`).
//   2. A declarative JSON spec `{ title, grid, data, marks: [{ mark, ... }] }`
//      for backwards compatibility and simple structured charts.
//
// Execution happens inside an isolated `<iframe sandbox="allow-scripts">`
// with an opaque origin and a locked-down CSP (`default-src 'none'; connect-src 'none'`),
// so model-authored code has full Plot + D3 expressive power without access to
// the host DOM, cookies, storage, credentials, or the network.

export const MAX_PLOT_CODE_CHARS = 250_000
export const MIN_PLOT_HEIGHT = 120
export const MAX_PLOT_HEIGHT = 1600

const MAX_FULLSCREEN_PLOT_HEIGHT = 8000

export function clampPlotHeight (value, { fullscreen = false } = {}) {
  const n = Number(value)
  if (!Number.isFinite(n)) return 320
  const maxHeight = fullscreen ? MAX_FULLSCREEN_PLOT_HEIGHT : MAX_PLOT_HEIGHT
  return Math.min(maxHeight, Math.max(MIN_PLOT_HEIGHT, Math.ceil(n)))
}

export function detectObservableMode (raw) {
  const trimmed = (raw || '').trim()
  if (!trimmed) return 'empty'
  if (trimmed.startsWith('{')) {
    try {
      const parsed = JSON.parse(trimmed)
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed) && Array.isArray(parsed.marks)) {
        return 'json'
      }
    } catch {
      // Not valid JSON (e.g. a JS block `{ const data = ...; return Plot.plot(...); }`).
    }
  }
  return 'js'
}

export function validateObservableCode (raw) {
  if (typeof raw !== 'string' || !raw.trim()) {
    throw new Error('Plot block is empty.')
  }
  if (raw.length > MAX_PLOT_CODE_CHARS) {
    throw new Error(`Plot block exceeds the ${MAX_PLOT_CODE_CHARS.toLocaleString()} character limit.`)
  }
}

function escapeInlineScript (source) {
  return String(source || '').replace(/<\/script/gi, '<\\/script')
}

function escapeCssValue (value, fallback) {
  const text = String(value ?? '').trim()
  if (!text || /[;<>{}\n\r]/.test(text)) return fallback
  return text
}

/**
 * Build the self-contained HTML document loaded into `<iframe sandbox="allow-scripts">`.
 * `d3Source` and `plotSource` are the bundled UMD builds of `d3` and `@observablehq/plot`.
 */
export function buildObservableSandboxDocument ({ d3Source, plotSource, instanceId, theme = {} }) {
  const bg = escapeCssValue(theme.background, 'transparent')
  const text = escapeCssValue(theme.text, '#20232c')
  const muted = escapeCssValue(theme.textMuted, '#606776')
  const border = escapeCssValue(theme.border, '#20232c1f')
  const accent = escapeCssValue(theme.accent, '#4b5fc0')
  const font = escapeCssValue(theme.font, "system-ui, -apple-system, 'Segoe UI', sans-serif")
  const scheme = theme.scheme === 'dark' ? 'dark' : 'light'

  // Strict CSP: no network, no subframes, no workers, no form submission, no external images.
  // Scripts are allowed only inline (plus 'unsafe-eval' for `new Function` to run the user's Plot/D3 snippet).
  // Because the iframe has `sandbox="allow-scripts"` (no `allow-same-origin`), its origin is `null`
  // and it cannot touch parent DOM, cookies, localStorage, or same-origin APIs.
  const csp = [
    "default-src 'none'",
    "script-src 'unsafe-inline' 'unsafe-eval'",
    "style-src 'unsafe-inline'",
    "img-src data: blob:",
    "font-src data:",
    "connect-src 'none'",
    "frame-src 'none'",
    "child-src 'none'",
    "worker-src 'none'",
    "object-src 'none'",
    "form-action 'none'",
    "base-uri 'none'"
  ].join('; ')

  const runner = `
(function () {
  const INSTANCE_ID = ${JSON.stringify(String(instanceId || ''))};
  const root = document.getElementById('root');
  let currentTheme = ${JSON.stringify({ bg, text, muted, border, accent, font, scheme })};
  let lastCode = '';
  let lastWidth = 640;

  // Disable WebRTC / Beacon / EventSource / WebSocket APIs defensively.
  for (const key of ['RTCPeerConnection', 'webkitRTCPeerConnection', 'WebSocket', 'EventSource']) {
    try { Object.defineProperty(globalThis, key, { value: undefined, writable: false, configurable: false }); } catch {}
  }

  function post (type, payload) {
    try {
      window.parent.postMessage({ __denkzeugPlot: true, id: INSTANCE_ID, type, ...payload }, '*');
    } catch {}
  }

  function applyTheme (t) {
    if (!t || typeof t !== 'object') return;
    currentTheme = { ...currentTheme, ...t };
    const s = document.documentElement.style;
    s.setProperty('--plot-bg', currentTheme.bg || 'transparent');
    s.setProperty('--plot-text', currentTheme.text || '#20232c');
    s.setProperty('--plot-muted', currentTheme.muted || '#606776');
    s.setProperty('--plot-border', currentTheme.border || '#20232c1f');
    s.setProperty('--plot-accent', currentTheme.accent || '#4b5fc0');
    s.setProperty('--plot-font', currentTheme.font || 'system-ui, sans-serif');
    document.documentElement.style.colorScheme = currentTheme.scheme === 'dark' ? 'dark' : 'light';
  }

  function reportHeight () {
    const h = Math.max(root.scrollHeight, root.getBoundingClientRect().height);
    if (h > 0) post('resize', { height: Math.ceil(h) });
  }

  const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(reportHeight) : null;
  if (ro) ro.observe(root);

  function coerceDates (rows, dateFields) {
    if (!Array.isArray(rows)) return rows;
    const explicit = Array.isArray(dateFields) ? new Set(dateFields.filter(f => typeof f === 'string')) : null;
    const isoRe = /^\\d{4}-\\d{2}-\\d{2}(?:[T ]\\d{2}:\\d{2}(?::\\d{2}(?:\\.\\d+)?)?(?:Z|[+-]\\d{2}:?\\d{2})?)?$/;
    return rows.map((row) => {
      if (!row || typeof row !== 'object' || Array.isArray(row)) return row;
      let copy = null;
      for (const [k, v] of Object.entries(row)) {
        if (typeof v === 'string' && (explicit ? explicit.has(k) : isoRe.test(v))) {
          const t = Date.parse(v);
          if (!Number.isNaN(t)) {
            copy ||= { ...row };
            copy[k] = new Date(t);
          }
        }
      }
      return copy || row;
    });
  }

  const TWO_ARG_TRANSFORMS = new Set([
    'bin', 'binX', 'binY', 'group', 'groupX', 'groupY', 'groupZ',
    'hexbin', 'map', 'mapX', 'mapY', 'window', 'windowX', 'windowY'
  ]);
  const DATA_FREE_MARKS = new Set([
    'axisFx', 'axisFy', 'axisX', 'axisY', 'frame', 'graticule',
    'gridFx', 'gridFy', 'gridX', 'gridY', 'hexgrid', 'sphere'
  ]);

  function applyTransform (spec, markOptions) {
    const name = spec.type || spec.transform;
    const fn = Plot[name];
    if (typeof fn !== 'function') throw new Error('Unknown Plot transform: ' + name);
    const inner = spec.input ? applyTransform(spec.input, markOptions) : markOptions;
    const rest = spec.options || Object.fromEntries(
      Object.entries(spec).filter(([k]) => !['type', 'transform', 'outputs', 'options', 'input'].includes(k))
    );
    const merged = { ...inner, ...rest };
    return TWO_ARG_TRANSFORMS.has(name) ? fn(spec.outputs || {}, merged) : fn(merged);
  }

  function renderJsonSpec (spec, width) {
    const rootData = spec.data !== undefined ? coerceDates(spec.data, spec.dateFields) : undefined;
    const marks = (spec.marks || []).map((m) => {
      const name = m.mark || m.type;
      const fn = Plot[name];
      if (typeof fn !== 'function') {
        throw new Error('Unknown Observable Plot mark: ' + String(name || '(missing)') + '. For custom shapes like pie/donut charts, write JavaScript using Plot + d3 (e.g. d3.pie() and d3.arc()).');
      }
      const data = m.data !== undefined ? coerceDates(m.data, m.dateFields) : rootData;
      const rawOpts = m.options !== undefined ? m.options : Object.fromEntries(
        Object.entries(m).filter(([k]) => !['mark', 'type', 'data', 'options', 'transform', 'dateFields'].includes(k))
      );
      const opts = m.transform ? applyTransform(m.transform, rawOpts) : rawOpts;
      if (DATA_FREE_MARKS.has(name) && data === undefined) return fn(opts);
      return fn(data ?? [], opts);
    });
    const plotOpts = { ...spec };
    delete plotOpts.data;
    delete plotOpts.dateFields;
    return Plot.plot({
      width,
      ...plotOpts,
      style: {
        background: 'transparent',
        color: 'var(--plot-text)',
        fontFamily: 'var(--plot-font)',
        fontSize: '12px',
        overflow: 'visible',
        maxWidth: '100%',
        ...(typeof plotOpts.style === 'object' && plotOpts.style ? plotOpts.style : {})
      },
      marks
    });
  }

  function wrapPlot (basePlot, defaultWidth) {
    return new Proxy(basePlot, {
      get (target, prop, receiver) {
        if (prop === 'plot') {
          return function (options = {}) {
            const opts = {
              width: defaultWidth,
              ...options,
              style: {
                background: 'transparent',
                color: 'var(--plot-text)',
                fontFamily: 'var(--plot-font)',
                fontSize: '12px',
                overflow: 'visible',
                maxWidth: '100%',
                ...(typeof options?.style === 'object' && options.style ? options.style : {})
              }
            };
            return target.plot(opts);
          };
        }
        return Reflect.get(target, prop, receiver);
      }
    });
  }

  function sanitizeNode (node) {
    if (!(node instanceof Node)) return;
    if (node instanceof Element) {
      for (const a of node.querySelectorAll('a')) {
        const href = a.getAttribute('href') || a.getAttributeNS('http://www.w3.org/1999/xlink', 'href') || '';
        if (href && !/^https?:/i.test(href)) {
          a.removeAttribute('href');
          a.removeAttributeNS('http://www.w3.org/1999/xlink', 'href');
        } else if (href) {
          a.setAttribute('target', '_blank');
          a.setAttribute('rel', 'noopener noreferrer');
        }
      }
    }
  }

  function mountOutput (output) {
    if (output == null) return false;
    if (output instanceof Node) {
      sanitizeNode(output);
      root.replaceChildren(output);
      return true;
    }
    if (typeof output === 'object' && typeof output.node === 'function') {
      const n = output.node();
      if (n instanceof Node) {
        sanitizeNode(n);
        root.replaceChildren(n);
        return true;
      }
    }
    if (Array.isArray(output) && output.every(item => item instanceof Node)) {
      const frag = document.createDocumentFragment();
      for (const item of output) {
        sanitizeNode(item);
        frag.append(item);
      }
      root.replaceChildren(frag);
      return true;
    }
    return false;
  }

  function executeJs (code, width) {
    let explicitOutput = null;
    const render = (node) => { explicitOutput = node; return node; };
    const themedPlot = wrapPlot(Plot, width);
    const theme = { ...currentTheme };

    // 1) Try evaluating as a single JS expression first (e.g. Plot.plot({...}) or d3.create('svg')...).
    let fn = null;
    let exprError = null;
    try {
      fn = new Function('Plot', 'd3', 'width', 'theme', 'render', 'container', '"use strict"; return (\\n' + code + '\\n);');
    } catch (e) {
      exprError = e;
    }

    // 2) Otherwise treat as a multi-statement function body.
    if (!fn) {
      try {
        fn = new Function('Plot', 'd3', 'width', 'theme', 'render', 'container', '"use strict";\\n' + code);
      } catch (bodyError) {
        throw bodyError || exprError;
      }
    }

    const returned = fn(themedPlot, d3, width, theme, render, root);
    const resolved = explicitOutput ?? returned;
    if (mountOutput(resolved)) return;
    // Allow code that appends directly into \`container\`.
    if (root.childNodes.length > 0) {
      sanitizeNode(root);
      return;
    }
    throw new Error('Plot script did not return an SVG/HTML element (return Plot.plot(...), a d3 node, or append to container).');
  }

  function run (code, width) {
    lastCode = code;
    lastWidth = Math.max(240, Math.min(Number(width) || 640, 1400));
    root.replaceChildren();
    try {
      const trimmed = (code || '').trim();
      if (!trimmed) throw new Error('Plot block is empty.');
      let jsonSpec = null;
      if (trimmed.startsWith('{')) {
        try {
          const parsed = JSON.parse(trimmed);
          if (parsed && typeof parsed === 'object' && !Array.isArray(parsed) && Array.isArray(parsed.marks)) {
            jsonSpec = parsed;
          }
        } catch {}
      }
      if (jsonSpec) {
        const el = renderJsonSpec(jsonSpec, lastWidth);
        mountOutput(el);
      } else {
        executeJs(trimmed, lastWidth);
      }
      requestAnimationFrame(() => {
        reportHeight();
        post('rendered', { height: Math.ceil(Math.max(root.scrollHeight, root.getBoundingClientRect().height)) });
      });
    } catch (err) {
      root.replaceChildren();
      post('error', { message: err && err.message ? String(err.message) : String(err) });
    }
  }

  // A focused iframe does not bubble key events to the host dialog.
  window.addEventListener('keydown', (event) => {
    if (event.isTrusted && event.key === 'Escape' && !event.defaultPrevented) post('escape', {});
  });

  window.addEventListener('message', (event) => {
    const msg = event.data;
    if (!msg || typeof msg !== 'object' || !msg.__denkzeugPlot || msg.id !== INSTANCE_ID) return;
    if (msg.type === 'theme') {
      applyTheme(msg.theme);
      if (lastCode) run(lastCode, lastWidth);
    } else if (msg.type === 'render') {
      if (msg.theme) applyTheme(msg.theme);
      run(msg.code, msg.width);
    }
  });

  applyTheme(currentTheme);
  post('ready', {});
})();
`

  return [
    '<!doctype html>',
    `<html lang="en" style="color-scheme:${scheme}">`,
    '<head>',
    '<meta charset="utf-8">',
    `<meta http-equiv="Content-Security-Policy" content="${csp}">`,
    '<meta name="viewport" content="width=device-width, initial-scale=1">',
    '<style>',
    `:root { --plot-bg: ${bg}; --plot-text: ${text}; --plot-muted: ${muted}; --plot-border: ${border}; --plot-accent: ${accent}; --plot-font: ${font}; }`,
    '* { box-sizing: border-box; }',
    'html, body { margin: 0; padding: 0; background: transparent; color: var(--plot-text); font-family: var(--plot-font); font-size: 13px; overflow: hidden; }',
    '#root { width: 100%; padding: 12px 14px; overflow-x: auto; }',
    '#root figure { margin: 0; max-width: 100%; background: transparent; color: var(--plot-text); }',
    '#root figure h2 { margin: 0 0 2px; font-size: 15px; font-weight: 600; color: var(--plot-text); }',
    '#root figure h3 { margin: 0 0 8px; font-size: 13px; font-weight: 400; color: var(--plot-muted); }',
    '#root figcaption { margin-top: 6px; font-size: 12px; color: var(--plot-muted); }',
    '#root svg { display: block; max-width: 100%; height: auto; background: transparent; }',
    '</style>',
    '</head>',
    '<body>',
    '<div id="root"></div>',
    `<script>${escapeInlineScript(d3Source)}</script>`,
    `<script>${escapeInlineScript(plotSource)}</script>`,
    `<script>${escapeInlineScript(runner)}</script>`,
    '</body>',
    '</html>'
  ].join('')
}
