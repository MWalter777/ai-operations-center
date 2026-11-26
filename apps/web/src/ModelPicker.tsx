import { useState } from 'react'
import type { ProviderInfo } from './api/types'
import { providerState } from './lib'
import { modelsFor, rememberModel, type ModelChoice } from './prefs'

const CUSTOM = '__custom__'

export function ModelPicker({
  providers,
  value,
  onChange,
  compact = false,
  showErrors = false,
  onOpen,
}: {
  providers: ProviderInfo[] | undefined
  value: ModelChoice
  onChange: (next: ModelChoice) => void
  compact?: boolean
  showErrors?: boolean
  /** Called when a dropdown is opened/focused: lets the page refresh the model list. */
  onOpen?: () => void
}) {
  const provider = providers?.find((p) => p.name === value.provider)
  const models = modelsFor(provider)
  // Free-text model id: chosen via "Other model…", or the current model isn't in the list
  // (e.g. a cloud model that isn't suggested). With no list at all, only the text box shows.
  const [editing, setEditing] = useState(false)
  const custom = models.length === 0 || editing || (value.model !== '' && !models.includes(value.model))
  const change = (next: ModelChoice) => {
    onChange(next)
    rememberModel(next)
  }
  const chooseProvider = (name: string) => {
    setEditing(false)
    const p = providers?.find((x) => x.name === name)
    const options = modelsFor(p)
    change({ provider: name, model: options.includes(value.model) ? value.model : (options[0] ?? '') })
  }

  return (
    <div className={compact ? 'picker compact' : 'form-row'}>
      <label className="field">
        {!compact && <span>Provider</span>}
        <select value={value.provider} onChange={(e) => chooseProvider(e.target.value)} onFocus={onOpen} aria-label="Provider">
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
        {models.length > 0 && (
          <select
            aria-label="Model"
            onFocus={onOpen}
            value={custom ? CUSTOM : value.model}
            onChange={(e) => {
              if (e.target.value === CUSTOM) {
                setEditing(true)
              } else {
                setEditing(false)
                change({ provider: value.provider, model: e.target.value })
              }
            }}
          >
            {models.map((m) => (
              <option key={m} value={m}>
                {m}
              </option>
            ))}
            <option value={CUSTOM}>{provider?.kind === 'local' ? 'Other model (pull it first)…' : 'Other model…'}</option>
          </select>
        )}
        {custom && (
          <input
            value={value.model}
            placeholder="model id"
            aria-label="Model id"
            autoFocus={editing}
            onChange={(e) => change({ provider: value.provider, model: e.target.value })}
          />
        )}
        {showErrors && !value.model.trim() && <span className="bad small">Enter a model id.</span>}
      </label>
    </div>
  )
}

/** Plain-language warnings about the chosen provider. */
export function ProviderNotes({
  provider,
  forAgents,
  model,
}: {
  provider: ProviderInfo | undefined
  forAgents: boolean
  model?: string
}) {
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
  const toolModels = provider.tool_models
  if (forAgents && provider.supports_tools && toolModels && model && !toolModels.includes(model))
    return (
      <div className="alert alert-info">
        <div>
          <code>{model}</code> has no tool calling: agents answer in text only. No files are written and no tests run.
          {toolModels.length > 0 ? (
            <>
              {' '}
              Pick a model that supports tools, such as <code>{toolModels[0]}</code>.
            </>
          ) : (
            ' Pull a model that supports tools, such as llama3.2.'
          )}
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
