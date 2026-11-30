import assert from 'node:assert/strict'
import test from 'node:test'
import { validateQuestion } from '../src/api/questions.ts'

const empty = {
  question: '',
  purpose: '',
  region: '',
  as_of: '',
  event_date: '',
}

test('preserves text and uses null for unspecified optional facts', () => {
  const result = validateQuestion({
    ...empty,
    question: '  태양광 질문😀  ',
    region: '  서울  ',
  })
  assert.equal(result.request?.question, '  태양광 질문😀  ')
  assert.equal(result.request?.region, '  서울  ')
  assert.equal(result.request?.as_of, null)
  assert.equal(result.request?.purpose, null)
})

test('4000 code points remain valid and 4001 are rejected without truncation', () => {
  assert.ok(validateQuestion({ ...empty, question: '😀'.repeat(4000) }).request)
  const fields = { ...empty, question: '😀'.repeat(4001) }
  assert.equal(validateQuestion(fields).request, null)
  assert.ok(validateQuestion(fields).errors.question)
  assert.equal([...fields.question].length, 4001)
})

test('blank required input and invalid dates or purpose never become a request', () => {
  assert.ok(validateQuestion({ ...empty, question: '  ' }).errors.question)
  for (const value of ['2026-02-30', '20261201', '0000-01-01', 'not-a-date']) {
    const result = validateQuestion({
      ...empty,
      question: '질문',
      event_date: value,
    })
    assert.equal(result.request, null)
    assert.ok(result.errors.event_date)
  }
  assert.ok(
    validateQuestion({ ...empty, question: '질문', purpose: 'invented' }).errors
      .purpose,
  )
})

test('explicit dates and both supported purposes are preserved', () => {
  for (const purpose of ['self_consumption', 'generation_business']) {
    const result = validateQuestion({
      ...empty,
      question: '질문',
      as_of: '2020-01-01',
      event_date: '2019-12-01',
      purpose,
    })
    assert.equal(result.request?.as_of, '2020-01-01')
    assert.equal(result.request?.event_date, '2019-12-01')
    assert.equal(result.request?.purpose, purpose)
  }
})
