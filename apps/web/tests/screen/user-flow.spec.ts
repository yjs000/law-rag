import { expect, test } from '@playwright/test'
import { sourceDetail } from '../fixtures/source.ts'

const api = 'http://127.0.0.1:8000/questions/stream'
const first = '00000000-0000-4000-8000-000000000001'
const second = '00000000-0000-4000-8000-000000000002'

// Fixed transport responses only; these are not legal gold answers.
test('a new answer cannot change the source being read and close returns to the new result', async ({
  page,
}) => {
  const source = sourceDetail()
  let calls = 0
  let release: () => void = () => {}
  const gate = new Promise<void>((resolve) => {
    release = resolve
  })
  await page.route(api, async (route) => {
    calls++
    const current = calls === 1 ? first : second
    if (calls === 2) await gate
    const answer =
      calls === 1
        ? {
            request_id: first,
            as_of: source.as_of,
            status: 'answered',
            claims: [
              {
                text: '원문 연결 검사용 문장입니다.',
                evidence_ids: [source.item.evidence.evidence_id],
              },
            ],
            evidence: [source.item.evidence],
          }
        : {
            request_id: second,
            as_of: '2026-12-02',
            status: 'out_of_scope',
            explanation: '새 질문은 지원 범위 밖입니다.',
          }
    const values = [
      {
        request_id: current,
        sequence: 1,
        event: 'progress',
        phase: 'accepted',
      },
      { request_id: current, sequence: 2, event: 'completed', answer },
    ]
    await route.fulfill({
      contentType: 'text/event-stream',
      headers: {
        'X-Request-ID': current,
        'Access-Control-Allow-Origin': '*',
        'Access-Control-Expose-Headers': 'X-Request-ID',
      },
      body: values
        .map(
          (value) =>
            `id: ${current}:${value.sequence}\nevent: ${value.event}\ndata: ${JSON.stringify(value)}\n\n`,
        )
        .join(''),
    })
  })
  let lookups = 0
  await page.route('http://127.0.0.1:8000/sources/**', (route) => {
    lookups++
    expect(new URL(route.request().url()).searchParams.get('as_of')).toBe(
      source.as_of,
    )
    return route.fulfill({ json: source })
  })
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  await page.goto('/tests/screen/fixtures/question-page.html')
  const question = page.getByRole('textbox', { name: '궁금한 점' })
  await question.fill('첫 질문')
  await page.getByRole('button', { name: '질문 보내기' }).click()
  await expect(page.getByText('원문 연결 검사용 문장입니다.')).toBeVisible()
  await question.fill('새 질문')
  await page.getByRole('button', { name: '질문 보내기' }).click()
  await expect(page.getByText('질문을 보내고 있습니다.')).toBeVisible()
  await page.getByRole('button', { name: /출처 1/ }).click()
  const dialog = page.getByRole('dialog')
  await expect(
    dialog.getByText('보관된 공식 자료의 인용과 버전을 확인했습니다.'),
  ).toBeVisible()
  const initialLookups = lookups // StrictMode may abort and remount the GET consumer.
  release()
  await expect(page.getByText('새 질문은 지원 범위 밖입니다.')).toBeAttached()
  await expect(dialog.locator('blockquote')).toHaveText(
    source.item.evidence.quote,
  )
  await expect(dialog.locator(`time[datetime="${source.as_of}"]`)).toBeVisible()
  expect(calls).toBe(2)
  expect(initialLookups).toBeGreaterThanOrEqual(1)
  expect(lookups).toBe(initialLookups)
  await page.keyboard.press('Escape')
  await expect(
    page.getByRole('heading', { name: '지금 안내하기 어려운 질문입니다' }),
  ).toBeFocused()
  await expect(question).toHaveValue('새 질문')
  await expect(page.getByText('답변한 질문: 새 질문')).toBeVisible()
  expect(errors).toEqual([])
})
