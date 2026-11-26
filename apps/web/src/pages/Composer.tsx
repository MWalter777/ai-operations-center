import { useState, type FormEvent } from 'react'
import { api } from '../api/client'
import type { ExecutionRequest, PlanDraft, ProjectSummary } from '../api/types'
import { AgentTag, Card, ErrorBox, Spinner } from '../components'
import { computeStages, fmtInt, loadSession, navigate, saveSession, useResource } from '../lib'
import { ModelPicker, ProviderNotes } from '../ModelPicker'
import { defaultModel, takePrefill, type ModelChoice } from '../prefs'

interface Settings {
  maxConcurrency: string
  temperature: string
  maxTokens: string
}

const DEFAULT_SETTINGS: Settings = { maxConcurrency: '', temperature: '0.2', maxTokens: '16000' }

function validate(objective: string, choice: ModelChoice, s: Settings, providerKnown: boolean) {
  const errors: Record<string, string> = {}
  if (!objective.trim()) errors.objective = 'Describe what the agents should do.'
  else if (objective.length > 4000) errors.objective = 'At most 4000 characters.'
  if (!providerKnown) errors.provider = 'Choose an available provider.'
  if (!choice.model.trim()) errors.model = 'Enter a model id.'
  if (s.maxConcurrency) {
    const n = Number(s.maxConcurrency)
    if (!Number.isInteger(n) || n < 1 || n > 10) errors.maxConcurrency = 'Whole number from 1 to 10.'
  }
  const t = Number(s.temperature)
  if (s.temperature === '' || Number.isNaN(t) || t < 0 || t > 2) errors.temperature = 'Between 0 and 2.'
  const m = Number(s.maxTokens)
  if (!Number.isInteger(m) || m < 1 || m > 200000) errors.maxTokens = 'Whole number from 1 to 200000.'
  return errors
}

/**
 * Objective -> plan review -> approve. Without ``project`` it starts a new
 * project; with it, the run continues that project (same workspace, history as context).
 */
