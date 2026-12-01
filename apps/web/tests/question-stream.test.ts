import assert from 'node:assert/strict'
import test from 'node:test'
import { streamQuestion } from '../src/api/question-stream.ts'
import { ApiError } from '../src/api/http.ts'
import type { Progress } from '../src/api/events.ts'

const id = '00000000-0000-4000-8000-000000000001'
const question = {
  question: '  원래 질문😀  ',
  as_of: null,
  event_date: null,
  purpose: null,
  region: null,
}
const progress = (sequence = 1, phase = 'accepted') => ({
  request_id: id,
  sequence,
  event: 'progress',
  phase,
})
const done = (sequence = 2) => ({
  request_id: id,
  sequence,
  event: 'completed',
  answer: {
    request_id: id,
    as_of: '2026-12-01',
    status: 'needs_clarification',
    questions: ['사건 날짜를 알려 주세요.😀'],
  },
})
function wire(
  value:
    | ReturnType<typeof progress>
    | ReturnType<typeof done>
    | Record<string, unknown>,
  eol = '\n',
) {
  return [
    `id: ${value.request_id}:${value.sequence}`,
    `event: ${value.event}`,
    ...JSON.stringify(value, null, 2)
      .split('\n')
      .map((line) => `data: ${line}`),
    '',
    '',
  ].join(eol)
}
function response(text: string, split = false) {
  let cancelled = false
  const bytes = new TextEncoder().encode(text)
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      if (split)
        for (const byte of bytes) controller.enqueue(new Uint8Array([byte]))
      else controller.enqueue(bytes)
      // No EOF: a final event must close the transport without waiting forever.
    },
    cancel() {
      cancelled = true
    },
  })
  return {
    response: new Response(body, {
      headers: {
        'Content-Type': 'text/event-stream; charset=utf-8',
        'X-Request-ID': id,
      },
    }),
    cancelled: () => cancelled,
  }
}

test('handles split UTF8, CRLF, multiline JSON and heartbeat comments in one POST', async (context) => {
  const fixture = response(
    '\uFEFF: keepalive\r\n\r\n' +
      wire(progress(), '\r\n') +
      wire(done(), '\r\n'),
    true,
  )
  const seen: Progress[] = []
  let calls = 0
  context.mock.method(
    globalThis,
    'fetch',
    async (_url: string, init: RequestInit) => {
      calls++
      assert.equal(init.method, 'POST')
      assert.equal(init.credentials, 'omit')
      assert.equal(init.redirect, 'error')
      assert.deepEqual(JSON.parse(String(init.body)), question)
      assert.ok(!Object.hasOwn(init.headers ?? {}, 'Last-Event-ID'))
      return fixture.response
    },
  )
  const terminal = await streamQuestion('http://test', question, {
    onProgress: (event) => seen.push(event),
  })
  assert.equal(terminal.event, 'completed')
  assert.deepEqual(
    seen.map((event) => event.phase),
    ['accepted'],
  )
  assert.equal(calls, 1)
  assert.ok(fixture.cancelled())
})

for (const change of [
  'request',
  'sequence',
  'wire-id',
  'wire-name',
  'phase',
  'draft',
  'answer-id',
  'unknown-field',
] as const) {
  test(`rejects ${change} protocol mismatch without a retry or answer`, async (context) => {
    const value: Record<string, unknown> =
      change === 'answer-id' ? done(1) : progress()
    if (change === 'request')
      value.request_id = '00000000-0000-4000-8000-000000000002'
    if (change === 'sequence') value.sequence = 2
    if (change === 'phase') value.phase = 'unrecognized'
    if (change === 'draft') value.claims = ['private draft']
    if (change === 'answer-id')
      value.answer = {
        ...done().answer,
        request_id: '00000000-0000-4000-8000-000000000002',
      }
    if (change === 'unknown-field') value.raw_provider = 'private diagnostic'
    let text = wire(value)
    if (change === 'wire-id') text = text.replace(`id: ${id}:1`, 'id: other')
    if (change === 'wire-name')
      text = text.replace('event: progress', 'event: completed')
    const fixture = response(text)
    let calls = 0
    context.mock.method(globalThis, 'fetch', async () => {
      calls++
      return fixture.response
    })
    await assert.rejects(
      streamQuestion('http://test', question),
      (error) =>
        error instanceof ApiError &&
        error.code === 'invalid_response' &&
        !error.message.includes('private'),
    )
    assert.equal(calls, 1)
    assert.ok(fixture.cancelled())
  })
}

