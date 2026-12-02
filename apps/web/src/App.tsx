import { QuestionPage } from './components/QuestionPage'
import { ConversationWorkspace } from './components/ConversationWorkspace'
import { publicEnv } from './config/public-env'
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
        <p>태양광 설치·자가사용·전기 판매에 관해 궁금한 점을 적어 주세요.</p>
        {publicEnv.apiBaseUrl ? (
          <ConversationWorkspace baseUrl={publicEnv.apiBaseUrl} />
        ) : (
          <QuestionPage />
        )}
        {import.meta.env.DEV ? <ConnectionPanel /> : null}
      </main>
    </>
  )
}
