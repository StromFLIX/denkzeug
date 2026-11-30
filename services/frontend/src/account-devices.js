// Best-effort labels from the UA already stored with a session. Never use these
// labels for trust, authentication, capabilities or precise hardware/version claims.
export function describeDevice (session = {}) {
  const ua = typeof session.device === 'string' ? session.device : ''
  let platform = 'Unknown device', icon = 'devices'
  if (/iPhone|iPod/i.test(ua)) { platform = 'iPhone'; icon = 'smartphone' }
  else if (/iPad/i.test(ua)) { platform = 'iPad'; icon = 'tablet_mac' }
  else if (/Android/i.test(ua)) { platform = 'Android'; icon = /Mobile/i.test(ua) ? 'smartphone' : 'tablet_android' }
  else if (/Windows NT/i.test(ua)) { platform = 'Windows'; icon = 'computer' }
  else if (/CrOS/i.test(ua)) { platform = 'ChromeOS'; icon = 'laptop_chromebook' }
  else if (/Macintosh|Mac OS X/i.test(ua)) { platform = 'Mac'; icon = 'computer' }
  else if (/Linux|X11/i.test(ua)) { platform = 'Linux'; icon = 'computer' }
  let browser = 'Unknown browser'
  // Edge/Firefox on iOS and Chromium derivatives also contain Safari/Chrome.
  if (/Edg(?:e|A|iOS)?\//i.test(ua)) browser = 'Edge'
  else if (/Firefox\/|FxiOS\//i.test(ua)) browser = 'Firefox'
  else if (/OPR\/|OPiOS\//i.test(ua)) browser = 'Opera'
  else if (/SamsungBrowser\//i.test(ua)) browser = 'Samsung Internet'
  else if (/Chrome\/|CriOS\//i.test(ua)) browser = 'Chrome'
  else if (/Safari\//i.test(ua) && /Version\//i.test(ua)) browser = 'Safari'
  return { platform, browser, icon, name: session.native ? 'Denkzeug app' : browser }
}

export function sessionDate (value) {
  if (value === null || value === undefined || value === '') return null
  const date = new Date(typeof value === 'number' && value < 1e12 ? value * 1000 : value)
  return Number.isFinite(date.getTime()) ? date : null
}

export function relativeActivity (value, now = Date.now()) {
  const date = sessionDate(value)
  if (!date) return 'Activity unknown'
  const seconds = Math.max(0, (now - date.getTime()) / 1000)
  if (seconds < 60) return 'Active just now'
  const [amount, unit] = seconds < 3600 ? [Math.floor(seconds / 60), 'minute']
    : seconds < 86400 ? [Math.floor(seconds / 3600), 'hour']
      : [Math.floor(seconds / 86400), 'day']
  return `Active ${amount} ${unit}${amount === 1 ? '' : 's'} ago`
}

export function accountSubview (hash) {
  return { '#account-profile': 'profile', '#account-password': 'password', '#account-sessions': 'sessions' }[hash] || 'profile'
}
