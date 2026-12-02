/// <reference types="vite/client" />
// Existing stateless question transport remains independently testable beside the saved workspace.
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import '../../../src/index.css'
import { QuestionPage } from '../../../src/components/QuestionPage.tsx'

createRoot(document.getElementById('root')!).render(
  <QueryClientProvider client={new QueryClient()}>
    <main>
      <h1>태양광 법률 안내</h1>
      <QuestionPage />
    </main>
  </QueryClientProvider>,
)
