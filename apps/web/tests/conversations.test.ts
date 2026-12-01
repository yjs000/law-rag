import assert from 'node:assert/strict'
import test from 'node:test'
import type { TestContext } from 'node:test'
import {
  createConversation,
  currentOwner,
  issueOwner,
  readConversation,
} from '../src/api/conversations.ts'
import {
  ensureCredential,
  readDraft,
  writeDraft,
} from '../src/api/conversation-session.ts'
import {
  acknowledgeSubmission,
  reconcileSubmission,
  submissionKey,
} from '../src/api/submission-ledger.ts'
import { ApiError } from '../src/api/http.ts'
import { validateQuestion } from '../src/api/questions.ts'
import { streamQuestion } from '../src/api/question-stream.ts'

const base = 'http://test'
const ownerId = '20000000-0000-4000-8000-000000000001'
const conversationId = '10000000-0000-4000-8000-000000000001'
const credential = 'A'.repeat(43)
const access = { ownerId, conversationId, credential }
const time = '2026-12-01T12:00:00Z'
function storage() {
  const values = new Map<string, string>()
  return {
    values,
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => {
      values.set(key, value)
    },
    removeItem: (key: string) => values.delete(key),
  }
}
function browser(context: TestContext) {
  const local = storage(),
    session = storage()
  for (const [name, value] of [
    ['localStorage', local],
    ['sessionStorage', session],
  ] as const) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, name)
    Object.defineProperty(globalThis, name, { value, configurable: true })
    context.after(() => {
      if (previous) Object.defineProperty(globalThis, name, previous)
      else Reflect.deleteProperty(globalThis, name)
    })
  }
  const previous = Object.getOwnPropertyDescriptor(navigator, 'locks')
  let tail = Promise.resolve()
  Object.defineProperty(navigator, 'locks', {
    configurable: true,
    value: {
      request: (_key: string, _options: unknown, fn: () => Promise<string>) => {
        const current = tail.then(fn)
        tail = current.then(
          () => {},
          () => {},
        )
        return current
      },
    },
  })
  context.after(() => {
    if (previous) Object.defineProperty(navigator, 'locks', previous)
    else Reflect.deleteProperty(navigator, 'locks')
  })
  return { local, session }
}

test('owner issuance is explicit, scoped requests use bearer only, and reads never submit a model', async (context) => {
  const calls: { url: string; init: RequestInit | undefined }[] = []
  context.mock.method(
    globalThis,
    'fetch',
    async (url: unknown, init?: RequestInit) => {
      calls.push({ url: String(url), init })
      if (String(url).endsWith('/anonymous-owners'))
        return Response.json({ credential }, { status: 201 })
      if (String(url).endsWith('/anonymous-owners/current'))
        return Response.json({ owner_id: ownerId })
      if (init?.method === 'POST')
        return Response.json(
          { conversation_id: conversationId, created_at: time },
          { status: 201 },
        )
      return Response.json({
        conversation_id: conversationId,
        created_at: time,
        messages: [],
        next_cursor: null,
      })
    },
  )
  assert.equal(await issueOwner(base), credential)
  assert.equal(await currentOwner(base, credential), ownerId)
  assert.equal(
    (await createConversation(base, credential)).conversation_id,
    conversationId,
  )
  assert.deepEqual(
    (await readConversation(base, credential, conversationId, null)).messages,
    [],
  )
  assert.equal(new Headers(calls[0]!.init?.headers).get('Authorization'), null)
  for (const call of calls.slice(1)) {
    assert.equal(
      new Headers(call.init?.headers).get('Authorization'),
      `Bearer ${credential}`,
    )
    assert.ok(!call.url.includes(credential))
    assert.equal(call.init?.credentials, 'omit')
  }
  assert.ok(calls.every((call) => !call.url.includes('/questions')))
})

