import { z } from 'zod'
import { calendarDate, text } from './answers.ts'

export const questionRequestSchema = z.strictObject({
  question: text,
  as_of: calendarDate.nullable(),
  event_date: calendarDate.nullable(),
  purpose: z.enum(['self_consumption', 'generation_business']).nullable(),
  region: text.nullable(),
})
export type QuestionRequest = z.infer<typeof questionRequestSchema>
export type QuestionField = keyof QuestionRequest
export type QuestionFields = Record<QuestionField, string>
export type QuestionErrors = Partial<Record<QuestionField, string>>

const errors: Record<QuestionField, string> = {
  question: '질문을 공백이 아닌 1~4000자로 입력해 주세요.',
  as_of: '기준일을 YYYY-MM-DD 형식의 실제 날짜로 입력해 주세요.',
  event_date: '사건 날짜를 YYYY-MM-DD 형식의 실제 날짜로 입력해 주세요.',
  purpose: '설치 목적을 목록에서 선택해 주세요.',
  region: '지역을 4000자 이내로 입력해 주세요.',
}

export function validateQuestion(fields: QuestionFields): {
  request: QuestionRequest | null
  errors: QuestionErrors
} {
  const parsed = questionRequestSchema.safeParse({
    question: fields.question,
    as_of: fields.as_of || null,
    event_date: fields.event_date || null,
    purpose: fields.purpose || null,
    region: fields.region.trim() ? fields.region : null,
  })
  if (parsed.success) return { request: parsed.data, errors: {} }
  const found: QuestionErrors = {}
  for (const issue of parsed.error.issues) {
    const field = issue.path[0]
    if (typeof field === 'string' && Object.hasOwn(errors, field)) {
      found[field as QuestionField] = errors[field as QuestionField]
    }
  }
  return { request: null, errors: found }
}
