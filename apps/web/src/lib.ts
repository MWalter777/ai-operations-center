import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import type { ProviderInfo } from './api/types'

// --- hash router (no dependency; survives refresh and supports back/forward) ---

function subscribe(cb: () => void) {
  window.addEventListener('hashchange', cb)
  return () => window.removeEventListener('hashchange', cb)
}
const readHash = () => window.location.hash.replace(/^#/, '') || '/'

export interface Route {
  path: string[]
  query: URLSearchParams
}

export function useRoute(): Route {
  const hash = useSyncExternalStore(subscribe, readHash)
  const [p, s = ''] = hash.split('?')
  return { path: p.split('/').filter(Boolean).map(decodeURIComponent), query: new URLSearchParams(s) }
}

export const href = (path: string, query?: Record<string, string | undefined>) => {
  const s = new URLSearchParams()
  for (const [k, v] of Object.entries(query ?? {})) if (v) s.set(k, v)
  const qs = s.toString()
  return `#${path}${qs ? `?${qs}` : ''}`
}

export const navigate = (path: string, query?: Record<string, string | undefined>) => {
  window.location.hash = href(path, query)
}

// --- data loading -----------------------------------------------------------------

export interface Resource<T> {
  data: T | undefined
  error: Error | undefined
  loading: boolean
  reload: () => void
}

interface Options<T> {
  /** Poll every `pollMs` while `keepPolling(data)` is true. */
  pollMs?: number
  keepPolling?: (data: T) => boolean
}

/**
 * Fetch `key` with `fetcher`; refetches when `key` changes. Results for an old key
 * are discarded. Polling stops as soon as `keepPolling` says the data is final.
 */
export function useResource<T>(
  key: string | null,
  fetcher: (signal: AbortSignal) => Promise<T>,
  options: Options<T> = {},
): Resource<T> {
  const [state, setState] = useState<{ key: string | null; data?: T; error?: Error }>({ key: null })
  const [tick, setTick] = useState(0)
  const fetcherRef = useRef(fetcher)
  const optionsRef = useRef(options)
  useEffect(() => {
    fetcherRef.current = fetcher
    optionsRef.current = options
  })

  useEffect(() => {
    if (key === null) return
    const controller = new AbortController()
    let timer: number | undefined
    const run = async () => {
      try {
        const data = await fetcherRef.current(controller.signal)
        if (controller.signal.aborted) return
        setState({ key, data })
        const { pollMs, keepPolling } = optionsRef.current
        if (pollMs && keepPolling?.(data)) timer = window.setTimeout(run, pollMs)
      } catch (err) {
        if (controller.signal.aborted) return
        setState((prev) => ({ key, data: prev.key === key ? prev.data : undefined, error: err as Error }))
        // Keep retrying a live view after transient failures (e.g. API reload).
        if (optionsRef.current.pollMs) timer = window.setTimeout(run, optionsRef.current.pollMs * 2)
      }
    }
    void run()
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [key, tick])

  const current = state.key === key
  return {
    data: current ? state.data : undefined,
    error: current ? state.error : undefined,
    loading: key !== null && !(current && (state.data !== undefined || state.error !== undefined)),
    reload: () => setTick((t) => t + 1),
  }
}

// --- formatting --------------------------------------------------------------------

export const fmtInt = (n: number) => n.toLocaleString('en-US')

export function fmtTokens(n: number) {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`
  if (n >= 10_000) return `${(n / 1000).toFixed(0)}k`
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`
  return String(n)
}

export function fmtDuration(ms: number | null | undefined) {
  if (ms === null || ms === undefined) return '—'
  if (ms < 1000) return `${Math.round(ms)} ms`
  const s = ms / 1000
  if (s < 60) return `${s.toFixed(s < 10 ? 1 : 0)} s`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}m ${Math.round(s % 60)}s`
  return `${Math.floor(m / 60)}h ${m % 60}m`
}

export function fmtBytes(n: number) {
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(2)} MB`
}

export function fmtTime(iso: string | null | undefined) {
  if (!iso) return '—'
  return new Date(iso).toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
}

export function fmtAgo(iso: string | null | undefined) {
  if (!iso) return '—'
  const s = (Date.now() - new Date(iso).getTime()) / 1000
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.floor(s / 60)}m ago`
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`
  return `${Math.floor(s / 86400)}d ago`
}

export const shortId = (id: string) => id.slice(0, 8)

/** Live elapsed time for a running item (re-renders every second). */
export function useNow(active: boolean) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!active) return
    const t = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(t)
  }, [active])
  return now
}

// --- plan structure ----------------------------------------------------------------

/** Group tasks into dependency stages: stage N only depends on stages < N. */
export function computeStages<T extends { id: string; dependencies: string[] }>(tasks: T[]): T[][] {
  const level = new Map<string, number>()
  const byId = new Map(tasks.map((t) => [t.id, t]))
  const visit = (t: T, seen: Set<string>): number => {
    const known = level.get(t.id)
    if (known !== undefined) return known
    if (seen.has(t.id)) return 0 // cycles are rejected server-side; stay safe anyway
    seen.add(t.id)
    const deps = t.dependencies.map((d) => byId.get(d)).filter((d): d is T => !!d)
    const value = deps.length ? Math.max(...deps.map((d) => visit(d, seen))) + 1 : 0
    level.set(t.id, value)
    return value
  }
  tasks.forEach((t) => visit(t, new Set()))
  const stages: T[][] = []
  for (const t of tasks) (stages[level.get(t.id) ?? 0] ??= []).push(t)
  return stages.filter(Boolean)
}

// --- safe browser storage (may be unavailable) ---------------------------------------

export function loadSession<T>(key: string): T | undefined {
  try {
    const raw = window.sessionStorage.getItem(key)
    return raw ? (JSON.parse(raw) as T) : undefined
  } catch {
    return undefined
  }
}

export function saveSession(key: string, value: unknown) {
  try {
    if (value === undefined) window.sessionStorage.removeItem(key)
    else window.sessionStorage.setItem(key, JSON.stringify(value))
  } catch {
    /* storage unavailable: the draft just won't survive a refresh */
  }
}

export function providerState(p: ProviderInfo): { label: string; tone: string } {
  if (p.kind === 'demo') return { label: 'demo', tone: 'warn' }
  if (p.reachable === false) return { label: 'unreachable', tone: 'bad' }
  if (!p.configured) return { label: 'not configured', tone: 'muted' }
  return { label: 'ready', tone: 'ok' }
}
