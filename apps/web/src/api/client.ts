// Centralized API client. The UI never holds provider credentials: it only
// calls this backend. By default requests go to the page's own origin and the
// Vite dev server proxies /api to the API (see vite.config.ts); set
// VITE_API_URL to call an API on another origin instead (CORS_ORIGINS on the API).
import type {
  BatchJob,
  BatchPage,
  Conversation,
  ConversationPage,
  CreateBatch,
  Execution,
  ExecutionPage,
  ExecutionRequest,
  ExecutionStats,
  ExecutionStatus,
  FilePreview,
  Health,
  PlanDraft,
  ProjectDetail,
  ProjectPage,
  ProjectSummary,
  ProviderInfo,
  SystemSettings,
  WorkspaceListing,
} from './types'

export const API_BASE = (import.meta.env.VITE_API_URL ?? '').replace(/\/$/, '')
const ORCH = '/api/v1/orchestrator'

export class ApiError extends Error {
  readonly status: number
  readonly code: string

  constructor(status: number, code: string, message: string) {
    super(message)
    this.status = status
    this.code = code
  }
}

interface ValidationItem {
  loc?: (string | number)[]
  msg?: string
}

function errorFrom(status: number, body: unknown): ApiError {
  if (body && typeof body === 'object') {
    const b = body as { error?: { code?: string; message?: string }; detail?: unknown }
    if (b.error?.message) return new ApiError(status, b.error.code ?? 'error', b.error.message)
    if (Array.isArray(b.detail)) {
      const msg = (b.detail as ValidationItem[])
        .map((d) => `${(d.loc ?? []).filter((p) => p !== 'body').join('.')}: ${d.msg ?? 'invalid'}`)
        .join('; ')
      return new ApiError(status, 'validation_error', msg || 'Invalid request.')
    }
    if (typeof b.detail === 'string') return new ApiError(status, 'error', b.detail)
  }
  return new ApiError(status, 'http_error', `Request failed with HTTP ${status}.`)
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response: Response
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...init,
      headers: init.body ? { 'Content-Type': 'application/json', ...init.headers } : init.headers,
    })
  } catch (err) {
    if (err instanceof DOMException && err.name === 'AbortError') throw err
    throw new ApiError(0, 'network_error', 'Cannot reach the API. Is the backend running?')
  }
  const text = await response.text()
  let body: unknown = null
  if (text) {
    try {
      body = JSON.parse(text)
    } catch {
      body = null
    }
  }
  if (!response.ok) throw errorFrom(response.status, body)
  return body as T
}

const post = <T>(path: string, body?: unknown, signal?: AbortSignal) =>
  request<T>(path, { method: 'POST', body: body === undefined ? undefined : JSON.stringify(body), signal })
const patch = <T>(path: string, body: unknown) => request<T>(path, { method: 'PATCH', body: JSON.stringify(body) })

/** Whose workspace: one execution's project (via the execution) or a project directly. */
export type FileScope = 'executions' | 'projects'
const filesBase = (scope: FileScope, id: string) =>
  scope === 'executions' ? `${ORCH}/executions/${encodeURIComponent(id)}/files` : `/api/v1/projects/${encodeURIComponent(id)}/files`
const CHAT = '/api/v1/chat/conversations'
const BATCH = '/api/v1/batch/jobs'

const q = (params: Record<string, string | number | undefined>) => {
  const s = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== '') s.set(k, String(v))
  const str = s.toString()
  return str ? `?${str}` : ''
}

const del = <T>(path: string) => request<T>(path, { method: 'DELETE' })

