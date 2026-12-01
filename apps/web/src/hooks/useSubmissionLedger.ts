import { useMemo, useSyncExternalStore } from 'react'
import type { ConversationAccess } from '../api/conversations.ts'
import { ApiError } from '../api/http.ts'
import {
  ledgerSnapshot,
  parseLedgerSnapshot,
  SUBMISSION_EVENT,
} from '../api/submission-ledger.ts'

function subscribe(listener: () => void) {
  window.addEventListener(SUBMISSION_EVENT, listener)
  window.addEventListener('storage', listener)
  return () => {
    window.removeEventListener(SUBMISSION_EVENT, listener)
    window.removeEventListener('storage', listener)
  }
}
export function useSubmissionLedger(
  access: ConversationAccess,
  baseUrl: string,
) {
  const raw = useSyncExternalStore(subscribe, () =>
    ledgerSnapshot(access, baseUrl),
  )
  return useMemo(() => {
    try {
      const entry = parseLedgerSnapshot(raw)
      return { entry, error: null }
    } catch {
      return { entry: null, error: new ApiError('browser_storage') }
    }
  }, [raw])
}
