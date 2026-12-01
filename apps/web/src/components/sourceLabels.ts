import type { Evidence } from '../api/answers.ts'

export const sourceTypeLabels = {
  national_law: '법령',
  administrative_rule: '행정규칙',
  agency_guidance: '공식 안내',
  agency_notice: '사업 공고',
} as const

export function sourceType(evidence: Evidence) {
  return evidence.source_kind ?? 'national_law'
}

export function sourceLocation(evidence: Evidence) {
  return evidence.location.article ?? evidence.location.label
}
