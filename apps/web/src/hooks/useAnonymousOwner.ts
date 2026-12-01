import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { currentOwner } from '../api/conversations.ts'
import {
  credentialChanged,
  ensureCredential,
  readCredential,
} from '../api/conversation-session.ts'
import { ApiError } from '../api/http.ts'

export function useAnonymousOwner(baseUrl: string) {
  const client = useQueryClient()
  const [initial] = useState(() => {
    try {
      return {
        credential: readCredential(baseUrl),
        error: null as ApiError | null,
      }
    } catch {
      return { credential: null, error: new ApiError('browser_storage') }
    }
  })
  const [credential, setCredential] = useState(initial.credential)
  const [storageError, setStorageError] = useState(initial.error)
  const [epoch, setEpoch] = useState(0)
  const pending = useRef<string | null>(null)
  const token = useRef(credential)
  useEffect(() => {
    token.current = credential
  }, [credential])
  const owner = useQuery({
    queryKey: ['anonymous-owner', baseUrl, epoch],
    queryFn: ({ signal }) => currentOwner(baseUrl, credential!, signal),
    enabled: credential !== null,
    retry: false,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  })
  useEffect(() => {
    function changed(event: StorageEvent) {
      if (!credentialChanged(baseUrl, event)) return
      pending.current = null
      void client.cancelQueries({ predicate: (q) => q.queryKey[1] === baseUrl })
      client.removeQueries({ predicate: (q) => q.queryKey[1] === baseUrl })
      try {
        const value = readCredential(baseUrl)
        token.current = value
        setCredential(value)
        setStorageError(null)
      } catch {
        token.current = null
        setCredential(null)
        setStorageError(new ApiError('browser_storage'))
      }
      setEpoch((value) => value + 1)
    }
    window.addEventListener('storage', changed)
    return () => window.removeEventListener('storage', changed)
  }, [baseUrl, client])

  async function forNewConversation() {
    const value = await ensureCredential(baseUrl, pending)
    const ownerId = await currentOwner(baseUrl, value)
    token.current = value
    setCredential(value)
    setStorageError(null)
    client.setQueryData(['anonymous-owner', baseUrl, epoch], ownerId)
    return { credential: value, ownerId }
  }
  return { credential, owner, storageError, forNewConversation, token }
}
