import type {
  ApiError,
  CreateSessionRequest,
  CreateSessionResponse,
  FileView,
  InsightsResponse,
  NoteDaysResponse,
  NoteResponse,
  SessionsResponse,
  ThemeResponse,
  WorkspacesResponse,
} from './shared/types'
import type { Marks } from './shared/marks'
import { getToken } from './token'

export type ApiResult<T> =
  | { kind: 'ok'; data: T }
  | { kind: 'unauthorized' }
  | { kind: 'unreachable'; message: string }
  | { kind: 'network'; message: string }
  | { kind: 'error'; message: string; status?: number; body?: unknown }

export async function fetchJson<T>(path: string, init: { method?: string; body?: unknown } = {}): Promise<ApiResult<T>> {
  let res: Response
  const headers: Record<string, string> = { Authorization: `Bearer ${getToken() ?? ''}` }
  const raw = init.body instanceof Blob
  if (init.body !== undefined) headers['Content-Type'] = raw ? 'application/octet-stream' : 'application/json'
  try {
    res = await fetch(path, {
      method: init.method ?? 'GET',
      headers,
      ...(init.body === undefined ? {} : { body: raw ? (init.body as Blob) : JSON.stringify(init.body) }),
    })
  } catch {
    return { kind: 'network', message: 'devbox web server not reachable' }
  }
  if (res.status === 401) return { kind: 'unauthorized' }
  const body = (await res.json().catch(() => null)) as (T & ApiError) | null
  if (res.status === 502) return { kind: 'unreachable', message: body?.message ?? 'remote unreachable' }
  if (!res.ok) return { kind: 'error', message: body?.message ?? `request failed (${res.status})`, status: res.status, body }
  if (body === null) return { kind: 'error', message: 'invalid response' }
  return { kind: 'ok', data: body }
}

export const EXPIRED = "this tab's link expired — run devbox web for a fresh one"
export const SERVER_DOWN = "the dashboard server isn't answering — run devbox web"

export function explain(result: ApiResult<unknown>): string {
  if (result.kind === 'ok') return ''
  if (result.kind === 'unauthorized') return EXPIRED
  if (result.kind === 'network') return SERVER_DOWN
  return result.message
}

export function retriable(result: ApiResult<unknown>): boolean {
  return result.kind === 'network' || result.kind === 'unreachable' || (result.kind === 'error' && (result.status ?? 500) >= 500)
}

export function getSessions(): Promise<ApiResult<SessionsResponse>> {
  return fetchJson<SessionsResponse>('/api/sessions')
}

export function getInsights(): Promise<ApiResult<InsightsResponse>> {
  return fetchJson<InsightsResponse>('/api/insights')
}

export function getWorkspaces(): Promise<ApiResult<WorkspacesResponse>> {
  return fetchJson<WorkspacesResponse>('/api/workspaces')
}

export function createSession(body: CreateSessionRequest): Promise<ApiResult<CreateSessionResponse>> {
  return fetchJson<CreateSessionResponse>('/api/sessions', { method: 'POST', body })
}

export function reviveSession(body: { name: string; path: string; agent: 'cc' | 'codex' | 'shell' }): Promise<ApiResult<{ name: string; state: 'created' | 'exists' }>> {
  return fetchJson<{ name: string; state: 'created' | 'exists' }>('/api/sessions/revive', { method: 'POST', body })
}

export function getMarks(): Promise<ApiResult<Marks>> {
  return fetchJson<Marks>('/api/marks')
}

export function postMarks(body: Marks): Promise<ApiResult<Marks>> {
  return fetchJson<Marks>('/api/marks', { method: 'POST', body })
}

export function getTheme(): Promise<ApiResult<ThemeResponse>> {
  return fetchJson<ThemeResponse>('/api/theme')
}

export function getNoteDays(): Promise<ApiResult<NoteDaysResponse>> {
  return fetchJson<NoteDaysResponse>('/api/notes')
}

export function getNote(day: string): Promise<ApiResult<NoteResponse>> {
  return fetchJson<NoteResponse>(`/api/notes/${day}`)
}

export function putNote(day: string, text: string, base: string): Promise<ApiResult<{ version: string }>> {
  return fetchJson<{ version: string }>(`/api/notes/${day}`, { method: 'PUT', body: { text, base } })
}

export function getFile(session: string, path: string): Promise<ApiResult<FileView>> {
  return fetchJson<FileView>(`/api/file?${new URLSearchParams({ session, path }).toString()}`)
}

export function openFile(session: string, path: string): Promise<ApiResult<{ opened: string; revealed: boolean }>> {
  return fetchJson<{ opened: string; revealed: boolean }>('/api/file/open', { method: 'POST', body: { session, path } })
}

export async function uploadFile(session: string, file: File): Promise<ApiResult<{ path: string }>> {
  const result = await fetchJson<{ path?: unknown }>(`/api/upload?${new URLSearchParams({ session, name: file.name }).toString()}`, { method: 'POST', body: file })
  if (result.kind !== 'ok') return result
  const { path } = result.data
  return typeof path === 'string' && path.startsWith('/') ? { kind: 'ok', data: { path } } : { kind: 'error', message: 'unexpected reply' }
}
