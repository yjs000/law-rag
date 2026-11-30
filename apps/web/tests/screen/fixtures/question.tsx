// A controlled test callback; no network, models or production entry point.
import { useState } from 'react'
import { createRoot } from 'react-dom/client'
import { ApiError } from '../../../src/api/http.ts'
import type { QuestionRequest } from '../../../src/api/questions.ts'
import { QuestionForm } from '../../../src/components/QuestionForm.tsx'

export function Fixture() {
  const [count, setCount] = useState(0)
  const [last, setLast] = useState<QuestionRequest | null>(null)
  const [finish, setFinish] = useState<(() => void) | null>(null)
  async function submit(value: QuestionRequest) {
    setCount((previous) => previous + 1)
    setLast(value)
    await new Promise<void>((resolve) => setFinish(() => resolve))
    if (new URLSearchParams(location.search).has('fail')) {
      throw new ApiError('rate_limited', {
        retryable: true,
        retryAfterSeconds: 3,
      })
    }
  }
  return (
    <main>
      <h1>질문 입력 검사</h1>
      <p>화면 검사 예시입니다. 실제 질문을 전송하지 않습니다.</p>
      <QuestionForm onSubmit={submit} />
      <output aria-label="제출 횟수">{count}</output>
      <pre data-testid="last">{JSON.stringify(last)}</pre>
      {finish ? (
        <button
          onClick={() => {
            finish()
            setFinish(null)
          }}
        >
          검사 완료
        </button>
      ) : null}
    </main>
  )
}
createRoot(document.getElementById('root')!).render(<Fixture />)
