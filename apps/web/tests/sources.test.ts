import assert from 'node:assert/strict'
import test from 'node:test'
import { lookupSource, parseSourceDetail } from '../src/api/sources.ts'
import { ApiError } from '../src/api/http.ts'
import { sourceDetail } from './fixtures/source.ts'

const selected = () => ({
  evidence: sourceDetail().item.evidence,
  asOf: sourceDetail().as_of,
})

test('accepts the same citation version, span and raw provenance', () => {
  const result = parseSourceDetail(sourceDetail(), selected())
  assert.equal(result.item.evidence.quote, '검사원문')
  assert.equal(result.item.locations[0].chunk_end, 4)
})

for (const change of [
  'id',
  'version',
  'span',
  'quote',
  'date',
  'hash',
  'path',
  'bounds',
  'ranking',
] as const) {
  test(`rejects source ${change} mismatch without replacing the original quote`, () => {
    const value = sourceDetail()
    if (change === 'id') value.item.evidence.evidence_id = 'e:other'
    if (change === 'version') value.item.evidence.version = 'other-version'
    if (change === 'span') {
      value.item.evidence.location.start = 1
      value.item.evidence.location.end = 5
    }
    if (change === 'quote') value.item.evidence.quote = '다른원문'
    if (change === 'date') value.as_of = '2026-11-30'
    if (change === 'hash') value.item.raw_sha256 = 'invalid'
    if (change === 'path') value.item.locations[0].source_path[0] = 'other'
    if (change === 'bounds') {
      value.item.locations[0].chunk_end = 5
      value.item.locations[0].source_end = 5
    }
    const input =
      change === 'ranking'
        ? { ...value, item: { ...value.item, rank: 1 } }
        : value
    const original = selected()
    assert.throws(
      () => parseSourceDetail(input, original),
      (error) => error instanceof ApiError && error.code === 'invalid_response',
    )
    assert.equal(original.evidence.quote, '검사원문')
  })
}

test('source lookup is a bounded GET pinned to the selected ID and calendar day', async (context) => {
  context.mock.method(
    globalThis,
    'fetch',
    async (url: string, init: RequestInit) => {
      assert.equal(
        url,
        'http://test/sources/e%3A00000000-0000-4000-8000-000000000101?as_of=2026-12-01',
      )
      assert.equal(new Request(url, init).method, 'GET')
      assert.equal(init.credentials, 'omit')
      assert.equal(init.body, undefined)
      return Response.json(sourceDetail())
    },
  )
  assert.equal(
    (await lookupSource('http://test', selected())).item.evidence.version,
    'test-v1',
  )
})

test('accepts explicit field coordinate defaults from Python without permitting fake HTML coordinates', () => {
  const value = sourceDetail()
  const input = {
    ...value,
    item: {
      ...value.item,
      locations: value.item.locations.map((span) => ({
        ...span,
        kind: 'field',
        html_start: null,
        html_end: null,
        text_projection: null,
      })),
    },
  }
  assert.equal(
    parseSourceDetail(input, selected()).item.locations[0].kind,
    'field',
  )
  input.item.locations[0].kind = 'html_projection'
  assert.throws(() => parseSourceDetail(input, selected()), ApiError)
})
