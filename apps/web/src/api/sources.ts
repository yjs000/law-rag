import { z } from 'zod'
import { calendarDate, evidenceSchema, uuid } from './answers.ts'
import type { Evidence } from './answers.ts'
import { ApiError, fetchApiJson } from './http.ts'

const path = z
  .array(z.union([z.string().min(1), z.number().int().nonnegative()]))
  .min(1)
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
  hierarchy: z.array(label).min(1).max(4),
  kind: z.literal('field').optional(),
  html_start: z.null().optional(),
  html_end: z.null().optional(),
  text_projection: z.null().optional(),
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
      source_format: z.enum(['JSON', 'XML']),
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
          span.hierarchy[0].kind !== 'article' ||
          span.hierarchy[0].number === null ||
          !item.unit_path.every(
            (part, index) => span.source_path[index] === part,
          )
        )
          return false
        end = span.chunk_end
      }
      return true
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
  ] as const
  if (
    parsed.data.as_of !== selected.asOf ||
    !fields.every((field) => evidence[field] === expected[field]) ||
    evidence.location.article !== expected.location.article ||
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
