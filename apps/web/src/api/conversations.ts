import { z } from 'zod'
import { uuid } from './answers.ts'
import { eventSchema } from './events.ts'
import { ApiError, fetchApiJson } from './http.ts'
import { questionRequestSchema } from './questions.ts'

export const credentialSchema = z.string().regex(/^[A-Za-z0-9_-]{43}$/)
const timestamp = z.iso.datetime({ offset: true })
const position = z.number().int().positive().max(Number.MAX_SAFE_INTEGER)
const cursor = z.string().min(1).max(512).nullable()
export const conversationSchema = z.strictObject({
  conversation_id: uuid,
  created_at: timestamp,
})
const pageSchema = z
  .strictObject({
    items: z.array(conversationSchema).max(50),
    next_cursor: cursor,
  })
  .refine(
    (page) =>
      new Set(page.items.map((item) => item.conversation_id)).size ===
      page.items.length,
  )
const runSchema = z.strictObject({
  request_id: uuid,
  state: z.enum(['running', 'completed', 'failed', 'cancelled']),
  started_at: timestamp,
  finished_at: timestamp.nullable(),
})
const confirmation = z.strictObject({
  memory_confirmation: z.strictObject({
    memory_id: uuid,
    expected_version: position,
    action: z.enum(['confirm', 'correct', 'retract']),
    value: z.string().min(1),
  }),
})
const terminal = eventSchema.transform((value, context) => {
  if (value.event === 'progress') {
    context.addIssue({
      code: 'custom',
      message: 'Only terminal records are public',
    })
    return z.NEVER
  }
  return value
})
const common = {
  message_id: uuid,
  ordinal: position,
  created_at: timestamp,
  execution: runSchema.nullable(),
}
const message = z.discriminatedUnion('role', [
  z.strictObject({
    ...common,
    role: z.literal('user'),
    payload: z.union([questionRequestSchema, confirmation]),
  }),
  z.strictObject({
    ...common,
    role: z.literal('assistant'),
    payload: terminal,
  }),
])
const detailSchema = conversationSchema
  .extend({
    messages: z.array(message).max(50),
    next_cursor: cursor,
  })
  .refine(
    (value) =>
      value.messages.every(
        (item, index) =>
          index === 0 || value.messages[index - 1]!.ordinal < item.ordinal,
      ) &&
      new Set(value.messages.map((item) => item.message_id)).size ===
        value.messages.length,
  )
export type Conversation = z.infer<typeof conversationSchema>
export type ConversationPage = z.infer<typeof pageSchema>
export type ConversationDetail = z.infer<typeof detailSchema>
export type StoredMessage = z.infer<typeof message>
export type ConversationAccess = {
  ownerId: string
  conversationId: string
  credential: string
}

function bearer(credential: string) {
  if (!credentialSchema.safeParse(credential).success)
    throw new ApiError('invalid_request')
  return { Authorization: `Bearer ${credential}` }
}
function parse<T>(schema: z.ZodType<T>, value: unknown): T {
  const checked = schema.safeParse(value)
  if (!checked.success) throw new ApiError('invalid_response')
  return checked.data
}
export async function issueOwner(baseUrl: string) {
  const { data } = await fetchApiJson(`${baseUrl}/anonymous-owners`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: '{}',
    timeoutMs: 10_000,
  })
  return parse(z.strictObject({ credential: credentialSchema }), data)
    .credential
}
export async function currentOwner(
  baseUrl: string,
  credential: string,
  signal?: AbortSignal,
) {
  const { data } = await fetchApiJson(`${baseUrl}/anonymous-owners/current`, {
    headers: bearer(credential),
    signal,
    timeoutMs: 10_000,
  })
  return parse(z.strictObject({ owner_id: uuid }), data).owner_id
}
export async function createConversation(baseUrl: string, credential: string) {
  const { data } = await fetchApiJson(`${baseUrl}/conversations`, {
    method: 'POST',
    headers: { ...bearer(credential), 'Content-Type': 'application/json' },
    body: '{}',
    timeoutMs: 10_000,
  })
  return parse(conversationSchema, data)
}
export async function listConversations(
  baseUrl: string,
  credential: string,
  next: string | null,
  signal?: AbortSignal,
) {
  const query = new URLSearchParams({ limit: '20' })
  if (next !== null) query.set('cursor', next)
  const { data } = await fetchApiJson(`${baseUrl}/conversations?${query}`, {
    headers: bearer(credential),
    signal,
    timeoutMs: 10_000,
  })
  return parse(pageSchema, data)
}
export async function readConversation(
  baseUrl: string,
  credential: string,
  id: string,
  next: string | null,
  signal?: AbortSignal,
) {
  if (!uuid.safeParse(id).success) throw new ApiError('invalid_request')
  const query = new URLSearchParams({ limit: '50' })
  if (next !== null) query.set('cursor', next)
  const { data } = await fetchApiJson(
    `${baseUrl}/conversations/${id}?${query}`,
    {
      headers: bearer(credential),
      signal,
      timeoutMs: 10_000,
    },
  )
  const detail = parse(detailSchema, data)
  if (detail.conversation_id !== id) throw new ApiError('invalid_response')
  return detail
}

const submissionSchema = runSchema
  .extend({
    user_message_id: uuid,
    question: questionRequestSchema,
    terminal_event: terminal.nullable(),
  })
  .refine((value) =>
    value.state === 'running'
      ? value.terminal_event === null && value.finished_at === null
      : value.terminal_event?.request_id === value.request_id &&
        value.terminal_event?.event === value.state &&
        value.finished_at !== null,
  )
export type SubmissionStatus = z.infer<typeof submissionSchema>
export async function readSubmission(
  baseUrl: string,
  access: ConversationAccess,
  key: string,
  signal?: AbortSignal,
) {
  if (
    !uuid.safeParse(access.conversationId).success ||
    !uuid.safeParse(key).success
  )
    throw new ApiError('invalid_request')
  const { data } = await fetchApiJson(
    `${baseUrl}/conversations/${access.conversationId}/submissions/${key}`,
    {
      headers: bearer(access.credential),
      signal,
      timeoutMs: 10_000,
    },
  )
  return parse(submissionSchema, data)
}
