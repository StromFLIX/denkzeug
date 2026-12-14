import assert from 'node:assert/strict'
import crypto from 'node:crypto'
import test from 'node:test'
import {
  extractAgeSecretKey,
  formatShortKey,
  generateAgeKeypair,
  isValidAgeRecipient,
  x25519PublicFromSecret
} from './age-keygen.js'

test('x25519 matches RFC 7748 test vector and OpenSSL', () => {
  const alicePriv = Uint8Array.from(
    Buffer.from('77076d0a7318a57d3c16c17251b26645df4c2f87ebc0992ab177fba51db92c2a', 'hex')
  )
  assert.equal(
    Buffer.from(x25519PublicFromSecret(alicePriv)).toString('hex'),
    '8520f0098930a754748b7ddcb43ef75a0dbf3a0d26381af4eba4a98eaa9b4e6a'
  )

  for (let i = 0; i < 5; i++) {
    const raw = crypto.randomBytes(32)
    const pkcs8 = Buffer.concat([Buffer.from('302e020100300506032b656e04220420', 'hex'), raw])
    const priv = crypto.createPrivateKey({ key: pkcs8, format: 'der', type: 'pkcs8' })
    const expectedPub = crypto.createPublicKey(priv).export({ format: 'der', type: 'spki' }).subarray(-32).toString('hex')
    assert.equal(Buffer.from(x25519PublicFromSecret(new Uint8Array(raw))).toString('hex'), expectedPub)
  }
})

test('generateAgeKeypair produces valid native age recipient and secret key file', () => {
  const kp = generateAgeKeypair()
  assert.equal(isValidAgeRecipient(kp.publicKey), true)
  assert.equal(isValidAgeRecipient(kp.secretKey), false)
  assert.equal(extractAgeSecretKey(kp.keyFileText), kp.secretKey)
  assert.equal(extractAgeSecretKey(kp.secretKey), kp.secretKey)
  assert.equal(extractAgeSecretKey('not a key'), '')
  assert.match(formatShortKey(kp.publicKey), /^age1.{6}….{6}$/)
})
