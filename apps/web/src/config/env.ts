export interface PublicEnv {
  apiBaseUrl: string | undefined
  supabaseUrl: string | undefined
  supabasePublishableKey: string | undefined
}

function httpUrl(value: string | undefined, name: string): string | undefined {
  if (!value?.trim()) return undefined
  try {
    const url = new URL(value.trim())
    if (
      !['http:', 'https:'].includes(url.protocol) ||
      url.username ||
      url.password ||
      url.search ||
      url.hash
    ) {
      throw new Error('invalid URL')
    }
    return url.href.replace(/\/$/, '')
  } catch {
    throw new Error(`${name}에는 인증정보 없는 HTTP(S) 주소를 설정하세요.`)
  }
}

function publicSupabaseKey(key: string): boolean {
  if (key.startsWith('sb_publishable_')) return true
  try {
    const payload = key.split('.')[1]
    const claims: unknown = JSON.parse(
      atob(payload.replace(/-/g, '+').replace(/_/g, '/')),
    )
    return (
      typeof claims === 'object' &&
      claims !== null &&
      'role' in claims &&
      claims.role === 'anon'
    )
  } catch {
    return false
  }
}

export function parsePublicEnv(
  values: Readonly<Record<string, string | undefined>>,
  development = false,
): PublicEnv {
  const apiBaseUrl = httpUrl(values.VITE_API_BASE_URL, 'VITE_API_BASE_URL')
  const supabaseUrl = httpUrl(values.VITE_SUPABASE_URL, 'VITE_SUPABASE_URL')
  const key = values.VITE_SUPABASE_PUBLISHABLE_KEY?.trim() || undefined
  if (Boolean(supabaseUrl) !== Boolean(key))
    throw new Error('Supabase 주소와 공개 키는 함께 설정하세요.')
  if (key && !publicSupabaseKey(key))
    throw new Error('VITE_SUPABASE_PUBLISHABLE_KEY에는 공개 키만 설정하세요.')
  return {
    apiBaseUrl:
      apiBaseUrl ?? (development ? 'http://localhost:8000' : undefined),
    supabaseUrl,
    supabasePublishableKey: key,
  }
}
