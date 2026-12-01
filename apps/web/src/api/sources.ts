import { z } from 'zod'
import { calendarDate, evidenceSchema, uuid } from './answers.ts'
import type { Evidence } from './answers.ts'
import { ApiError, fetchApiJson } from './http.ts'

const path = z.array(
  z.union([z.string().min(1), z.number().int().nonnegative()]),
)

const label = z.strictObject({
  kind: z.enum(['article', 'paragraph', 'item', 'subitem']),
  number: z.string().nullable(),
  branch_number: z.string().nullable(),
  title: z.string().nullable(),
})
const location = z.strictObject({
  chunk_start: z.number().int().nonnegative(),
  chunk_end: z.number().int().positive(),
  source_path: path,
  source_start: z.number().int().nonnegative(),
  source_end: z.number().int().positive(),
  hierarchy: z.array(label).max(4),
  kind: z.enum(['field', 'html_projection']).optional(),
  html_start: z.number().int().nonnegative().nullable().optional(),
  html_end: z.number().int().positive().nullable().optional(),
  text_projection: z.literal('knrec-html-text-v1').nullable().optional(),
})
export const sourceDetailSchema = z.strictObject({
  as_of: calendarDate,
  item: z
    .strictObject({
      evidence: evidenceSchema,
      version_id: uuid,
      snapshot_id: uuid,
      raw_sha256: z.string().regex(/^[a-f0-9]{64}$/),
      manifest_sha256: z.string().regex(/^[a-f0-9]{64}$/),
      source_format: z.enum(['JSON', 'XML', 'HTML']),
      unit_path: path,
      locations: z.array(location).min(1),
      source_checked_at: z.iso.datetime({ offset: true }),
      verified_current_on: calendarDate.nullable(),
    })
    .refine((item) => {
      const quoteLength = [...item.evidence.quote].length
      let end = 0
      for (const span of item.locations) {
        if (
          span.chunk_start < end ||
          span.chunk_end <= span.chunk_start ||
          span.source_end - span.source_start !==
            span.chunk_end - span.chunk_start ||
          span.chunk_end > quoteLength ||
          !item.unit_path.every(
            (part, index) => span.source_path[index] === part,
          )
        )
          return false
        const agency = ['agency_guidance', 'agency_notice'].includes(
          item.evidence.source_kind ?? 'national_law',
        )
        if (agency) {
          if (
            item.source_format !== 'HTML' ||
            item.unit_path.length !== 0 ||
            item.verified_current_on !== null ||
            item.locations.length !== 1 ||
            span.kind !== 'html_projection' ||
            span.source_path.length !== 0 ||
            span.hierarchy.length !== 0 ||
            span.html_start == null ||
            span.html_end == null ||
            span.html_end <= span.html_start ||
            span.text_projection !== 'knrec-html-text-v1' ||
            span.chunk_start !== 0 ||
            span.chunk_end !== quoteLength ||
            span.source_start !== item.evidence.location.start ||
            span.source_end !== item.evidence.location.end
          )
            return false
        } else {
          if (
            item.source_format === 'HTML' ||
            item.unit_path.length === 0 ||
            span.source_path.length === 0 ||
            (span.kind ?? 'field') !== 'field' ||
            span.hierarchy[0]?.kind !== 'article' ||
            span.hierarchy[0].number === null ||
            span.html_start != null ||
            span.html_end != null ||
            span.text_projection != null ||
            (item.evidence.source_kind === 'administrative_rule' &&
              (item.source_format !== 'JSON' || item.locations.length !== 1))
          )
            return false
        }
        end = span.chunk_end
      }
      const checkedDay = new Date(
        Date.parse(item.source_checked_at) + 9 * 60 * 60 * 1000,
      )
        .toISOString()
        .slice(0, 10)
      return (
        item.verified_current_on === null ||
        item.verified_current_on <= checkedDay
      )
    }),
})
export type SourceDetail = z.infer<typeof sourceDetailSchema>
export type SourceSelection = { evidence: Evidence; asOf: string }

export function parseSourceDetail(
  data: unknown,
  selected: SourceSelection,
): SourceDetail {
  const parsed = sourceDetailSchema.safeParse(data)
  if (!parsed.success)
    throw new ApiError('invalid_response', { retryable: true })
  const evidence = parsed.data.item.evidence
  const expected = selected.evidence
  const fields = [
    'evidence_id',
    'source_id',
    'version',
    'title',
    'source_url',
    'effective_from',
    'effective_until',
    'quote',
    'source_kind',
    'published_on',
    'item_reference_day',
    'observed_state',
  ] as const
  if (
    parsed.data.as_of !== selected.asOf ||
    !fields.every((field) =>
      field === 'source_kind'
        ? (evidence[field] ?? 'national_law') ===
          (expected[field] ?? 'national_law')
        : (evidence[field] ?? null) === (expected[field] ?? null),
    ) ||
    (evidence.location.article ?? null) !==
      (expected.location.article ?? null) ||
    (evidence.location.label ?? null) !== (expected.location.label ?? null) ||
    evidence.location.start !== expected.location.start ||
    evidence.location.end !== expected.location.end
  ) {
    throw new ApiError('invalid_response', { retryable: true })
  }
  return parsed.data
}

export async function lookupSource(
  baseUrl: string,
  selected: SourceSelection,
  signal?: AbortSignal,
): Promise<SourceDetail> {
  const { data } = await fetchApiJson(
    `${baseUrl}/sources/${encodeURIComponent(selected.evidence.evidence_id)}?as_of=${encodeURIComponent(selected.asOf)}`,
    { signal, timeoutMs: 20_000 },
  )
  return parseSourceDetail(data, selected)
}
