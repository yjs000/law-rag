import { QuestionForm } from './components/QuestionForm'
import { AnswerView } from './components/AnswerView'
import { ConnectionPanel } from './components/ConnectionPanel'

export default function App() {
  return (
    <>
      <a className="skip-link" href="#main-content">
        본문으로 이동
      </a>
      <main id="main-content" tabIndex={-1}>
        <p className="eyebrow">내부 개발·평가용</p>
        <h1>태양광 법률 안내</h1>
        <p>공식 근거를 확인할 수 있는 법률정보 서비스를 준비하고 있습니다.</p>
        <p>아직 질문과 답변 기능은 제공하지 않습니다.</p>
        <QuestionForm />
        <AnswerView answer={null} />
        <ConnectionPanel />
      </main>
    </>
  )
}
