import assert from 'node:assert/strict'
import test from 'node:test'
import { checkDatabase, checkHealth } from '../src/api/health.ts'

test('accepts the health contract', async (context) => {
  const fetch = context.mock.method(globalThis, 'fetch', async () =>
    Response.json({ status: 'ok' }),
  )
  await checkHealth('http://localhost:8000')
  assert.equal(fetch.mock.calls[0].arguments[0], 'http://localhost:8000/health')
})

test('rejects HTTP failures and invalid response contracts', async (context) => {
  const fetch = context.mock.method(
    globalThis,
    'fetch',
    async () => new Response(null, { status: 503 }),
  )
  await assert.rejects(
    checkHealth('http://localhost:8000'),
    /응답을 확인하지 못했습니다/,
  )
  fetch.mock.mockImplementation(async () =>
    Response.json({ status: 'unexpected' }),
  )
  await assert.rejects(
    checkHealth('http://localhost:8000'),
    /응답을 확인하지 못했습니다/,
  )
})

test('propagates cancellation to fetch', async (context) => {
  const controller = new AbortController()
  controller.abort()
  context.mock.method(
    globalThis,
    'fetch',
    async (_input: unknown, init?: RequestInit) => {
      init?.signal?.throwIfAborted()
      return Response.json({ status: 'ok' })
    },
  )
  await assert.rejects(
    checkHealth('http://localhost:8000', controller.signal),
    { name: 'AbortError' },
  )
})

test('distinguishes database ready and unavailable responses', async (context) => {
  const fetch = context.mock.method(globalThis, 'fetch', async () =>
    Response.json({ status: 'ready', database: 'ok' }),
  )
  assert.equal(await checkDatabase('http://localhost:8000'), true)
  fetch.mock.mockImplementation(async () =>
    Response.json(
      { status: 'unavailable', database: 'unavailable' },
      { status: 503 },
    ),
  )
  assert.equal(await checkDatabase('http://localhost:8000'), false)
  fetch.mock.mockImplementation(async () =>
    Response.json({ status: 'ready', database: 'ok' }, { status: 503 }),
  )
  await assert.rejects(
    checkDatabase('http://localhost:8000'),
    /응답을 확인하지 못했습니다/,
  )
})
