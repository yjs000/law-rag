import { z } from 'zod'
import { ApiError } from './http.ts'

export const text = z
  .string()
  .refine((value) => value.trim().length > 0 && [...value].length <= 4000)
const identifier = z.string().regex(/^[A-Za-z0-9_.:-]{1,128}$/)
export const uuid = z
  .string()
  .regex(/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i)
export const calendarDate = z
  .string()
  .regex(/^[0-9]{4}-[0-9]{2}-[0-9]{2}$/)
  .refine((value) => {
    const parsed = new Date(`${value}T00:00:00Z`)
    return (
      Number.isFinite(parsed.getTime()) &&
      parsed.getUTCFullYear() > 0 &&
      parsed.toISOString().slice(0, 10) === value
    )
  })

function publicLawUrl(value: string): boolean {
  try {
    const url = new URL(value)
    const allowed = new Set([
      'lsid',
      'lsiseq',
      'efyd',
      'ancyd',
      'ancno',
      'jo',
      'lsi_seq',
    ])
    return (
      ['http:', 'https:'].includes(url.protocol) &&
      ['law.go.kr', 'www.law.go.kr'].includes(url.hostname) &&
      !url.username &&
      !url.password &&
      ['', '80', '443'].includes(url.port) &&
      [...url.searchParams.keys()].every((key) =>
        allowed.has(key.toLowerCase()),
      )
    )
  } catch {
    return false
  }
}

export const evidenceSchema = z
  .strictObject({
    evidence_id: identifier,
    source_id: identifier,
    version: identifier,
    title: text,
    source_url: z.string().max(2000).refine(publicLawUrl),
    effective_from: calendarDate,
    effective_until: calendarDate.nullable(),
    location: z.strictObject({
      article: text,
      label: z.null().optional(),
      start: z.number().int().nonnegative(),
      end: z.number().int().positive(),
    }),
    quote: text,
    source_kind: z.literal('national_law').optional(),
    published_on: z.null().optional(),
    item_reference_day: z.null().optional(),
    observed_state: z.null().optional(),
  })
  .refine(
    (item) =>
      item.location.end - item.location.start === [...item.quote].length &&
      (item.effective_until === null ||
        item.effective_until >= item.effective_from),
  )

const context = { request_id: uuid, as_of: calendarDate }
export const answerSchema = z.discriminatedUnion('status', [
  z
    .strictObject({
      ...context,
      status: z.literal('answered'),
      claims: z
        .array(
          z.strictObject({
            text,
            kind: z.literal('legal').optional(),
            evidence_ids: z.array(identifier).min(1).max(20),
          }),
        )
        .min(1)
        .max(30),
      evidence: z.array(evidenceSchema).min(1).max(30),
    })
    .refine((answer) => {
      const ids = new Set(answer.evidence.map((item) => item.evidence_id))
      const cited = new Set(
        answer.claims.flatMap((claim) => claim.evidence_ids),
      )
      return (
        ids.size === answer.evidence.length &&
        ids.size === cited.size &&
        [...ids].every((id) => cited.has(id)) &&
        answer.evidence.every(
          (item) =>
            item.effective_from <= answer.as_of &&
            (item.effective_until === null ||
              item.effective_until >= answer.as_of),
        )
      )
    }),
  z.strictObject({
    ...context,
    status: z.literal('needs_clarification'),
    questions: z.array(text).min(1).max(5),
  }),
  z.strictObject({
    ...context,
    status: z.literal('insufficient_evidence'),
    reason: z.enum(['not_found', 'conflicting_sources', 'unsupported_date']),
  }),
  z.strictObject({
    ...context,
    status: z.literal('out_of_scope'),
    explanation: text,
  }),
])

export type Answer = z.infer<typeof answerSchema>
export type Evidence = z.infer<typeof evidenceSchema>

export function parseAnswer(value: unknown): Answer {
  const parsed = answerSchema.safeParse(value)
  if (!parsed.success)
    throw new ApiError('invalid_response', { retryable: true })
  return parsed.data
}
