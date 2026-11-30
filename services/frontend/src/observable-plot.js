const MAX_SPEC_CHARS = 200_000
const MAX_DATA_ROWS = 10_000
const MAX_MARKS = 32
const MAX_DEPTH = 12
const MAX_DIMENSION = 2400
const MIN_DIMENSION = 120

// Marks that render cleanly inside inline SVG/HTML without network fetches.
// `image` is intentionally excluded because it can trigger arbitrary external URL loads.
export const SUPPORTED_MARKS = new Set([
  'area', 'areaX', 'areaY', 'arrow', 'auto',
  'axisFx', 'axisFy', 'axisX', 'axisY',
  'barX', 'barY', 'bollinger', 'bollingerX', 'bollingerY', 'boxX', 'boxY',
  'cell', 'cellX', 'cellY', 'contour', 'crosshair', 'crosshairX', 'crosshairY',
  'delaunayLink', 'delaunayMesh', 'density', 'differenceX', 'differenceY',
  'dot', 'dotX', 'dotY', 'frame', 'geo', 'graticule',
  'gridFx', 'gridFy', 'gridX', 'gridY', 'hexgrid', 'hull',
  'line', 'lineX', 'lineY', 'linearRegressionX', 'linearRegressionY', 'link',
  'raster', 'rect', 'rectX', 'rectY', 'ruleX', 'ruleY',
  'sphere', 'spike', 'text', 'textX', 'textY', 'tickX', 'tickY', 'tip',
  'tree', 'treeLink', 'treeNode', 'vector', 'vectorX', 'vectorY',
  'voronoi', 'voronoiMesh', 'waffleX', 'waffleY'
])

// Standard Plot transforms that compose cleanly around mark options.
export const SUPPORTED_TRANSFORMS = new Set([
  'bin', 'binX', 'binY', 'centroid', 'dodgeX', 'dodgeY',
  'filter', 'geoCentroid', 'group', 'groupX', 'groupY', 'groupZ',
  'hexbin', 'map', 'mapX', 'mapY', 'normalize', 'normalizeX', 'normalizeY',
  'pointer', 'pointerX', 'pointerY', 'reverse',
  'select', 'selectFirst', 'selectLast', 'selectMaxX', 'selectMaxY', 'selectMinX', 'selectMinY',
  'shiftX', 'shiftY', 'sort',
  'stackX', 'stackX1', 'stackX2', 'stackY', 'stackY1', 'stackY2',
  'treeLink', 'treeNode', 'window', 'windowX', 'windowY'
])

const TWO_ARG_TRANSFORMS = new Set([
  'bin', 'binX', 'binY', 'group', 'groupX', 'groupY', 'groupZ',
  'hexbin', 'map', 'mapX', 'mapY', 'window', 'windowX', 'windowY'
])

const DATA_FREE_MARKS = new Set([
  'axisFx', 'axisFy', 'axisX', 'axisY', 'frame', 'graticule',
  'gridFx', 'gridFy', 'gridX', 'gridY', 'hexgrid', 'sphere'
])

const TOP_LEVEL_KEYS = new Set([
  'title', 'subtitle', 'caption', 'ariaLabel', 'ariaDescription',
  'width', 'height', 'aspectRatio', 'inset',
  'margin', 'marginTop', 'marginRight', 'marginBottom', 'marginLeft',
  'grid', 'round', 'nice', 'clip', 'clamp', 'zero', 'nice',
  'x', 'y', 'fx', 'fy', 'color', 'opacity', 'symbol', 'r', 'length', 'projection',
  'facet', 'marks', 'data'
])

const SCALE_KEYS = new Set([
  'type', 'domain', 'range', 'unknown', 'scheme', 'interpolate', 'pivot',
  'symmetric', 'clamp', 'round', 'nice', 'zero', 'percent', 'reverse',
  'padding', 'paddingInner', 'paddingOuter', 'align', 'base', 'exponent',
  'constant', 'inset', 'insetLeft', 'insetRight', 'insetTop', 'insetBottom',
  'axis', 'grid', 'label', 'labelAnchor', 'labelOffset', 'labelArrow',
  'ticks', 'tickSpacing', 'tickSize', 'tickPadding', 'tickRotate',
  'tickFormat', 'line', 'legend', 'columns', 'swatchSize', 'swatchWidth', 'swatchHeight',
  'marginLeft', 'width', 'height', 'n', 'interval', 'transform'
])

