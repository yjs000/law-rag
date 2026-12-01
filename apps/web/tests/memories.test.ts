import assert from 'node:assert/strict'
import test from 'node:test'
import { listMemories, readMemorySource } from '../src/api/memories.ts'
import { ApiError } from '../src/api/http.ts'
const base = 'http://test'
const id = '10000000-0000-4000-8000-000000000001'
const access = { ownerId: id, conversationId: id, credential: 'A'.repeat(43) }
const memory = {
  memory_id: id,
  conversation_id: id,
  fact_key: 'region',
  version: 1,
  supersedes_version: null,
  kind: 'unconfirmed_information' as const,
  status: 'unconfirmed' as const,
  value: '부산🌞',
  source: {
    message_id: id,
    role: 'user' as const,
    path: ['question'],
    start: 1,
    end: 4,
    quote: '부산🌞',
  },
  confirmed_by_message_id: null,
  created_at: '2026-12-01T12:00:00Z',
}
test('memory original validates Unicode positions and rejects substituted versions, quotes and conversations', async (context) => {
  let data: unknown = {
    memory_id: id,
    version: 1,
    source: memory.source,
    original_text: '앞부산🌞뒤',
  }
  let calls = 0
  context.mock.method(
    globalThis,
    'fetch',
    async (_url: unknown, init?: RequestInit) => {
      calls++
      assert.equal(init?.method ?? 'GET', 'GET')
      return Response.json(data)
    },
  )
  assert.equal(await readMemorySource(base, access, memory), '앞부산🌞뒤')
  for (const wrong of [
    { version: 2 },
    { original_text: '앞서울🌞뒤' },
    { source: { ...memory.source, start: 0, end: 3 } },
  ]) {
    data = {
      memory_id: id,
      version: 1,
      source: memory.source,
      original_text: '앞부산🌞뒤',
      ...wrong,
    }
    await assert.rejects(
      readMemorySource(base, access, memory),
      (error) => error instanceof ApiError && error.code === 'invalid_response',
    )
  }
  data = {
    items: [
      { ...memory, conversation_id: '20000000-0000-4000-8000-000000000001' },
    ],
    next_after_memory_id: null,
  }
  await assert.rejects(
    listMemories(base, access, null),
    (error) => error instanceof ApiError && error.code === 'invalid_response',
  )
  assert.equal(calls, 5)
})
