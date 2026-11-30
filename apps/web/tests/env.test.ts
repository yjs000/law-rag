import assert from 'node:assert/strict'
import test from 'node:test'
import { parsePublicEnv } from '../src/config/env.ts'

test('only development gets a localhost fallback', () => {
  assert.equal(parsePublicEnv({}, true).apiBaseUrl, 'http://localhost:8000')
  assert.equal(parsePublicEnv({}).apiBaseUrl, undefined)
})

test('normalizes HTTP URLs without exposing unrelated environment values', () => {
  const env = parsePublicEnv({
    VITE_API_BASE_URL: ' https://api.example.com/ ',
    NVIDIA_API_KEY: 'private-test-value',
  })
  assert.equal(env.apiBaseUrl, 'https://api.example.com')
  assert.ok(!JSON.stringify(env).includes('private-test-value'))
})

test('rejects invalid URLs and credentials without echoing the value', () => {
  for (const value of [
    'javascript:alert(1)',
    'not-a-url',
    'https://user:private-test-value@api.example.com',
  ]) {
    assert.throws(
      () => parsePublicEnv({ VITE_API_BASE_URL: value }),
      (error: unknown) => {
        assert.ok(error instanceof Error)
        assert.ok(!error.message.includes('private-test-value'))
        return true
      },
    )
  }
})

test('requires Supabase URL and public key together', () => {
  assert.throws(() =>
    parsePublicEnv({ VITE_SUPABASE_URL: 'https://example.supabase.co' }),
  )
  assert.throws(() =>
    parsePublicEnv({ VITE_SUPABASE_PUBLISHABLE_KEY: 'sb_publishable_test' }),
  )
})

test('accepts publishable and legacy anon keys and rejects service keys', () => {
  const url = 'https://example.supabase.co'
  const token = (role: string) =>
    `header.${Buffer.from(JSON.stringify({ role })).toString('base64url')}.signature`
  for (const key of ['sb_publishable_test', token('anon')]) {
    assert.equal(
      parsePublicEnv({
        VITE_SUPABASE_URL: url,
        VITE_SUPABASE_PUBLISHABLE_KEY: key,
      }).supabasePublishableKey,
      key,
    )
  }
  for (const key of ['sb_secret_private-test-value', token('service_role')]) {
    assert.throws(
      () =>
        parsePublicEnv({
          VITE_SUPABASE_URL: url,
          VITE_SUPABASE_PUBLISHABLE_KEY: key,
        }),
      /공개 키/,
    )
  }
})