test('phase reversal is rejected but first terminal ignores late events', async (context) => {
  const backwards = response(
    wire(progress(1, 'generating')) + wire(progress(2, 'retrieving')),
  )
  const fetch = context.mock.method(
    globalThis,
    'fetch',
    async () => backwards.response,
  )
  await assert.rejects(
    streamQuestion('http://test', question),
    (error) => error instanceof ApiError && error.code === 'invalid_response',
  )
  const terminal = response(
    wire(done(1)) + wire(progress(2, 'accepted')) + wire(done(3)),
  )
  fetch.mock.mockImplementation(async () => terminal.response)
  assert.equal((await streamQuestion('http://test', question)).sequence, 1)
})

test('EOF without a terminal is never promoted to completed', async (context) => {
  context.mock.method(
    globalThis,
    'fetch',
    async () =>
      new Response(wire(progress()), {
        headers: { 'Content-Type': 'text/event-stream', 'X-Request-ID': id },
      }),
  )
  await assert.rejects(
    streamQuestion('http://test', question),
    (error) => error instanceof ApiError && error.code === 'invalid_response',
  )
})

test('429 after headers is a failed terminal with its retry delay', async (context) => {
  const fixture = response(
    wire({
      request_id: id,
      sequence: 1,
      event: 'failed',
      code: 'rate_limited',
      retryable: true,
      retry_after_seconds: 60,
    }),
  )
  context.mock.method(globalThis, 'fetch', async () => fixture.response)
  const terminal = await streamQuestion('http://test', question)
  assert.equal(terminal.event, 'failed')
  if (terminal.event === 'failed')
    assert.equal(terminal.retry_after_seconds, 60)
})

test('pre-stream disabled response is a fixed failure, never a second AI request', async (context) => {
  let calls = 0
  context.mock.method(globalThis, 'fetch', async () => {
    calls++
    return Response.json(
      {
        request_id: id,
        code: 'ai_disabled',
        message: 'private server diagnostic',
        retryable: false,
      },
      { status: 503 },
    )
  })
  await assert.rejects(
    streamQuestion('http://test', question),
    (error) =>
      error instanceof ApiError &&
      error.code === 'ai_disabled' &&
      !error.retryable &&
      !error.message.includes('private'),
  )
  assert.equal(calls, 1)
})

test('transport closes on timeout or user cancellation', async (context) => {
  let closed = 0
  context.mock.method(
    globalThis,
    'fetch',
    async (_url: string, init: RequestInit) => {
      const body = new ReadableStream<Uint8Array>({
        start(controller) {
          init.signal?.addEventListener(
            'abort',
            () => {
              controller.error(init.signal?.reason)
              closed++
            },
            { once: true },
          )
        },
      })
      return new Response(body, {
        headers: { 'Content-Type': 'text/event-stream', 'X-Request-ID': id },
      })
    },
  )
  await assert.rejects(
    streamQuestion('http://test', question, { timeoutMs: 10 }),
    (error) => error instanceof ApiError && error.code === 'timeout',
  )
  const controller = new AbortController()
  const pending = streamQuestion('http://test', question, {
    signal: controller.signal,
  })
  controller.abort()
  await assert.rejects(pending, { name: 'AbortError' })
  assert.equal(closed, 2)
})

test('body budget prevents unbounded stream buffering', async (context) => {
  const fixture = response('data: ' + 'x'.repeat(2 * 1024 * 1024))
  context.mock.method(globalThis, 'fetch', async () => fixture.response)
  await assert.rejects(
    streamQuestion('http://test', question),
    (error) => error instanceof ApiError && error.code === 'invalid_response',
  )
  assert.ok(fixture.cancelled())
})

test('accepts five-minute requests but rejects unbounded waits before fetch', async (context) => {
  let calls = 0
  context.mock.method(globalThis, 'fetch', async () => {
    calls++
    return response(wire(progress()) + wire(done())).response
  })
  assert.equal(
    (await streamQuestion('http://test', question, { timeoutMs: 300_000 }))
      .event,
    'completed',
  )
  await assert.rejects(
    streamQuestion('http://test', question, { timeoutMs: 300_001 }),
    (error) => error instanceof ApiError && error.code === 'invalid_request',
  )
  assert.equal(calls, 1)
})
