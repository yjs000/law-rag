import assert from 'node:assert/strict'
import test from 'node:test'
import { ApiError, fetchApiJson } from '../src/api/http.ts'

const id = '00000000-0000-4000-8000-000000000001'

test('accepts only validated metadata from a provider failure', async (context) => {
  context.mock.method(globalThis, 'fetch', async () =>
    Response.json(
      {
        request_id: id,
        code: 'rate_limited',
        retryable: true,
        retry_after_seconds: 60,
        message: 'untrusted-secret',
      },
      { status: 429 },
    ),
  )
  await assert.rejects(
    fetchApiJson('http://test/questions', { timeoutMs: 1000 }),
    (error) => {
      assert.ok(error instanceof ApiError)
      assert.equal(error.code, 'rate_limited')
      assert.equal(error.retryAfterSeconds, 60)
      assert.equal(error.requestId, id)
      assert.equal(error.retryable, true)
      assert.ok(!error.message.includes('untrusted-secret'))
      return true
    },
  )
})

test('platform text 429 preserves only safe Retry-After and request ID', async (context) => {
  context.mock.method(
    globalThis,
    'fetch',
    async () =>
      new Response('private detail', {
        status: 429,
        headers: { 'Retry-After': '3', 'X-Request-ID': id },
      }),
  )
  await assert.rejects(
    fetchApiJson('http://test', { timeoutMs: 1000 }),
    (error) => {
      assert.ok(error instanceof ApiError)
      assert.equal(error.code, 'rate_limited')
      assert.equal(error.retryAfterSeconds, 3)
      assert.ok(!error.message.includes('private detail'))
      return true
    },
  )
})

test('platform 413 never truncates or reflects the original input', async (context) => {
  context.mock.method(
    globalThis,
    'fetch',
    async () => new Response('private input', { status: 413 }),
  )
  await assert.rejects(
    fetchApiJson('http://test', { timeoutMs: 1000 }),
    (error) => {
      assert.ok(error instanceof ApiError)
      assert.equal(error.code, 'invalid_request')
      assert.equal(error.retryable, false)
      return true
    },
  )
})

test('access denied is not automatically retried', async (context) => {
  let calls = 0
  context.mock.method(globalThis, 'fetch', async () => {
    calls++
    return Response.json(
      {
        request_id: id,
        code: 'provider_access_denied',
        retryable: false,
        message: 'hidden',
      },
      { status: 503 },
    )
  })
  await assert.rejects(
    fetchApiJson('http://test', { timeoutMs: 1000 }),
    (error) => error instanceof ApiError && !error.retryable,
  )
  assert.equal(calls, 1)
})

test('invalid JSON and network errors use fixed messages', async (context) => {
  const fetch = context.mock.method(
    globalThis,
    'fetch',
    async () => new Response('<private body>'),
  )
  await assert.rejects(
    fetchApiJson('http://test', { timeoutMs: 1000 }),
    (error) => error instanceof ApiError && error.code === 'invalid_response',
  )
  fetch.mock.mockImplementation(async () => {
    throw new Error('private URL and token')
  })
  await assert.rejects(
    fetchApiJson('http://test', { timeoutMs: 1000 }),
    (error) =>
      error instanceof ApiError &&
      error.code === 'upstream_unavailable' &&
      !error.message.includes('private'),
  )
})

test('uses bounded requests without credentials, redirects or cache', async (context) => {
  const fetch = context.mock.method(
    globalThis,
    'fetch',
    async (_url: string, init: RequestInit) => {
      assert.equal(init.credentials, 'omit')
      assert.equal(init.redirect, 'error')
      assert.equal(init.cache, 'no-store')
      assert.ok(init.signal instanceof AbortSignal)
      return Response.json({ status: 'ok' })
    },
  )
  await fetchApiJson('http://test', { timeoutMs: 1000 })
  assert.equal(fetch.mock.calls.length, 1)
})

for (const code of ['state_conflict', 'request_in_progress'] as const) {
  test(`${code} keeps input and avoids automatic retry`, async (context) => {
    let calls = 0
    context.mock.method(globalThis, 'fetch', async () => {
      calls++
      return Response.json(
        {
          request_id: id,
          code,
          retryable: false,
          message: 'private record value',
        },
        { status: 409 },
      )
    })
    await assert.rejects(
      fetchApiJson('http://test/history', { timeoutMs: 1000 }),
      (error) => {
        assert.ok(error instanceof ApiError)
        assert.equal(error.code, code)
        assert.equal(error.retryable, false)
        assert.match(
          error.message,
          code === 'state_conflict' ? /최신 내용/ : /처리하고/,
        )
        assert.ok(!error.message.includes('private record value'))
        return true
      },
    )
    assert.equal(calls, 1)
  })
}
