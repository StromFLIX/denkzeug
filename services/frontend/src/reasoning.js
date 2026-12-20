const EFFORT_LABELS = { off: 'Off', none: 'None', minimal: 'Minimal', low: 'Low', medium: 'Medium', high: 'High', xhigh: 'Extra high', max: 'Max' }

export const effortLabel = (effort) => EFFORT_LABELS[effort] || effort

export function defaultReasoningLabel (model) {
  const effort = model?.automatic_reasoning_effort
  return effort ? `Automatic (${effortLabel(effort)})` : 'Provider default'
}
