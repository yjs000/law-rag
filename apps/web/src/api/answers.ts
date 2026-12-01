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

export const sourceKinds = [
  'national_law',
  'administrative_rule',
  'agency_guidance',
  'agency_notice',
] as const

export const evidenceSchema = z
  .strictObject({
    evidence_id: identifier,
    source_id: identifier,
    version: identifier,
    title: text,
    source_url: z.string().max(2000),
    source_kind: z.enum(sourceKinds).optional(),
    effective_from: calendarDate.nullable(),
    effective_until: calendarDate.nullable(),
    published_on: calendarDate.nullable().optional(),
    item_reference_day: calendarDate.nullable().optional(),
    observed_state: z.enum(['closed', 'open', 'unknown']).nullable().optional(),
    location: z.strictObject({
      article: text.nullable().optional(),
      label: text.nullable().optional(),
      start: z.number().int().nonnegative(),
      end: z.number().int().positive(),
    }),
    quote: text,
  })
  .refine((item) => {
    const kind = item.source_kind ?? 'national_law'
    const normative = kind === 'national_law' || kind === 'administrative_rule'
    if (
      item.location.end - item.location.start !== [...item.quote].length ||
      (item.location.article != null) === (item.location.label != null)
    )
      return false
    if (normative) {
      if (
        item.effective_from === null ||
        item.location.article == null ||
        item.published_on != null ||
        item.item_reference_day != null ||
        item.observed_state != null ||
        (item.effective_until !== null &&
          item.effective_until < item.effective_from)
      )
        return false
    } else if (
      item.location.label == null ||
      item.location.article != null ||
      item.effective_from !== null ||
      item.effective_until !== null
    )
      return false
    if (kind === 'national_law') return publicLawUrl(item.source_url)
    if (kind === 'administrative_rule')
      return (
        /^administrative_rule:[0-9]{1,20}$/.test(item.source_id) &&
        /[1-9]/.test(item.source_id.split(':')[1]) &&
        /^[0-9]{1,20}$/.test(item.version) &&
        /[1-9]/.test(item.version) &&
        item.source_url ===
          `https://www.law.go.kr/LSW/admRulInfoP.do?admRulSeq=${item.version}`
      )
    if (kind === 'agency_guidance') {
      const match = /^agency_guidance:knrec:housing_faq:([1-4])$/.exec(
        item.source_id,
      )
      return (
        match !== null &&
        item.source_url ===
          `https://www.knrec.or.kr/biz/faq/faq_list02.do?depth_1=A010000&depth_2=A010100&page=${match[1]}`
      )
    }
    return (
      item.source_id === 'agency_notice:knrec:6323' &&
      item.source_url ===
        'https://www.knrec.or.kr/biz/pds/notice/view.do?no=6323'
    )
  })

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
            kind: z.enum(['legal', 'guidance']).optional(),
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
            (item.effective_from === null ||
              item.effective_from <= answer.as_of) &&
            (item.effective_until === null ||
              item.effective_until >= answer.as_of) &&
            (item.published_on == null || item.published_on <= answer.as_of) &&
            (item.item_reference_day == null ||
              item.item_reference_day <= answer.as_of) &&
            item.observed_state !== 'closed',
        ) &&
        answer.claims.every((claim) =>
          claim.evidence_ids.every((id) => {
            const item = answer.evidence.find(
              (source) => source.evidence_id === id,
            )
            if (!item) return false
            const normative = ['national_law', 'administrative_rule'].includes(
              item.source_kind ?? 'national_law',
            )
            return normative === ((claim.kind ?? 'legal') === 'legal')
          }),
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