export const api = {
  health: (signal?: AbortSignal) => request<Health>('/health', { signal }),
  providers: (signal?: AbortSignal) => request<ProviderInfo[]>('/api/v1/models/providers', { signal }),
  settings: (signal?: AbortSignal) => request<SystemSettings>('/api/v1/system/settings', { signal }),
  stats: (signal?: AbortSignal) => request<ExecutionStats>(`${ORCH}/stats`, { signal }),

  createPlan: (body: ExecutionRequest, signal?: AbortSignal) => post<PlanDraft>(`${ORCH}/plans`, body, signal),
  startFromPlan: (planId: string) => post<Execution>(`${ORCH}/executions`, { plan_id: planId }),
  startDirect: (body: ExecutionRequest) => post<Execution>(`${ORCH}/executions`, body),
  cancel: (id: string) => post<Execution>(`${ORCH}/executions/${encodeURIComponent(id)}/cancel`),
  /** Finished runs only (409 while running). Deleting a project's last run deletes the project. */
  deleteExecution: (id: string) => del<null>(`${ORCH}/executions/${encodeURIComponent(id)}`),

  executions: (opts: { status?: ExecutionStatus[]; limit?: number; offset?: number }, signal?: AbortSignal) =>
    request<ExecutionPage>(
      `${ORCH}/executions${q({ status: opts.status?.join(','), limit: opts.limit, offset: opts.offset })}`,
      { signal },
    ),
  execution: (id: string, signal?: AbortSignal) =>
    request<Execution>(`${ORCH}/executions/${encodeURIComponent(id)}`, { signal }),
  files: (scope: FileScope, id: string, signal?: AbortSignal) =>
    request<WorkspaceListing>(filesBase(scope, id), { signal }),
  fileContent: (scope: FileScope, id: string, path: string, signal?: AbortSignal) =>
    request<FilePreview>(`${filesBase(scope, id)}/content${q({ path })}`, { signal }),
  downloadUrl: (scope: FileScope, id: string, path: string) => `${API_BASE}${filesBase(scope, id)}/download${q({ path })}`,

  projects: (opts: { limit?: number; offset?: number }, signal?: AbortSignal) =>
    request<ProjectPage>(`/api/v1/projects${q({ limit: opts.limit, offset: opts.offset })}`, { signal }),
  project: (id: string, signal?: AbortSignal) =>
    request<ProjectDetail>(`/api/v1/projects/${encodeURIComponent(id)}`, { signal }),
  renameProject: (id: string, name: string) => patch<ProjectSummary>(`/api/v1/projects/${encodeURIComponent(id)}`, { name }),
  deleteProject: (id: string) => del<null>(`/api/v1/projects/${encodeURIComponent(id)}`),
  deleteAllProjects: () => del<{ deleted: number; skipped_active: number }>('/api/v1/projects'),
  deleteProjectFile: (id: string, path: string) =>
    del<null>(`/api/v1/projects/${encodeURIComponent(id)}/files?path=${encodeURIComponent(path)}`),

  conversations: (signal?: AbortSignal) => request<ConversationPage>(`${CHAT}?limit=100`, { signal }),
  conversation: (id: string, signal?: AbortSignal) => request<Conversation>(`${CHAT}/${encodeURIComponent(id)}`, { signal }),
  createConversation: (body: { provider: string; model: string; project_id?: string | null; instructions?: string }) =>
    post<Conversation>(CHAT, body),
  updateConversation: (
    id: string,
    body: { title?: string; provider?: string; model?: string; project_id?: string | null; instructions?: string },
  ) => patch<Conversation>(`${CHAT}/${encodeURIComponent(id)}`, body),
  deleteConversation: (id: string) => del<null>(`${CHAT}/${encodeURIComponent(id)}`),
  deleteAllConversations: () => del<{ deleted: number; skipped_busy: number }>(CHAT),
  // batch
  batchJobs: (signal?: AbortSignal) => request<BatchPage>(`${BATCH}`, { signal }),
  batchJob: (id: string, signal?: AbortSignal) => request<BatchJob>(`${BATCH}/${encodeURIComponent(id)}`, { signal }),
  createBatch: (body: CreateBatch) => post<BatchJob>(BATCH, body),
  cancelBatch: (id: string) => post<BatchJob>(`${BATCH}/${encodeURIComponent(id)}/cancel`),
  resumeBatch: (id: string) => post<BatchJob>(`${BATCH}/${encodeURIComponent(id)}/resume`),
  deleteBatch: (id: string) => del<void>(`${BATCH}/${encodeURIComponent(id)}`),
  deleteAllBatches: () => del<{ deleted: number; skipped_active: number }>(BATCH),
  batchResultUrl: (id: string) => `${API_BASE}${BATCH}/${encodeURIComponent(id)}/result`,
  sendMessage: (id: string, content: string) =>
    post<Conversation>(`${CHAT}/${encodeURIComponent(id)}/messages`, { content }),
  streamMessage,
}

/**
 * Send a chat message and receive the reply as it is generated (server-sent
 * events over a POST). ``onDelta`` gets each new piece of text; resolves with the
 * saved conversation. Aborting ``signal`` stops generation (the server keeps the
 * partial reply, marked stopped) and rejects with an AbortError.
 */
async function streamMessage(
  id: string,
  content: string,
  onDelta: (text: string) => void,
  signal?: AbortSignal,
): Promise<Conversation> {
  let response: Response
  try {
    response = await fetch(`${API_BASE}${CHAT}/${encodeURIComponent(id)}/messages/stream`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
      body: JSON.stringify({ content }),
      signal,
    })
  } catch (err) {
    if (err instanceof DOMException && err.name === 'AbortError') throw err
    throw new ApiError(0, 'network_error', 'Cannot reach the API. Is the backend running?')
  }
  if (!response.ok || !response.body) {
    const body: unknown = await response.json().catch(() => null)
    throw errorFrom(response.status, body)
  }

  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
  let buffer = ''
  for (;;) {
    let chunk: ReadableStreamReadResult<string>
    try {
      chunk = await reader.read()
    } catch (err) {
      if (err instanceof DOMException && err.name === 'AbortError') throw err
      throw new ApiError(0, 'network_error', 'The connection was lost while the reply was streaming.')
    }
    if (chunk.done) break
    buffer += chunk.value.replace(/\r\n/g, '\n')
    let end: number
    while ((end = buffer.indexOf('\n\n')) >= 0) {
      const block = buffer.slice(0, end)
      buffer = buffer.slice(end + 2)
      let event = 'message'
      const data: string[] = []
      for (const line of block.split('\n')) {
        if (line.startsWith('event:')) event = line.slice(6).trim()
        else if (line.startsWith('data:')) data.push(line.slice(5).trimStart())
      }
      if (!data.length) continue
      const payload: unknown = JSON.parse(data.join('\n'))
      if (event === 'delta') onDelta((payload as { text: string }).text)
      else if (event === 'done') return payload as Conversation
      else if (event === 'error') throw errorFrom(502, payload)
    }
  }
  throw new ApiError(0, 'stream_incomplete', 'The reply stream ended unexpectedly.')
}
