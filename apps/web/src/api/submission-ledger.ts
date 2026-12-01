import { z } from 'zod'
import { uuid } from './answers.ts'
import type { ConversationAccess } from './conversations.ts'
import { ApiError } from './http.ts'
import { questionRequestSchema } from './questions.ts'
import type { QuestionRequest } from './questions.ts'

const entrySchema = z.strictObject({
  version: z.literal(1),
  key: uuid,
  input_sha256: z.string().regex(/^[a-f0-9]{64}$/),
  phase: z.enum(['pending', 'terminal']),
  request_id: uuid.nullable(),
})
type Entry = z.infer<typeof entrySchema>
const storageKey = (access: ConversationAccess, baseUrl: string) =>
  `law-rag:submission:v1:${encodeURIComponent(baseUrl)}:${access.ownerId}:${access.conversationId}`
function read(access: ConversationAccess, baseUrl: string): Entry | null {
  try {
    const raw = localStorage.getItem(storageKey(access, baseUrl))
    return raw === null ? null : entrySchema.parse(JSON.parse(raw))
  } catch {
    throw new ApiError('browser_storage')
  }
}
function write(access: ConversationAccess, baseUrl: string, entry: Entry) {
  try {
    const value = JSON.stringify(entry)
    localStorage.setItem(storageKey(access, baseUrl), value)
    if (localStorage.getItem(storageKey(access, baseUrl)) !== value)
      throw new Error()
  } catch {
    throw new ApiError('browser_storage')
  }
}
export async function submissionKey(
  access: ConversationAccess,
  baseUrl: string,
  question: QuestionRequest,
) {
  const canonical = questionRequestSchema.safeParse(question)
  if (!canonical.success) throw new ApiError('invalid_request')
  const digest = await crypto.subtle.digest(
    'SHA-256',
    new TextEncoder().encode(JSON.stringify(canonical.data)),
  )
  const input = Array.from(new Uint8Array(digest), (byte) =>
    byte.toString(16).padStart(2, '0'),
  ).join('')
  const previous = read(access, baseUrl)
  if (previous?.phase === 'pending' && previous.input_sha256 === input)
    return previous.key
  // A pending different input needs an explicit new conversation or terminal acknowledgement.
  if (previous?.phase === 'pending') throw new ApiError('request_in_progress')
  const key = crypto.randomUUID()
  write(access, baseUrl, {
    version: 1,
    key,
    input_sha256: input,
    phase: 'pending',
    request_id: null,
  })
  return key
}
export function acknowledgeSubmission(
  access: ConversationAccess,
  baseUrl: string,
  key: string,
  requestId: string,
  terminal: boolean,
) {
  const previous = read(access, baseUrl)
  if (!uuid.safeParse(requestId).success || previous?.key !== key) return
  write(access, baseUrl, {
    ...previous,
    request_id: requestId,
    phase: terminal ? 'terminal' : previous.phase,
  })
}
export function reconcileSubmission(
  access: ConversationAccess,
  baseUrl: string,
  runs: readonly { request_id: string; state: string }[],
) {
  const previous = read(access, baseUrl)
  if (previous?.phase !== 'pending' || !previous.request_id) return
  if (
    runs.some(
      (run) =>
        run.request_id === previous.request_id && run.state !== 'running',
    )
  )
    write(access, baseUrl, { ...previous, phase: 'terminal' })
}
