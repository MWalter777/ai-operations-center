// Per-browser conveniences (remembered model, hand-over of an objective).
// Storage can be unavailable; every access is guarded.
import type { ProviderInfo } from './api/types'
import { loadSession, providerState, saveSession } from './lib'

export interface ModelChoice {
  provider: string
  model: string
}

const MODEL_KEY = 'aoc.model'

export function modelsFor(p: ProviderInfo | undefined): string[] {
  return p?.installed_models ?? p?.suggested_models ?? []
}

/** Last provider/model the user picked anywhere (chat or composer). */
export function rememberedModel(): ModelChoice | undefined {
  try {
    const raw = window.localStorage.getItem(MODEL_KEY)
    return raw ? (JSON.parse(raw) as ModelChoice) : undefined
  } catch {
    return undefined
  }
}

export function rememberModel(choice: ModelChoice) {
  try {
    window.localStorage.setItem(MODEL_KEY, JSON.stringify(choice))
  } catch {
    /* storage unavailable */
  }
}

/** Sensible default: the remembered choice if still usable, else the first ready
 *  real provider (cloud with a key, or Ollama with a model), else the demo. */
export function defaultModel(providers: ProviderInfo[] | undefined): ModelChoice {
  const remembered = rememberedModel()
  if (remembered && providers?.some((p) => p.name === remembered.provider)) return remembered
  const ready = providers?.find((p) => p.kind !== 'demo' && providerState(p).tone === 'ok' && modelsFor(p).length > 0)
  if (ready) return { provider: ready.name, model: modelsFor(ready)[0] }
  return { provider: 'mock', model: 'mock-model' }
}

/** One-shot objective handed over from elsewhere (e.g. "Run this" in chat). */
const PREFILL_KEY = 'aoc.prefill'

export function setPrefill(objective: string, projectId?: string | null) {
  saveSession(PREFILL_KEY, { objective, projectId: projectId ?? null })
}

export function takePrefill(projectId: string | undefined): string | undefined {
  const p = loadSession<{ objective: string; projectId: string | null }>(PREFILL_KEY)
  if (!p || (p.projectId ?? undefined) !== projectId) return undefined
  saveSession(PREFILL_KEY, undefined)
  return p.objective
}