test('wrong conversation or intermediate draft is rejected without exposing raw records', async (context) => {
  let data: unknown = {
    conversation_id: ownerId,
    created_at: time,
    messages: [],
    next_cursor: null,
  }
  context.mock.method(globalThis, 'fetch', async () => Response.json(data))
  await assert.rejects(
    readConversation(base, credential, conversationId, null),
    (error) => error instanceof ApiError && error.code === 'invalid_response',
  )
  data = {
    conversation_id: conversationId,
    created_at: time,
    next_cursor: null,
    messages: [
      {
        message_id: ownerId,
        ordinal: 1,
        created_at: time,
        role: 'assistant',
        execution: null,
        payload: {
          request_id: ownerId,
          sequence: 1,
          event: 'progress',
          phase: 'generating',
        },
      },
    ],
  }
  await assert.rejects(
    readConversation(base, credential, conversationId, null),
    (error) => error instanceof ApiError && error.code === 'invalid_response',
  )
})

test('browser lock shares one issuance and failed persistence reuses the pending credential', async (context) => {
  const { local } = browser(context)
  let calls = 0
  context.mock.method(globalThis, 'fetch', async () => {
    calls++
    return Response.json({ credential }, { status: 201 })
  })
  const [a, b] = await Promise.all([
    ensureCredential(base, { current: null }),
    ensureCredential(base, { current: null }),
  ])
  assert.equal(a, b)
  assert.equal(calls, 1)
  local.values.clear()
  const set = local.setItem
  local.setItem = (key, value) => {
    if (!key.includes(':probe:')) throw new Error('quota')
    set(key, value)
  }
  const pending = { current: null as string | null }
  await assert.rejects(
    ensureCredential(base, pending),
    (error) => error instanceof ApiError && error.code === 'browser_storage',
  )
  assert.equal(pending.current, credential)
  local.setItem = set
  assert.equal(await ensureCredential(base, pending), credential)
  assert.equal(calls, 2)
})

test('drafts preserve invalid long input and stay scoped to the owner and conversation', (context) => {
  browser(context)
  const fields = {
    question: '😀'.repeat(4001),
    purpose: 'unknown',
    region: ' 원문 ',
    as_of: 'invalid',
    event_date: '',
  }
  writeDraft(base, ownerId, conversationId, fields)
  assert.deepEqual(readDraft(base, ownerId, conversationId), fields)
  assert.equal(readDraft(base, conversationId, ownerId).question, '')
})

test('uncertain submission keeps one key until a verified terminal or matching stored run', async (context) => {
  const { local } = browser(context)
  const request = validateQuestion({
    question: '원래 질문🌞',
    purpose: '',
    region: '',
    as_of: '',
    event_date: '',
  }).request!
  const key = await submissionKey(access, base, request)
  assert.equal(await submissionKey(access, base, request), key)
  await assert.rejects(
    submissionKey(access, base, { ...request, question: '다른 질문' }),
    (error) =>
      error instanceof ApiError && error.code === 'request_in_progress',
  )
  await acknowledgeSubmission(access, base, key, ownerId, false)
  await reconcileSubmission(access, base, [
    { request_id: conversationId, state: 'completed' },
  ])
  assert.equal(await submissionKey(access, base, request), key)
  await reconcileSubmission(access, base, [
    { request_id: ownerId, state: 'completed' },
  ])
  const next = await submissionKey(access, base, request)
  assert.notEqual(next, key)
  await acknowledgeSubmission(access, base, key, ownerId, true) // Late old response cannot acknowledge the new key.
  assert.equal(await submissionKey(access, base, request), next)
  await acknowledgeSubmission(access, base, next, ownerId, true)
  assert.ok(
    [...local.values.values()].every((raw) => !raw.includes(request.question)),
  )
})

