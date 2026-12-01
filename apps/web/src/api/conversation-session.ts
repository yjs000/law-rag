import { z } from 'zod'
import { ApiError } from './http.ts'
import { credentialSchema, issueOwner } from './conversations.ts'
import type { QuestionFields } from './questions.ts'

const credentialKey = (baseUrl: string) =>
  `law-rag:owner:v1:${encodeURIComponent(baseUrl)}`
const storedCredential = z.strictObject({
  version: z.literal(1),
  credential: credentialSchema,
})
const storedDraft = z.strictObject({
  version: z.literal(1),
  fields: z.strictObject({
    question: z.string(),
    purpose: z.string(),
    region: z.string(),
    as_of: z.string(),
    event_date: z.string(),
  }),
})
const draftKey = (baseUrl: string, ownerId: string, conversationId: string) =>
  `law-rag:draft:v1:${encodeURIComponent(baseUrl)}:${ownerId}:${conversationId}`
export const EMPTY_QUESTION_FIELDS: QuestionFields = {
  question: '',
  purpose: '',
  region: '',
  as_of: '',
  event_date: '',
}
function unavailable(): never {
  throw new ApiError('browser_storage')
}
export function readCredential(baseUrl: string): string | null {
  try {
    const raw = localStorage.getItem(credentialKey(baseUrl))
    if (raw === null) return null
    return storedCredential.parse(JSON.parse(raw)).credential
  } catch {
    return unavailable()
  }
}
export function credentialChanged(
  baseUrl: string,
  event: StorageEvent,
): boolean {
  return (
    event.storageArea === localStorage &&
    (event.key === null || event.key === credentialKey(baseUrl))
  )
}
export async function ensureCredential(
  baseUrl: string,
  pending: { current: string | null },
): Promise<string> {
  if (!navigator.locks) return unavailable()
  return navigator.locks.request(
    credentialKey(baseUrl),
    { signal: AbortSignal.timeout(10_000) },
    async () => {
      try {
        const previous = readCredential(baseUrl)
        if (previous) {
          pending.current = previous
          return previous
        }
        const key = `${credentialKey(baseUrl)}:probe:${crypto.randomUUID()}`
        localStorage.setItem(key, 'ok')
        const writable = localStorage.getItem(key) === 'ok'
        localStorage.removeItem(key)
        if (!writable) return unavailable()
      } catch {
        return unavailable()
      }
      const token = pending.current ?? (await issueOwner(baseUrl))
      pending.current = token // A storage failure must not issue another credential on retry.
      try {
        localStorage.setItem(
          credentialKey(baseUrl),
          JSON.stringify({ version: 1, credential: token }),
        )
        if (readCredential(baseUrl) !== token) return unavailable()
      } catch {
        return unavailable()
      }
      return token
    },
  )
}
export function readDraft(
  baseUrl: string,
  ownerId: string,
  conversationId: string,
): QuestionFields {
  try {
    const raw = sessionStorage.getItem(
      draftKey(baseUrl, ownerId, conversationId),
    )
    return raw === null
      ? { ...EMPTY_QUESTION_FIELDS }
      : storedDraft.parse(JSON.parse(raw)).fields
  } catch {
    return unavailable()
  }
}
export function writeDraft(
  baseUrl: string,
  ownerId: string,
  conversationId: string,
  fields: QuestionFields,
) {
  try {
    sessionStorage.setItem(
      draftKey(baseUrl, ownerId, conversationId),
      JSON.stringify({ version: 1, fields }),
    )
  } catch {
    return unavailable()
  }
}

/** Explicit fresh-start action only. This does not delete any server conversation. */
export function clearCredential(baseUrl: string) {
  try {
    localStorage.removeItem(credentialKey(baseUrl))
  } catch {
    return unavailable()
  }
}
