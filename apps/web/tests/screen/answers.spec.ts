import { expect, test } from '@playwright/test'

const fixture = '/tests/screen/fixtures/answer.html'

for (const [name, expected] of [
  ['empty', '질문을 보낸 뒤 확인 결과'],
  ['answered', '합성 화면 검사 문장입니다.'],
  ['clarification', '추가로 알려 주세요'],
  ['missing', '공식 근거를 충분히 찾지 못했습니다'],
  ['conflict', '근거가 서로 달라'],
  ['historical', '현재 법률로 바꾸어 답하지 않습니다'],
  ['outside', '지원 범위 밖입니다'],
]) {
  test(`answer state ${name} is explicit`, async ({ page }) => {
    await page.goto(`${fixture}?case=${name}`)
    await expect(
      page.getByText('화면 검사 예시입니다. 실제 답변이 아닙니다.'),
    ).toBeVisible()
    await expect(page.getByText(expected, { exact: false })).toBeVisible()
    if (name === 'historical')
      await expect(page.locator('time')).toHaveAttribute(
        'datetime',
        '2020-03-01',
      )
    if (name !== 'answered') await expect(page.getByRole('link')).toHaveCount(0)
  })
}

test('renders model text as text and links only to the official document', async ({
  page,
}) => {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  await page.goto(`${fixture}?case=answered`)
  await expect(
    page.getByText('<script>예시는 실행되지 않습니다.</script>', {
      exact: false,
    }),
  ).toBeVisible()
  const link = page.getByRole('link', { name: /출처 1/ })
  await expect(link).toHaveCount(1)
  await expect(link).toHaveAttribute('href', /^https:\/\/www\.law\.go\.kr\//)
  await expect(link).toHaveAttribute('rel', 'noopener noreferrer')
  await link.focus()
  await expect(link).toBeFocused()
  expect(errors).toEqual([])
  for (const width of [280, 375, 768]) {
    await page.setViewportSize({ width, height: 812 })
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    ).toBe(true)
  }
})
