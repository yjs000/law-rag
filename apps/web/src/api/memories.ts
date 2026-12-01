import { z } from 'zod'
import { uuid } from './answers.ts'
import type { ConversationAccess } from './conversations.ts'
import { ApiError, fetchApiJson } from './http.ts'
const version = z.number().int().positive().max(2147483647)
const source = z
  .strictObject({
    message_id: uuid,
    role: z.enum(['user', 'assistant']),
    path: z
      .array(
        z.union([z.string().min(1).max(128), z.number().int().nonnegative()]),
      )
      .min(1)
      .max(8),
    start: z.number().int().nonnegative(),
    end: z.number().int().positive(),
    quote: z
      .string()
      .min(1)
      .max(4000)
      .refine((value) => Array.from(value).length <= 2000),
  })
  .refine((s) => s.end - s.start === Array.from(s.quote).length)
const memory = z
  .strictObject({
    memory_id: uuid,
    conversation_id: uuid,
    fact_key: z.string().regex(/^[A-Za-z][A-Za-z0-9_]{0,63}$/),
    version,
    supersedes_version: version.nullable(),
    kind: z.enum([
      'unconfirmed_information',
      'model_inference',
      'confirmed_fact',
    ]),
    status: z.enum(['unconfirmed', 'confirmed', 'retracted']),
    value: z
      .string()
      .min(1)
      .max(4000)
      .refine((value) => Array.from(value).length <= 2000),
    source,
    confirmed_by_message_id: uuid.nullable(),
    created_at: z.iso.datetime({ offset: true }),
  })
  .refine(
    (m) =>
      m.supersedes_version === (m.version > 1 ? m.version - 1 : null) &&
      (m.status === 'unconfirmed'
        ? m.confirmed_by_message_id === null && m.kind !== 'confirmed_fact'
        : m.confirmed_by_message_id !== null) &&
      (m.status !== 'confirmed' || m.kind === 'confirmed_fact') &&
      (m.kind !== 'unconfirmed_information' || m.source.role === 'user') &&
      (m.kind !== 'model_inference' || m.source.role === 'assistant'),
  )
const page = z.strictObject({
  items: z.array(memory).max(50),
  next_after_memory_id: uuid.nullable(),
})
export type Memory = z.infer<typeof memory>
export type MemoryPage = z.infer<typeof page>
export type MemoryAction = 'confirm' | 'correct' | 'retract'
async function request<T>(
  base: string,
  access: ConversationAccess,
  suffix: string,
  schema: z.ZodType<T>,
  options: { signal?: AbortSignal; body?: unknown } = {},
) {
  if (!uuid.safeParse(access.conversationId).success)
    throw new ApiError('invalid_request')
  const { data } = await fetchApiJson(
    `${base}/conversations/${access.conversationId}/memories${suffix}`,
    {
      headers: {
        Authorization: `Bearer ${access.credential}`,
        ...(options.body ? { 'Content-Type': 'application/json' } : {}),
      },
      ...(options.body
        ? { method: 'POST', body: JSON.stringify(options.body) }
        : {}),
      signal: options.signal,
      timeoutMs: 10000,
    },
  )
  const parsed = schema.safeParse(data)
  if (!parsed.success) throw new ApiError('invalid_response')
  return parsed.data
}
export async function listMemories(
  base: string,
  access: ConversationAccess,
  after: string | null,
  signal?: AbortSignal,
) {
  const query = new URLSearchParams({ limit: '20' })
  if (after) query.set('after_memory_id', after)
  const result = await request(base, access, `?${query}`, page, { signal })
  if (
    result.items.some((m) => m.conversation_id !== access.conversationId) ||
    new Set(result.items.map((m) => m.memory_id)).size !==
      result.items.length ||
    (result.next_after_memory_id &&
      (result.next_after_memory_id === after ||
        result.next_after_memory_id !== result.items.at(-1)?.memory_id))
  )
    throw new ApiError('invalid_response')
  return result
}
export async function changeMemory(
  base: string,
  access: ConversationAccess,
  current: Memory,
  action: MemoryAction,
  value?: string,
) {
  const result = await request(
    base,
    access,
    `/${current.memory_id}/changes`,
    memory,
    {
      body: {
        expected_version: current.version,
        action,
        ...(action === 'correct' ? { value } : {}),
      },
    },
  )
  if (
    result.memory_id !== current.memory_id ||
    result.fact_key !== current.fact_key ||
    result.conversation_id !== access.conversationId ||
    result.version !== current.version + 1
  )
    throw new ApiError('invalid_response')
  return result
}
export async function readMemorySource(
  base: string,
  access: ConversationAccess,
  current: Memory,
  signal?: AbortSignal,
) {
  const schema = z.strictObject({
    memory_id: uuid,
    version,
    source,
    original_text: z.string(),
  })
  const result = await request(
    base,
    access,
    `/${current.memory_id}/source?version=${current.version}`,
    schema,
    { signal },
  )
  if (
    result.memory_id !== current.memory_id ||
    result.version !== current.version ||
    JSON.stringify(result.source) !== JSON.stringify(current.source) ||
    Array.from(result.original_text)
      .slice(current.source.start, current.source.end)
      .join('') !== current.source.quote
  )
    throw new ApiError('invalid_response')
  return result.original_text
}
