import assert from 'node:assert/strict'
import test from 'node:test'
import { parseAnswer } from '../src/api/answers.ts'
import { parseSourceDetail } from '../src/api/sources.ts'
import { ApiError } from '../src/api/http.ts'
import { referenceSourceDetail } from './fixtures/reference-source.ts'
import type { ReferenceKind } from './fixtures/reference-source.ts'
import type { SourceDetail } from '../src/api/sources.ts'

for (const kind of [
  'administrative_rule',
  'agency_guidance',
  'agency_notice',
] as const) {
  test(`${kind} preserves actual source kind, dates, quote and coordinates`, () => {
    const detail = referenceSourceDetail(kind)
    const parsed = parseSourceDetail(detail, {
      evidence: detail.item.evidence,
      asOf: detail.as_of,
    })
    assert.equal(parsed.item.evidence.source_kind, kind)
    if (kind !== 'administrative_rule') {
      assert.equal(parsed.item.evidence.effective_from, null)
      assert.equal(parsed.item.evidence.location.article, null)
      assert.deepEqual(parsed.item.locations[0].hierarchy, [])
    }
  })
}

function answer(kind: ReferenceKind) {
  const detail = referenceSourceDetail(kind)
  return {
    request_id: '00000000-0000-4000-8000-000000000001',
    as_of: detail.as_of,
    status: 'answered',
    claims: [
      {
        kind: kind === 'administrative_rule' ? 'legal' : 'guidance',
        text: '2024-08-22 당시의 합성 설명',
        evidence_ids: [detail.item.evidence.evidence_id],
      },
    ],
    evidence: [detail.item.evidence],
  }
}

test('legal and dated guidance claims have distinct authority; closed notices never answer', () => {
  for (const kind of ['administrative_rule', 'agency_guidance'] as const)
    assert.equal(parseAnswer(answer(kind)).status, 'answered')
  const wrong = answer('agency_guidance')
  wrong.claims[0].kind = 'legal'
  assert.throws(() => parseAnswer(wrong), ApiError)
  assert.throws(() => parseAnswer(answer('agency_notice')), ApiError)
})

const mutations: Record<string, (value: SourceDetail) => void> = {
  host: (v) => {
    v.item.evidence.source_url = 'https://evil.example/'
  },
  privateQuery: (v) => {
    v.item.evidence.source_url += '&OC=secret'
  },
  sourceKey: (v) => {
    v.item.evidence.source_id = 'agency_guidance:knrec:housing_faq:999'
  },
  inventedArticle: (v) => {
    v.item.evidence.location.article = '제1조'
  },
  inventedEffectiveDay: (v) => {
    v.item.evidence.effective_from = '2024-08-22'
  },
  inventedHierarchy: (v) => {
    v.item.locations[0].hierarchy = [
      { kind: 'article', number: '1', branch_number: null, title: null },
    ]
  },
  inventedPath: (v) => {
    v.item.unit_path = ['made-up']
  },
  wrongFormat: (v) => {
    v.item.source_format = 'JSON'
  },
  wrongCoordinateKind: (v) => {
    v.item.locations[0].kind = 'field'
  },
  rawBounds: (v) => {
    v.item.locations[0].html_end = v.item.locations[0].html_start
  },
  publicSpan: (v) => {
    v.item.locations[0].source_start += 1
    v.item.locations[0].source_end += 1
  },
  swappedDate: (v) => {
    v.item.evidence.item_reference_day = '2026-02-25'
  },
  swappedStatus: (v) => {
    v.item.evidence.observed_state = 'open'
  },
}
for (const [name, mutate] of Object.entries(mutations))
  test(`rejects reference ${name} while retaining selected quote`, () => {
    const selected = referenceSourceDetail('agency_guidance')
    const incoming = structuredClone(selected)
    mutate(incoming)
    assert.throws(
      () =>
        parseSourceDetail(incoming, {
          evidence: selected.item.evidence,
          asOf: selected.as_of,
        }),
      ApiError,
    )
    assert.equal(selected.item.evidence.quote, '합성 참조 원문😀')
  })

test('future source dates and verification dates cannot approve an answer or source detail', () => {
  const future = answer('agency_guidance')
  future.evidence[0].item_reference_day = '2099-01-01'
  assert.throws(() => parseAnswer(future), ApiError)
  const detail = referenceSourceDetail('administrative_rule')
  detail.item.verified_current_on = '2099-01-01'
  assert.throws(
    () =>
      parseSourceDetail(detail, {
        evidence: detail.item.evidence,
        asOf: detail.as_of,
      }),
    ApiError,
  )
})
