import { z } from 'zod'
import { answerSchema, uuid } from './answers.ts'

export const phases = [
  'accepted',
  'retrieving',
  'generating',
  'validating',
] as const
const context = { request_id: uuid, sequence: z.number().int().min(1).max(5) }
const progress = z.strictObject({
  ...context,
  event: z.literal('progress'),
  phase: z.enum(phases),
})
const completed = z
  .strictObject({
    ...context,
    event: z.literal('completed'),
    answer: answerSchema,
  })
  .refine((value) => value.request_id === value.answer.request_id)
const failureCode = z.enum([
  'invalid_request',
  'rate_limited',
  'budget_exceeded',
  'timeout',
  'upstream_unavailable',
  'invalid_response',
  'internal_error',
  'corpus_not_ready',
  'ai_disabled',
  'provider_access_denied',
])
const retryable = new Set([
  'rate_limited',
  'timeout',
  'upstream_unavailable',
  'invalid_response',
  'internal_error',
])
const failed = z
  .strictObject({
    ...context,
    event: z.literal('failed'),
    code: failureCode,
    retryable: z.boolean(),
    retry_after_seconds: z.number().int().positive().nullable(),
  })
  .refine(
    (value) =>
      value.retryable === retryable.has(value.code) &&
      (value.retry_after_seconds === null || value.code === 'rate_limited'),
  )
const cancelled = z.strictObject({
  ...context,
  event: z.literal('cancelled'),
  reason: z.enum(['user_cancelled', 'client_disconnected']),
})

export const eventSchema = z.discriminatedUnion('event', [
  progress,
  completed,
  failed,
  cancelled,
])
export type QuestionEvent = z.infer<typeof eventSchema>
export type Progress = z.infer<typeof progress>
export type Terminal = Exclude<QuestionEvent, Progress>
