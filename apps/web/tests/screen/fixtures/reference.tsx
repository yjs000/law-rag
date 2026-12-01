// Test-only synthetic source display; absent from the production entry/build.
import { useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { referenceSourceDetail } from '../../fixtures/reference-source.ts'
import { parseAnswer } from '../../../src/api/answers.ts'
import { AnswerView } from '../../../src/components/AnswerView.tsx'
import { SourceDialog } from '../../../src/components/SourceDialog.tsx'
import '../../../src/index.css'

const mode = new URLSearchParams(location.search).get('case')
const kind =
  mode === 'rule'
    ? 'administrative_rule'
    : mode === 'notice'
      ? 'agency_notice'
      : 'agency_guidance'
const detail = referenceSourceDetail(
  kind,
  mode === 'long' ? '긴 한글 원문😀\n'.repeat(250) : undefined,
)
if (mode === 'long') detail.item.evidence.title = '긴한글제목'.repeat(100)
const queryClient = new QueryClient()

function ReferencePage() {
  const [open, setOpen] = useState(false)
  const trigger = useRef<HTMLButtonElement>(null)
  return (
    <main>
      <h1>출처 종류 화면 검사</h1>
      <p>합성 화면 예시이며 실제 법률 답변이 아닙니다.</p>
      {kind === 'agency_notice' ? (
        <>
          <button ref={trigger} type="button" onClick={() => setOpen(true)}>
            이전 공고 출처 확인
          </button>
          {open ? (
            <SourceDialog
              selection={{ evidence: detail.item.evidence, asOf: detail.as_of }}
              baseUrl="http://127.0.0.1:8000"
              onClose={() => {
                setOpen(false)
                requestAnimationFrame(() => trigger.current?.focus())
              }}
            />
          ) : null}
        </>
      ) : (
        <AnswerView
          answer={parseAnswer({
            request_id: '00000000-0000-4000-8000-000000000001',
            as_of: detail.as_of,
            status: 'answered',
            claims: [
              {
                text: '2024-08-22 당시의 합성 안내입니다.',
                kind: kind === 'administrative_rule' ? 'legal' : 'guidance',
                evidence_ids: [detail.item.evidence.evidence_id],
              },
            ],
            evidence: [detail.item.evidence],
          })}
          apiBaseUrl="http://127.0.0.1:8000"
        />
      )}
    </main>
  )
}
createRoot(document.getElementById('root')!).render(
  <QueryClientProvider client={queryClient}>
    <ReferencePage />
  </QueryClientProvider>,
)