const SAFE_URL_RE = /^https?:/i
const BLOCKED_OPTION_KEYS = new Set([
  '__proto__', 'constructor', 'prototype',
  'style', 'className', 'document', 'render', 'src', 'xlinkHref'
])

function isPlainObject (value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function clampNumber (value, min, max) {
  if (typeof value !== 'number' || !Number.isFinite(value)) return undefined
  return Math.min(max, Math.max(min, value))
}

function coerceDateValues (rows, dateFields) {
  if (!Array.isArray(rows)) return rows
  if (rows.length > MAX_DATA_ROWS) {
    throw new Error(`Plot data exceeds the ${MAX_DATA_ROWS.toLocaleString()} row limit.`)
  }
  const explicit = Array.isArray(dateFields) ? new Set(dateFields.filter(f => typeof f === 'string')) : null
  const isoRe = /^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?$/
  return rows.map((row) => {
    if (!isPlainObject(row)) return row
    let copy = null
    for (const [key, value] of Object.entries(row)) {
      if (typeof value === 'string' && (explicit ? explicit.has(key) : isoRe.test(value))) {
        const parsed = Date.parse(value)
        if (!Number.isNaN(parsed)) {
          copy ||= { ...row }
          copy[key] = new Date(parsed)
        }
      }
    }
    return copy || row
  })
}

function sanitizeValue (value, depth = 0) {
  if (depth > MAX_DEPTH) throw new Error('Plot specification is nested too deeply.')
  if (value == null || typeof value === 'boolean' || typeof value === 'number' || typeof value === 'string') {
    return value
  }
  if (value instanceof Date) return value
  if (Array.isArray(value)) {
    return value.map(item => sanitizeValue(item, depth + 1))
  }
  if (isPlainObject(value)) {
    const out = {}
    for (const [key, entry] of Object.entries(value)) {
      if (BLOCKED_OPTION_KEYS.has(key)) continue
      if (key === 'href') {
        if (typeof entry === 'string' && SAFE_URL_RE.test(entry)) out.href = entry
        continue
      }
      out[key] = sanitizeValue(entry, depth + 1)
    }
    return out
  }
  return undefined
}

function sanitizeScale (scale, depth = 0) {
  if (!isPlainObject(scale)) return undefined
  const out = {}
  for (const [key, value] of Object.entries(scale)) {
    if (!SCALE_KEYS.has(key) || BLOCKED_OPTION_KEYS.has(key)) continue
    out[key] = sanitizeValue(value, depth + 1)
  }
  return out
}

/**
 * Parse and validate a declarative Observable Plot JSON specification.
 * Returns a normalized, safe spec object ready for buildObservablePlot().
 */
export function parseObservablePlotSpec (raw) {
  if (typeof raw !== 'string' || !raw.trim()) {
    throw new Error('Plot block is empty.')
  }
  if (raw.length > MAX_SPEC_CHARS) {
    throw new Error(`Plot specification exceeds the ${MAX_SPEC_CHARS.toLocaleString()} character limit.`)
  }
  let parsed
  try {
    parsed = JSON.parse(raw)
  } catch (error) {
    throw new Error(`Invalid JSON in observable plot block: ${error.message}`)
  }
  if (!isPlainObject(parsed)) {
    throw new Error('Observable plot specification must be a JSON object.')
  }
  if (!Array.isArray(parsed.marks) || parsed.marks.length === 0) {
    throw new Error('Observable plot specification must include a non-empty "marks" array.')
  }
  if (parsed.marks.length > MAX_MARKS) {
    throw new Error(`Plot specification exceeds the ${MAX_MARKS} mark limit.`)
  }

  const rootData = parsed.data !== undefined ? coerceDateValues(sanitizeValue(parsed.data), parsed.dateFields) : undefined
  const spec = { marks: [] }

  for (const [key, value] of Object.entries(parsed)) {
    if (key === 'marks' || key === 'data' || key === 'dateFields' || !TOP_LEVEL_KEYS.has(key)) continue
    if (key === 'width' || key === 'height') {
      const clamped = clampNumber(value, MIN_DIMENSION, MAX_DIMENSION)
      if (clamped !== undefined) spec[key] = clamped
      continue
    }
    if (['x', 'y', 'fx', 'fy', 'color', 'opacity', 'symbol', 'r', 'length'].includes(key)) {
      const clean = sanitizeScale(value)
      if (clean) spec[key] = clean
      continue
    }
    spec[key] = sanitizeValue(value)
  }

  for (const markSpec of parsed.marks) {
    if (!isPlainObject(markSpec)) {
      throw new Error('Each entry in "marks" must be an object with a "mark" name.')
    }
    const markName = markSpec.mark || markSpec.type
    if (typeof markName !== 'string' || !SUPPORTED_MARKS.has(markName)) {
      throw new Error(`Unsupported Observable Plot mark: ${String(markName || '(missing)')}`)
    }
    const markData = markSpec.data !== undefined
      ? coerceDateValues(sanitizeValue(markSpec.data), markSpec.dateFields)
      : rootData
    const options = markSpec.options !== undefined
      ? sanitizeValue(markSpec.options)
      : sanitizeValue(
          Object.fromEntries(
            Object.entries(markSpec).filter(([k]) => !['mark', 'type', 'data', 'options', 'transform', 'dateFields'].includes(k))
          )
        )

    let transform = null
    if (markSpec.transform !== undefined) {
      transform = normalizeTransform(markSpec.transform)
    }

    spec.marks.push({
      mark: markName,
      data: markData,
      options: isPlainObject(options) ? options : {},
      transform
    })
  }

  return spec
}

function normalizeTransform (transformSpec, depth = 0) {
  if (depth > 4) throw new Error('Too many nested plot transforms.')
  if (!isPlainObject(transformSpec)) {
    throw new Error('Mark "transform" must be an object with a "type" field.')
  }
  const name = transformSpec.type || transformSpec.transform
  if (typeof name !== 'string' || !SUPPORTED_TRANSFORMS.has(name)) {
    throw new Error(`Unsupported Observable Plot transform: ${String(name || '(missing)')}`)
  }
  const outputs = transformSpec.outputs !== undefined ? sanitizeValue(transformSpec.outputs) : undefined
  const options = transformSpec.options !== undefined
    ? sanitizeValue(transformSpec.options)
    : sanitizeValue(
        Object.fromEntries(
          Object.entries(transformSpec).filter(([k]) => !['type', 'transform', 'outputs', 'options', 'input'].includes(k))
        )
      )
  const nested = transformSpec.input ? normalizeTransform(transformSpec.input, depth + 1) : null
  return { name, outputs, options: isPlainObject(options) ? options : {}, nested }
}

function applyTransform (Plot, transform, markOptions) {
  const innerOptions = transform.nested
    ? applyTransform(Plot, transform.nested, markOptions)
    : markOptions
  const merged = { ...innerOptions, ...transform.options }
  const fn = Plot[transform.name]
  if (typeof fn !== 'function') {
    throw new Error(`Transform "${transform.name}" is unavailable in Observable Plot.`)
  }
  if (TWO_ARG_TRANSFORMS.has(transform.name)) {
    return fn(transform.outputs || {}, merged)
  }
  return fn(merged)
}

function buildMark (Plot, markDef) {
  const fn = Plot[markDef.mark]
  if (typeof fn !== 'function') {
    throw new Error(`Mark "${markDef.mark}" is unavailable in Observable Plot.`)
  }
  const options = markDef.transform
    ? applyTransform(Plot, markDef.transform, markDef.options)
    : markDef.options

  if (DATA_FREE_MARKS.has(markDef.mark) && markDef.data === undefined) {
    return fn(options)
  }
  return fn(markDef.data ?? [], options)
}

/**
 * Render a validated Observable Plot spec into a DOM node (SVG or <figure>).
 * Applies responsive width and Denkzeug theme styling defaults.
 */
export function buildObservablePlot (Plot, spec, { width } = {}) {
  const marks = spec.marks.map(markDef => buildMark(Plot, markDef))
  const resolvedWidth = clampNumber(spec.width ?? width ?? 640, MIN_DIMENSION, MAX_DIMENSION)
  const plotOptions = {
    ...spec,
    width: resolvedWidth,
    style: {
      background: 'transparent',
      color: 'var(--text)',
      fontFamily: 'var(--font)',
      fontSize: '12px',
      overflow: 'visible',
      maxWidth: '100%'
    },
    marks
  }
  return Plot.plot(plotOptions)
}
