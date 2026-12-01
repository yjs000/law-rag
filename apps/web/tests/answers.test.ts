import assert from 'node:assert/strict'
import test from 'node:test'
import { parseAnswer } from '../src/api/answers.ts'
import { ApiError } from '../src/api/http.ts'

function answer() {
  return {
    request_id: '00000000-0000-4000-8000-000000000001',
    as_of: '2026-12-01',
    status: 'answered',
    claims: [{ text: '합성 설명', evidence_ids: ['e:test'] }],
    evidence: [
      {
        evidence_id: 'e:test',
        source_id: 'test',
        version: 'v1',
        title: '합성 출처',
        source_url: 'https://www.law.go.kr/LSW/lsInfoP.do?lsId=000299',
        effective_from: '2000-01-01',
        effective_until: null,
        quote: '검사😀',
        location: { article: '제1조', start: 0, end: 3 },
      },
    ],
  }
}

test('accepts canonical citations using Unicode code-point offsets', () => {
  const result = parseAnswer(answer())
  assert.equal(result.status, 'answered')
  if (result.status === 'answered')
    assert.equal(result.evidence[0].quote, '검사😀')
})

for (const change of [
  'id',
  'span',
  'source',
  'apiKey',
  'date',
  'coverage',
  'duplicate',
  'extra',
] as const) {
  test(`rejects ${change} mismatches without exposing raw data`, () => {
    const value = answer()
    if (change === 'id') value.claims[0].evidence_ids = ['e:missing']
    if (change === 'span') value.evidence[0].location.end = 4
    if (change === 'source')
      value.evidence[0].source_url = 'https://evil.example/private'
    if (change === 'apiKey')
      value.evidence[0].source_url += '&OC=private-secret'
    if (change === 'date') value.as_of = '2026-02-30'
    if (change === 'coverage') value.evidence[0].effective_from = '2026-12-02'
    if (change === 'duplicate') value.evidence.push(value.evidence[0])
    const input =
      change === 'extra' ? { ...value, raw_model: 'private-secret' } : value
    assert.throws(
      () => parseAnswer(input),
      (error) =>
        error instanceof ApiError &&
        error.code === 'invalid_response' &&
        !error.message.includes('private-secret'),
    )
  })
}

test('distinguishes clarification, abstention and out-of-scope from answered', () => {
  const { request_id, as_of } = answer()
  for (const value of [
    {
      request_id,
      as_of,
      status: 'needs_clarification',
      questions: ['사건 날짜를 알려 주세요.'],
    },
    {
      request_id,
      as_of,
      status: 'insufficient_evidence',
      reason: 'unsupported_date',
    },
    {
      request_id,
      as_of,
      status: 'out_of_scope',
      explanation: '지원 범위 밖입니다.',
    },
  ])
    assert.equal(parseAnswer(value).status, value.status)
})

// The Python contract now emits explicit defaults for existing national citations.
test('accepts explicit national defaults while rejecting other unconnected source kinds', () => {
  const value = answer()
  const input = {
    ...value,
    claims: value.claims.map((claim) => ({ ...claim, kind: 'legal' })),
    evidence: value.evidence.map((item) => ({
      ...item,
      source_kind: 'national_law',
      published_on: null,
      item_reference_day: null,
      observed_state: null,
      location: { ...item.location, label: null },
    })),
  }
  assert.equal(parseAnswer(input).status, 'answered')
  input.evidence[0].source_kind = 'agency_guidance'
  assert.throws(() => parseAnswer(input), ApiError)
})