test('saved conversation SSE keeps credentials and key out of the original question body', async (context) => {
  const request = validateQuestion({
    question: '같은 질문',
    purpose: '',
    region: '',
    as_of: '',
    event_date: '',
  }).request!
  const event = {
    request_id: ownerId,
    sequence: 1,
    event: 'completed',
    answer: {
      request_id: ownerId,
      as_of: '2026-12-01',
      status: 'needs_clarification',
      questions: ['설치 지역을 알려주세요.'],
    },
  }
  let calls = 0
  context.mock.method(
    globalThis,
    'fetch',
    async (url: unknown, init?: RequestInit) => {
      calls++
      assert.equal(
        new URL(String(url)).searchParams.get('conversation_id'),
        conversationId,
      )
      assert.ok(!String(url).includes(credential))
      const headers = new Headers(init?.headers)
      assert.equal(headers.get('Authorization'), `Bearer ${credential}`)
      assert.equal(headers.get('Idempotency-Key'), conversationId)
      assert.deepEqual(JSON.parse(String(init?.body)), request)
      return new Response(
        `id: ${ownerId}:1\nevent: completed\ndata: ${JSON.stringify(event)}\n\n`,
        {
          headers: {
            'Content-Type': 'text/event-stream',
            'X-Request-ID': ownerId,
          },
        },
      )
    },
  )
  const response = await streamQuestion(base, request, {
    conversation: access,
    idempotencyKey: conversationId,
  })
  assert.equal(response.event, 'completed')
  assert.equal(calls, 1)
})

test('concurrent tabs share a pending key and stored recovery verifies its original body', async (context) => {
  const { local } = browser(context)
  const request = {
    question: '보존할 원문',
    as_of: null,
    event_date: null,
    purpose: null,
    region: null,
  }
  const [a, b] = await Promise.all([
    submissionKey(access, base, request),
    submissionKey(access, base, request),
  ])
  assert.equal(a, b)
  const { acceptStoredSubmission, parseLedgerSnapshot, ledgerSnapshot } =
    await import('../src/api/submission-ledger.ts')
  const status = {
    request_id: ownerId,
    state: 'running' as const,
    started_at: time,
    finished_at: null,
    user_message_id: ownerId,
    question: request,
    terminal_event: null,
  }
  await assert.rejects(
    acceptStoredSubmission(access, base, a, {
      ...status,
      question: { ...request, question: '다른 기록' },
    }),
    (error) => error instanceof ApiError && error.code === 'invalid_response',
  )
  assert.equal(
    parseLedgerSnapshot(ledgerSnapshot(access, base))?.request_id,
    null,
  )
  assert.equal(await acceptStoredSubmission(access, base, a, status), true)
  await acknowledgeSubmission(access, base, a, ownerId, true)
  assert.ok(
    [...local.values.values()].every(
      (value) => !value.includes(request.question),
    ),
  )
  const next = await submissionKey(access, base, request)
  assert.notEqual(next, a)
  assert.equal(await acceptStoredSubmission(access, base, a, status), false)
})

test('submission status rejects inconsistent terminal IDs and performs GET only', async (context) => {
  const { readSubmission } = await import('../src/api/conversations.ts')
  const question = {
    question: '원문',
    as_of: null,
    event_date: null,
    purpose: null,
    region: null,
  }
  const status = {
    request_id: ownerId,
    state: 'completed',
    started_at: time,
    finished_at: time,
    user_message_id: ownerId,
    question,
    terminal_event: {
      request_id: conversationId,
      sequence: 2,
      event: 'completed',
      answer: {
        request_id: conversationId,
        as_of: '2026-12-01',
        status: 'needs_clarification',
        questions: ['설치 지역은 어디인가요?'],
      },
    },
  }
  context.mock.method(
    globalThis,
    'fetch',
    async (_url: unknown, init?: RequestInit) => {
      assert.equal(init?.method ?? 'GET', 'GET')
      return Response.json(status)
    },
  )
  await assert.rejects(
    readSubmission(base, access, ownerId),
    (error) => error instanceof ApiError && error.code === 'invalid_response',
  )
})
