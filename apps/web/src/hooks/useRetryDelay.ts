import { useEffect, useState } from 'react'
import type { ApiError } from '../api/http.ts'

/** A UI wait only; shared budgets remain the server's responsibility. */
export function useRetryDelay(error: ApiError | null): number {
  const deadline = error?.retryNotBeforeMs
  const [clock, setClock] = useState(() => ({ deadline, nowMs: Date.now() }))
  useEffect(() => {
    if (deadline === undefined) return
    const target = deadline
    let timer: ReturnType<typeof setTimeout> | undefined
    function tick() {
      const nowMs = Date.now()
      setClock({ deadline: target, nowMs })
      const remaining = target - nowMs
      if (remaining > 0) schedule(remaining)
    }
    function schedule(remaining: number) {
      timer = setTimeout(
        tick,
        Math.max(0, Math.min(remaining, remaining > 60_000 ? 60_000 : 1000)),
      )
    }
    // This also corrects an already-expired cached error without render side effects.
    schedule(target - Date.now())
    return () => clearTimeout(timer)
  }, [deadline])
  const nowMs =
    clock.deadline === deadline ? clock.nowMs : (error?.receivedAtMs ?? 0)
  return deadline === undefined
    ? 0
    : Math.max(0, Math.ceil((deadline - nowMs) / 1000))
}
