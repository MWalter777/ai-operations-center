import type { ProviderInfo } from './api/types'
import { providerState } from './lib'
import { modelsFor, rememberModel, type ModelChoice } from './prefs'

export function ModelPicker({
  providers,
  value,
  onChange,
  compact = false,
  showErrors = false,
}: {
  providers: ProviderInfo[] | undefined
  value: ModelChoice
  onChange: (next: ModelChoice) => void
  compact?: boolean
  showErrors?: boolean
}) {
  const provider = providers?.find((p) => p.name === value.provider)
  const models = modelsFor(provider)
  const change = (next: ModelChoice) => {
    onChange(next)
    rememberModel(next)
  }
  const chooseProvider = (name: string) => {
    const p = providers?.find((x) => x.name === name)
    const options = modelsFor(p)
    change({ provider: name, model: options.includes(value.model) ? value.model : (options[0] ?? '') })
  }

  return (
    <div className={compact ? 'picker compact' : 'form-row'}>
      <label className="field">
        {!compact && <span>Provider</span>}
        <select value={value.provider} onChange={(e) => chooseProvider(e.target.value)} aria-label="Provider">
          {!provider && <option value={value.provider}>{value.provider}</option>}
          {(providers ?? []).map((p) => (
            <option key={p.name} value={p.name}>
              {p.label} — {providerState(p).label}
            </option>
          ))}
        </select>
      </label>
      <label className="field">
        {!compact && <span>Model</span>}
        <input
          list={`models-${value.provider}`}
          value={value.model}
          placeholder="model id"
          aria-label="Model"
          onChange={(e) => change({ provider: value.provider, model: e.target.value })}
        />
        <datalist id={`models-${value.provider}`}>
          {models.map((m) => (
            <option key={m} value={m} />
          ))}
        </datalist>
        {showErrors && !value.model.trim() && <span className="bad small">Enter a model id.</span>}
      </label>
    </div>
  )
}

/** Plain-language warnings about the chosen provider. */
export function ProviderNotes({ provider, forAgents }: { provider: ProviderInfo | undefined; forAgents: boolean }) {
  if (!provider) return null
  const state = providerState(provider)
  if (provider.kind === 'demo')
    return (
      <div className="alert alert-warn">
        <div>
          <strong>Demo provider.</strong> <code>mock</code> returns fixed, canned answers.{' '}
          {forAgents ? 'It does not reason, call tools or write files.' : 'It does not reason; replies are placeholders.'}{' '}
          Choose a real model for actual work.
        </div>
      </div>
    )
  if (state.tone === 'muted')
    return (
      <div className="alert alert-warn">
        <div>
          <strong>{provider.label} is not configured.</strong> Set{' '}
          {provider.required_env.map((e) => (
            <code key={e}>{e} </code>
          ))}
          in <code>.env</code> and run <code>docker compose up -d api</code>.
        </div>
      </div>
    )
  if (provider.reachable === false)
    return (
      <div className="alert alert-warn">
        <div>
          <strong>{provider.label} is unreachable.</strong> Is the <code>ollama</code> service running?
        </div>
      </div>
    )
  if (forAgents && !provider.supports_tools)
    return (
      <div className="alert alert-info">
        <div>
          {provider.label} has no tool calling: agents answer in text only. No files are written and no tests run.
          Use Anthropic or OpenAI for agents that edit files.
        </div>
      </div>
    )
  return null
}