export function Composer({ project, layout = 'split' }: { project?: ProjectSummary; layout?: 'split' | 'stacked' }) {
  const scope = project?.project_id ?? 'new'
  const providers = useResource('providers', (s) => api.providers(s), { pollMs: 15000, keepPolling: () => true })
  const [objective, setObjective] = useState<string>(
    () => takePrefill(project?.project_id) ?? loadSession<string>(`aoc.objective.${scope}`) ?? '',
  )
  const [picked, setPicked] = useState<ModelChoice | undefined>(() =>
    project ? { provider: project.last_provider, model: project.last_model } : undefined,
  )
  const [settings, setSettings] = useState<Settings>(() => ({
    ...DEFAULT_SETTINGS,
    ...loadSession<Settings>('aoc.settings'),
  }))
  const [draft, setDraftState] = useState<PlanDraft | undefined>(() => {
    const d = loadSession<PlanDraft>(`aoc.draft.${scope}`)
    return d && new Date(d.expires_at).getTime() > Date.now() ? d : undefined
  })
  const [busy, setBusy] = useState<'plan' | 'start' | 'approve' | null>(null)
  const [error, setError] = useState<Error>()
  const [touched, setTouched] = useState(false)

  const choice = picked ?? defaultModel(providers.data)
  const provider = providers.data?.find((p) => p.name === choice.provider)
  const errors = validate(objective, choice, settings, providers.data === undefined || provider !== undefined)
  const valid = Object.keys(errors).length === 0
  const show = (k: string) => touched && errors[k]

  const updateObjective = (v: string) => {
    setObjective(v)
    saveSession(`aoc.objective.${scope}`, v)
  }
  const updateSettings = (patch: Partial<Settings>) => {
    const next = { ...settings, ...patch }
    setSettings(next)
    saveSession('aoc.settings', next)
  }
  const setDraft = (d: PlanDraft | undefined) => {
    setDraftState(d)
    saveSession(`aoc.draft.${scope}`, d)
  }
  const request = (): ExecutionRequest => ({
    objective: objective.trim(),
    provider: choice.provider,
    model: choice.model.trim(),
    temperature: Number(settings.temperature),
    max_tokens: Number(settings.maxTokens),
    max_concurrency: settings.maxConcurrency ? Number(settings.maxConcurrency) : null,
    project_id: project?.project_id ?? null,
  })

  const generate = async (e: FormEvent) => {
    e.preventDefault()
    setTouched(true)
    if (!valid) return
    setBusy('plan')
    setError(undefined)
    setDraft(undefined)
    try {
      setDraft(await api.createPlan(request()))
    } catch (err) {
      setError(err as Error)
    } finally {
      setBusy(null)
    }
  }

  const start = async (mode: 'approve' | 'start') => {
    setTouched(true)
    if (mode === 'start' && !valid) return
    setBusy(mode)
    setError(undefined)
    try {
      const execution =
        mode === 'approve' && draft ? await api.startFromPlan(draft.plan_id) : await api.startDirect(request())
      setDraft(undefined)
      updateObjective('')
      navigate(`/executions/${execution.execution_id}`)
    } catch (err) {
      if ((err as { code?: string }).code === 'plan_not_found') setDraft(undefined)
      setError(err as Error)
    } finally {
      setBusy(null)
    }
  }

  const blocked = project?.active
  return (
    <div className={layout === 'split' ? 'grid-new' : 'stack'}>
      <Card title={project ? 'Continue this project' : 'Objective'}>
        <form onSubmit={generate} className="form" noValidate>
          {blocked && (
            <div className="alert alert-info">
              <div>A run is in progress in this project. You can start the next one when it finishes.</div>
            </div>
          )}
          <label className="field">
            <span>{project ? 'What should change or be added?' : 'What should the agents build or do?'}</span>
            <textarea
              rows={project ? 4 : 5}
              value={objective}
              maxLength={4000}
              placeholder={
                project
                  ? 'e.g. Add input validation to the parser and extend the tests for empty files.'
                  : 'e.g. Build a small Python module that parses CSV invoices, with pytest tests and a short review.'
              }
              onChange={(e) => updateObjective(e.target.value)}
            />
            <span className="field-foot">
              {show('objective') ? <span className="bad">{errors.objective}</span> : <span className="muted">
                {project ? 'Agents see the earlier runs and the current files.' : ''}
              </span>}
              <span className="muted">{objective.length}/4000</span>
            </span>
          </label>

          {providers.loading ? (
            <Spinner />
          ) : (
            <ModelPicker providers={providers.data} value={choice} onChange={setPicked} showErrors={touched}
              onOpen={providers.reload} />
          )}
          {show('provider') && <span className="bad small">{errors.provider}</span>}

          <details className="advanced">
            <summary>Advanced settings</summary>
            <div className="form-row three">
              <label className="field">
                <span>Max concurrency</span>
                <input type="number" min={1} max={10} placeholder="server default" value={settings.maxConcurrency}
                  onChange={(e) => updateSettings({ maxConcurrency: e.target.value })} />
                {show('maxConcurrency') && <span className="bad small">{errors.maxConcurrency}</span>}
              </label>
              <label className="field">
                <span>Temperature</span>
                <input type="number" step={0.1} min={0} max={2} value={settings.temperature}
                  onChange={(e) => updateSettings({ temperature: e.target.value })} />
                {show('temperature') && <span className="bad small">{errors.temperature}</span>}
              </label>
              <label className="field">
                <span>Max output tokens</span>
                <input type="number" min={1} max={200000} value={settings.maxTokens}
                  onChange={(e) => updateSettings({ maxTokens: e.target.value })} />
                {show('maxTokens') && <span className="bad small">{errors.maxTokens}</span>}
              </label>
            </div>
            <p className="muted small">Timeouts and tool-call limits are server settings (see Settings).</p>
          </details>

          <ProviderNotes provider={provider} forAgents model={choice.model} />
          {error && <ErrorBox error={error} title="Request failed" />}

          <div className="form-actions">
            <button type="submit" className="btn btn-primary" disabled={busy !== null || blocked}>
              {busy === 'plan' ? 'Planning…' : draft ? 'Regenerate plan' : '1. Generate plan'}
            </button>
            <button type="button" className="btn" disabled={busy !== null || blocked} onClick={() => start('start')}>
              {busy === 'start' ? 'Starting…' : 'Run without review'}
            </button>
          </div>
        </form>
      </Card>

      <Card
        title="Plan review"
        actions={
          draft && (
            <button className="btn btn-primary" disabled={busy !== null || blocked} onClick={() => start('approve')}>
              {busy === 'approve' ? 'Starting…' : '2. Approve & run'}
            </button>
          )
        }
      >
        {busy === 'plan' && <Spinner label="The planner is breaking the objective into tasks…" />}
        {!draft && busy !== 'plan' && (
          <ol className="steps muted small">
            <li>Describe the objective and generate a plan.</li>
            <li>Check the tasks, agents and order here. Nothing runs yet.</li>
            <li>Approve to run it, and follow progress live.</li>
          </ol>
        )}
        {draft && <PlanView draft={draft} />}
      </Card>
    </div>
  )
}

function PlanView({ draft }: { draft: PlanDraft }) {
  const stages = computeStages(draft.plan.tasks)
  return (
    <div className="plan">
      <p>{draft.plan.summary}</p>
      <div className="plan-meta muted small">
        {draft.plan.tasks.length} tasks · {stages.length} stages · {draft.provider}/{draft.model} ·{' '}
        {fmtInt(draft.usage.input_tokens + draft.usage.output_tokens)} tokens
        {draft.repair_attempted && (draft.repair_succeeded ? ' · repaired' : ' · repair failed')} · expires{' '}
        {new Date(draft.expires_at).toLocaleTimeString()}
      </div>
      {stages.map((stage, i) => (
        <div className="stage" key={i}>
          <div className="stage-label">
            Stage {i + 1}
            {stage.length > 1 && <span className="muted"> · {stage.length} in parallel</span>}
          </div>
          {stage.map((t) => (
            <div className="plan-task" key={t.id}>
              <div className="plan-task-head">
                <code>{t.id}</code>
                <AgentTag agent={t.agent_type} />
                <strong>{t.title}</strong>
              </div>
              <div className="muted small">{t.description}</div>
              {t.dependencies.length > 0 && (
                <div className="deps small">
                  after{' '}
                  {t.dependencies.map((d) => (
                    <code key={d}>{d}</code>
                  ))}
                </div>
              )}
            </div>
          ))}
        </div>
      ))}
    </div>
  )
}
