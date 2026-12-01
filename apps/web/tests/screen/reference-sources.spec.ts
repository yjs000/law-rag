import { expect, test } from '@playwright/test'
import { referenceSourceDetail } from '../fixtures/reference-source.ts'

test.use({ hasTouch: true })

const fixture = '/tests/screen/fixtures/reference.html'
const endpoint = 'http://127.0.0.1:8000/sources/**'

for (const [mode, kind, label] of [
  ['rule', 'administrative_rule', '행정규칙'],
  ['faq', 'agency_guidance', '공식 안내'],
  ['notice', 'agency_notice', '사업 공고'],
] as const)
  test(`${kind} uses actual dates, type and official link without invented law details`, async ({
    page,
  }) => {
    await page.route(endpoint, (route) =>
      route.fulfill({ json: referenceSourceDetail(kind) }),
    )
    await page.goto(`${fixture}?case=${mode}`)
    await expect(
      page.getByText('합성 화면 예시이며 실제 법률 답변이 아닙니다.'),
    ).toBeVisible()
    const origin = page.getByRole('button', {
      name: mode === 'notice' ? '이전 공고 출처 확인' : /출처 1/,
    })
    await origin.click()
    const dialog = page.getByRole('dialog')
    await expect(dialog.getByText(label, { exact: true })).toBeVisible()
    await expect(dialog.getByRole('status')).toHaveText(
      '보관된 공식 자료의 인용과 버전을 확인했습니다.',
    )
    await expect(dialog.locator('blockquote')).toHaveText('합성 참조 원문😀')
    const link = dialog.getByRole('link', { name: /공식 .* 원문 보기/ })
    await expect(link).toHaveAttribute(
      'href',
      referenceSourceDetail(kind).item.evidence.source_url,
    )
    await expect(link).toHaveAttribute('rel', 'noopener noreferrer')
    if (mode === 'rule') {
      await expect(
        dialog.getByText('자료 시행일', { exact: true }),
      ).toBeVisible()
      await expect(dialog.locator('time[datetime="2025-12-24"]')).toBeVisible()
      await expect(dialog.getByRole('heading', { level: 3 })).toContainText(
        '제1조',
      )
    } else {
      await expect(
        dialog.getByText('자료 시행일', { exact: true }),
      ).toHaveCount(0)
      await expect(dialog.getByRole('heading', { level: 3 })).not.toContainText(
        '제1조',
      )
      await expect(
        dialog.getByText('확인일은 자료를 조회한 날짜이며 적용일이 아닙니다.'),
      ).toBeVisible()
      if (mode === 'notice') {
        await expect(
          dialog.getByText('접수 종료', { exact: true }),
        ).toBeVisible()
        await expect(
          dialog.locator('time[datetime="2026-03-17"]'),
        ).toBeVisible()
        await expect(
          dialog.getByText('첨부 내용은 확인하지 않았습니다.', {
            exact: false,
          }),
        ).toBeVisible()
      } else {
        await expect(
          dialog.locator('time[datetime="2024-08-22"]'),
        ).toBeVisible()
        await expect(dialog.getByText('항목 기준일')).toBeVisible()
      }
    }
    if (mode === 'rule') {
      await dialog.getByText('자료 정보 더보기').click()
      await expect(
        dialog.getByText(referenceSourceDetail(kind).item.evidence.version, {
          exact: true,
        }),
      ).toBeVisible()
      await expect(dialog.getByText('33702', { exact: true })).toBeVisible()
    } else {
      await expect(dialog.getByText('자료 정보 더보기')).toHaveCount(0)
      await expect(dialog.getByText('자료 식별 번호')).toHaveCount(0)
    }
    await page.keyboard.press('Escape')
    await expect(dialog).toHaveCount(0)
    await expect(origin).toBeFocused()
  })

test('changed reference date is rejected while the selected quote and official URL survive; retry recovers', async ({
  page,
}) => {
  let calls = 0
  await page.route(endpoint, (route) => {
    const detail = referenceSourceDetail('agency_guidance')
    if (++calls === 1) detail.item.evidence.item_reference_day = '2026-02-25'
    return route.fulfill({ json: detail })
  })
  await page.goto(`${fixture}?case=faq`)
  await page.getByRole('button', { name: /출처 1/ }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByRole('alert')).toContainText('그대로 남아 있습니다')
  await expect(dialog.locator('blockquote')).toHaveText('합성 참조 원문😀')
  await expect(dialog.locator('time[datetime="2024-08-22"]')).toBeVisible()
  await dialog.getByRole('button', { name: '원문 정보 다시 확인' }).click()
  await expect(dialog.getByRole('status')).toHaveText(
    '보관된 공식 자료의 인용과 버전을 확인했습니다.',
  )
  expect(calls).toBe(2)
})

test('long reference titles and quotes fit small touch screens and preserve keyboard close/focus', async ({
  page,
}) => {
  await page.setViewportSize({ width: 280, height: 320 })
  const detail = referenceSourceDetail(
    'agency_guidance',
    '긴 한글 원문😀\n'.repeat(250),
  )
  detail.item.evidence.title = '긴한글제목'.repeat(100)
  await page.route(endpoint, (route) => route.fulfill({ json: detail }))
  await page.goto(`${fixture}?case=long`)
  const origin = page.getByRole('button', { name: /출처 1/ })
  await origin.click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByRole('button', { name: '원문 닫기' })).toBeFocused()
  expect(
    await dialog.evaluate(
      (element) => element.scrollWidth <= element.clientWidth,
    ),
  ).toBe(true)
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true)
  for (let count = 0; count < 7; count++) {
    await page.keyboard.press('Tab')
    expect(
      await page.evaluate(() =>
        Boolean(document.activeElement?.closest('dialog')),
      ),
    ).toBe(true)
  }
  await expect(dialog.getByText('자료 정보 더보기')).toHaveCount(0)
  await dialog.getByRole('button', { name: '원문 닫기' }).tap()
  await expect(origin).toBeFocused()
  await origin.tap()
  await page.keyboard.press('Escape')
  await expect(origin).toBeFocused()
})
