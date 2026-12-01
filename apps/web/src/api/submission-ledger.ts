import { z } from 'zod'
import { uuid } from './answers.ts'
import type { ConversationAccess, SubmissionStatus } from './conversations.ts'
import { ApiError } from './http.ts'
import { questionRequestSchema } from './questions.ts'
import type { QuestionRequest } from './questions.ts'

export const SUBMISSION_EVENT = 'law-rag-submission-change'
export const LEDGER_UNAVAILABLE = '!browser-storage-unavailable'
const entrySchema = z.strictObject({
  version: z.literal(1),
  key: uuid,
  input_sha256: z.string().regex(/^[a-f0-9]{64}$/),
  phase: z.enum(['pending', 'terminal']),
  request_id: uuid.nullable(),
  // Kept only until acknowledgement, so an uncertain retry preserves an edited draft.
  question: questionRequestSchema.optional(),
})
export type SubmissionEntry = z.infer<typeof entrySchema>
const storageKey = (access: ConversationAccess, baseUrl: string) =>
  `law-rag:submission:v1:${encodeURIComponent(baseUrl)}:${access.ownerId}:${access.conversationId}`
export function ledgerSnapshot(
  access: ConversationAccess,
  baseUrl: string,
): string | null {
  try {
    return localStorage.getItem(storageKey(access, baseUrl))
  } catch {
    return LEDGER_UNAVAILABLE
  }
}
export function parseLedgerSnapshot(
  raw: string | null,
): SubmissionEntry | null {
  try {
    if (raw === LEDGER_UNAVAILABLE) throw new Error()
    return raw === null ? null : entrySchema.parse(JSON.parse(raw))
  } catch {
    throw new ApiError('browser_storage')
  }
}
function read(access: ConversationAccess, baseUrl: string) {
  return parseLedgerSnapshot(ledgerSnapshot(access, baseUrl))
}
function write(
  access: ConversationAccess,
  baseUrl: string,
  entry: SubmissionEntry,
) {
  try {
    const value = JSON.stringify(entry)
    localStorage.setItem(storageKey(access, baseUrl), value)
    if (localStorage.getItem(storageKey(access, baseUrl)) !== value)
      throw new Error()
  } catch {
    throw new ApiError('browser_storage')
  }
  if (typeof window !== 'undefined')
    window.dispatchEvent(new Event(SUBMISSION_EVENT))
}
async function locked<T>(
  access: ConversationAccess,
  baseUrl: string,
  fn: () => T | Promise<T>,
  signal?: AbortSignal,
): Promise<T> {
  if (!navigator.locks) throw new ApiError('browser_storage')
  return navigator.locks.request(
    storageKey(access, baseUrl),
    {
      signal: AbortSignal.any([
        AbortSignal.timeout(10_000),
        ...(signal ? [signal] : []),
      ]),
    },
    fn,
  )
}
export async function questionDigest(question: QuestionRequest) {
  const canonical = questionRequestSchema.safeParse(question)
  if (!canonical.success) throw new ApiError('invalid_request')
  const digest = await crypto.subtle.digest(
    'SHA-256',
    new TextEncoder().encode(JSON.stringify(canonical.data)),
  )
  return Array.from(new Uint8Array(digest), (byte) =>
    byte.toString(16).padStart(2, '0'),
  ).join('')
}
export async function submissionKey(
  access: ConversationAccess,
  baseUrl: string,
  question: QuestionRequest,
  signal?: AbortSignal,
) {
  const input = await questionDigest(question)
  return locked(
    access,
    baseUrl,
    () => {
      const previous = read(access, baseUrl)
      if (previous?.phase === 'pending' && previous.input_sha256 === input)
        return previous.key
      if (previous?.phase === 'pending')
        throw new ApiError('request_in_progress')
      const key = crypto.randomUUID()
      write(access, baseUrl, {
        version: 1,
        key,
        input_sha256: input,
        phase: 'pending',
        request_id: null,
        question: questionRequestSchema.parse(question),
      })
      return key
    },
    signal,
  )
}
export async function acknowledgeSubmission(
  access: ConversationAccess,
  baseUrl: string,
  key: string,
  requestId: string,
  terminal: boolean,
) {
  return locked(access, baseUrl, () => {
    const previous = read(access, baseUrl)
    if (!uuid.safeParse(requestId).success || previous?.key !== key) return
    write(access, baseUrl, {
      ...previous,
      request_id: requestId,
      phase: terminal ? 'terminal' : previous.phase,
      question: terminal ? undefined : previous.question,
    })
  })
}
export async function reconcileSubmission(
  access: ConversationAccess,
  baseUrl: string,
  runs: readonly { request_id: string; state: string }[],
) {
  return locked(access, baseUrl, () => {
    const previous = read(access, baseUrl)
    if (previous?.phase !== 'pending' || !previous.request_id) return
    if (
      runs.some(
        (run) =>
          run.request_id === previous.request_id && run.state !== 'running',
      )
    )
      write(access, baseUrl, {
        ...previous,
        phase: 'terminal',
        question: undefined,
      })
  })
}
export async function acceptStoredSubmission(
  access: ConversationAccess,
  baseUrl: string,
  key: string,
  status: SubmissionStatus,
): Promise<boolean> {
  const digest = await questionDigest(status.question)
  return locked(access, baseUrl, () => {
    const previous = read(access, baseUrl)
    if (previous?.key !== key) return false
    if (previous.input_sha256 !== digest) throw new ApiError('invalid_response')
    if (previous.phase === 'terminal' && status.state === 'running')
      return false
    write(access, baseUrl, {
      ...previous,
      request_id: status.request_id,
      phase: status.state === 'running' ? 'pending' : 'terminal',
      question: status.state === 'running' ? status.question : undefined,
    })
    return true
  })
}
