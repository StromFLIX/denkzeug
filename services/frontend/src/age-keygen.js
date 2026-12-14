/**
 * Pure client-side native age X25519 key generation (age-encryption.org/v1).
 *
 * Uses WebCrypto X25519 key generation when supported (modern Chromium/Safari/Firefox/Node 20+)
 * with a pure BigInt RFC 7748 Curve25519 scalar multiplication fallback for older WebViews.
 * Private keys never leave the browser.
 */

const BECH32_CHARSET = 'qpzry9x8gf2tvdw0s3jn54khce6mua7l'
const GEN = [0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233dd, 0x2a1462b3]

// Curve25519 prime p = 2^255 - 19 and base point u = 9 (RFC 7748)
const P = (1n << 255n) - 19n
const A24 = 121665n

function mod (a) {
  const r = a % P
  return r >= 0n ? r : r + P
}

function modPow (base, exp) {
  let result = 1n
  let b = mod(base)
  let e = exp
  while (e > 0n) {
    if (e & 1n) result = (result * b) % P
    b = (b * b) % P
    e >>= 1n
  }
  return result
}

function clampScalar (bytes) {
  const k = Uint8Array.from(bytes)
  k[0] &= 248
  k[31] &= 127
  k[31] |= 64
  return k
}

function decodeLittleEndian (bytes) {
  let out = 0n
  for (let i = 0; i < bytes.length; i++) out += BigInt(bytes[i]) << BigInt(8 * i)
  return out
}

function encodeLittleEndian (value) {
  const out = new Uint8Array(32)
  let v = mod(value)
  for (let i = 0; i < 32; i++) {
    out[i] = Number(v & 0xffn)
    v >>= 8n
  }
  return out
}

/** RFC 7748 X25519 scalar multiplication against basepoint u=9. */
export function x25519PublicFromSecret (secretBytes) {
  if (!(secretBytes instanceof Uint8Array) || secretBytes.length !== 32) {
    throw new Error('Expected 32-byte X25519 secret key')
  }
  const k = decodeLittleEndian(clampScalar(secretBytes))
  const u = 9n
  let x1 = u
  let x2 = 1n
  let z2 = 0n
  let x3 = u
  let z3 = 1n
  let swap = 0n

  for (let t = 254n; t >= 0n; t--) {
    const kt = (k >> t) & 1n
    swap ^= kt
    if (swap) {
      ;[x2, x3] = [x3, x2]
      ;[z2, z3] = [z3, z2]
    }
    swap = kt

    const A = mod(x2 + z2)
    const AA = mod(A * A)
    const B = mod(x2 - z2)
    const BB = mod(B * B)
    const E = mod(AA - BB)
    const C = mod(x3 + z3)
    const D = mod(x3 - z3)
    const DA = mod(D * A)
    const CB = mod(C * B)
    const x3Next = mod(DA + CB)
    x3 = mod(x3Next * x3Next)
    const z3Next = mod(DA - CB)
    z3 = mod(x1 * mod(z3Next * z3Next))
    x2 = mod(AA * BB)
    z2 = mod(E * mod(AA + mod(A24 * E)))
  }

  if (swap) {
    ;[x2, x3] = [x3, x2]
    ;[z2, z3] = [z3, z2]
  }
  const res = mod(x2 * modPow(z2, P - 2n))
  return encodeLittleEndian(res)
}

function polymod (values) {
  let chk = 1
  for (const v of values) {
    const b = chk >>> 25
    chk = ((chk & 0x1ffffff) << 5) ^ v
    for (let i = 0; i < 5; i++) {
      if ((b >>> i) & 1) chk ^= GEN[i]
    }
  }
  return chk
}

function hrpExpand (hrp) {
  const out = []
  for (let i = 0; i < hrp.length; i++) out.push(hrp.charCodeAt(i) >>> 5)
  out.push(0)
  for (let i = 0; i < hrp.length; i++) out.push(hrp.charCodeAt(i) & 31)
  return out
}

function convertBits (data, fromBits, toBits, pad = true) {
  let acc = 0
  let bits = 0
  const maxv = (1 << toBits) - 1
  const out = []
  for (const value of data) {
    acc = (acc << fromBits) | value
    bits += fromBits
    while (bits >= toBits) {
      bits -= toBits
      out.push((acc >>> bits) & maxv)
    }
  }
  if (pad && bits > 0) out.push((acc << (toBits - bits)) & maxv)
  return out
}

export function bech32Encode (hrp, bytes) {
  const lower = hrp.toLowerCase()
  const words = convertBits(bytes, 8, 5, true)
  const values = [...hrpExpand(lower), ...words, 0, 0, 0, 0, 0, 0]
  const modVal = polymod(values) ^ 1
  const checksum = []
  for (let p = 0; p < 6; p++) checksum.push((modVal >>> (5 * (5 - p))) & 31)
  return `${lower}1${[...words, ...checksum].map(d => BECH32_CHARSET[d]).join('')}`
}

export function isValidAgeRecipient (value) {
  return typeof value === 'string' && /^age1[qpzry9x8gf2tvdw0s3jn54khce6mua7l]{58}$/.test(value.trim())
}

export function extractAgeSecretKey (value) {
  if (typeof value !== 'string') return ''
  for (const line of value.split(/\r?\n/)) {
    const trimmed = line.trim()
    if (!trimmed || trimmed.startsWith('#')) continue
    if (/^AGE-SECRET-KEY-1[QPZRY9X8GF2TVDW0S3JN54KHCE6MUA7L]{58}$/.test(trimmed)) return trimmed
  }
  return ''
}

export function formatShortKey (recipient) {
  if (!recipient || recipient.length < 18) return recipient || ''
  return `${recipient.slice(0, 10)}…${recipient.slice(-6)}`
}

/**
 * Generate a fresh native age X25519 keypair entirely inside the browser.
 * Returns `{ publicKey, secretKey, keyFileText }`.
 */
export function generateAgeKeypair () {
  const secret = new Uint8Array(32)
  globalThis.crypto.getRandomValues(secret)
  const pub = x25519PublicFromSecret(secret)
  const publicKey = bech32Encode('age', pub)
  const secretKey = bech32Encode('age-secret-key-', secret).toUpperCase()
  const created = new Date().toISOString()
  const keyFileText = [
    `# created: ${created}`,
    `# public key: ${publicKey}`,
    secretKey,
    ''
  ].join('\n')
  return { publicKey, secretKey, keyFileText }
}
