import { expect, test } from '@playwright/test'

const fixture = '/tests/screen/fixtures/question.html'

test('invalid question and date remain editable with focus and error guidance', async ({
  page,
}) => {
  await page.goto(fixture)
  const question = page.getByRole('textbox', { name: '궁금한 점' })
  await question.fill('😀'.repeat(4001))
  await page.getByRole('button', { name: '질문 보내기' }).click()
  await expect(question).toBeFocused()
  await expect(question).toHaveValue('😀'.repeat(4001))
  await expect(page.getByRole('alert')).toContainText('1~4000자')
  await expect(page.getByLabel('제출 횟수')).toHaveText('0')
  await question.fill('  원래 태양광 질문  ')
  await page.getByText('설치 정보·날짜 추가').click()
  const date = page.getByRole('textbox', { name: '사건이 발생한 날짜' })
  await date.fill('2020-02-30')
  await page.getByRole('button', { name: '질문 보내기' }).click()
  await expect(date).toBeFocused()
  await expect(date).toHaveValue('2020-02-30')
  await expect(question).toHaveValue('  원래 태양광 질문  ')
  await expect(page.getByLabel('제출 횟수')).toHaveText('0')
})

test('synchronous duplicate submission is prevented and success keeps all inputs', async ({
  page,
}) => {
  await page.goto(fixture)
  const question = page.getByRole('textbox', { name: '궁금한 점' })
  await question.fill('  원래 질문😀  ')
  await page.getByText('설치 정보·날짜 추가').click()
  await page
    .getByLabel('설치 목적', { exact: true })
    .selectOption('generation_business')
  await page.getByLabel('지역 (시·군·구)').fill('  서울  ')
  await page.getByLabel('법률을 확인할 기준일').fill('2020-01-01')
  await page.locator('form').evaluate((form) => {
    if (!(form instanceof HTMLFormElement))
      throw new Error('Expected question form')
    form.requestSubmit()
    form.requestSubmit()
  })
  await expect(page.getByRole('button', { name: '확인 중…' })).toBeDisabled()
  await expect(page.getByLabel('제출 횟수')).toHaveText('1')
  await expect(question).toHaveAttribute('readonly', '')
  await page.getByRole('button', { name: '검사 완료' }).click()
  await expect(page.getByRole('button', { name: '질문 보내기' })).toBeEnabled()
  await expect(question).toHaveValue('  원래 질문😀  ')
  const submitted = JSON.parse(await page.getByTestId('last').innerText())
  expect(submitted).toEqual({
    question: '  원래 질문😀  ',
    purpose: 'generation_business',
    region: '  서울  ',
    as_of: '2020-01-01',
    event_date: null,
  })
})

test('failed callback preserves inputs and does not automatically retry', async ({
  page,
}) => {
  await page.clock.install()
  await page.goto(`${fixture}?fail=1`)
  const question = page.getByRole('textbox', { name: '궁금한 점' })
  await question.fill('원래 질문')
  await page.getByRole('button', { name: '질문 보내기' }).click()
  await page.getByRole('button', { name: '검사 완료' }).click()
  await expect(page.getByRole('alert')).toContainText('요청이 많습니다')
  await expect(page.getByRole('timer')).toContainText('3초')
  await expect(question).toHaveValue('원래 질문')
  await question.fill('수정한 원문')
  await expect(
    page.getByRole('button', { name: '잠시 후 다시 시도' }),
  ).toBeDisabled()
  await page.clock.fastForward(3001)
  await expect(page.getByRole('button', { name: '질문 보내기' })).toBeEnabled()
  await expect(question).toHaveValue('수정한 원문')
  await expect(page.getByLabel('제출 횟수')).toHaveText('1')
})
