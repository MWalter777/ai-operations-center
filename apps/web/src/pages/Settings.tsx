import { api } from '../api/client'
import type { ProviderInfo } from '../api/types'
import { AgentTag, Card, ErrorBox, PageHeader, Spinner } from '../components'
import { fmtBytes, fmtDuration, providerState, useResource } from '../lib'

export function ProviderList({ providers, compact = false }: { providers: ProviderInfo[]; compact?: boolean }) {
  return (
    <ul className={`provider-list ${compact ? 'compact' : ''}`}>
      {providers.map((p) => {
        const state = providerState(p)
        return (
          <li key={p.name}>
            <div className="provider-head">
              <strong>{p.label}</strong>
              <code className="muted">{p.name}</code>
              <span className={`pill tone-${state.tone}`}>{state.label}</span>
              {p.supports_tools && <span className="pill">tools</span>}
              {p.supports_json && <span className="pill">json</span>}
            </div>
            {!compact && (
              <>
                <div className="muted small">{p.notes}</div>
                <div className="provider-meta small">
                  {p.required_env.length > 0 && (
                    <span>
                      Needs{' '}
                      {p.required_env.map((e) => (
                        <code key={e}>{e}</code>
                      ))}
                    </span>
                  )}
                  {(p.installed_models ?? p.suggested_models).length > 0 && (
                    <span>
                      {p.installed_models ? 'Installed: ' : 'Models: '}
                      {(p.installed_models ?? p.suggested_models).join(', ')}
                    </span>
                  )}
                </div>
              </>
            )}
          </li>
        )
      })}
    </ul>
  )
}

export function Settings() {
  const settings = useResource('settings', (s) => api.settings(s))
  const providers = useResource('providers', (s) => api.providers(s))
  const st = settings.data

  return (
    <>
      <PageHeader
        title="Settings"
        subtitle="Read-only. These values come from backend environment variables; edit .env and run `docker compose up -d api`."
        actions={
          <button
            className="btn"
            onClick={() => {
              settings.reload()
              providers.reload()
            }}
          >
            Refresh
          </button>
        }
      />
      <Card title="Model providers">
        {providers.error && <ErrorBox error={providers.error} onRetry={providers.reload} />}
        {providers.loading && <Spinner />}
        {providers.data && <ProviderList providers={providers.data} />}
        <p className="muted small note">
          API keys are read only by the backend. This page shows whether a key is set, never its value.
        </p>
      </Card>

      {settings.error && <ErrorBox error={settings.error} onRetry={settings.reload} />}
      {settings.loading && <Spinner />}
      {st && (
        <>
          <div className="grid-2">
            <Card title="Execution limits">
              <dl className="kv">
                <dt>Default concurrency</dt>
                <dd>
                  {st.execution.default_max_concurrency} tasks (max {st.execution.max_concurrency_limit} per execution)
                </dd>
                <dt>Task timeout</dt>
                <dd>{fmtDuration(st.execution.task_timeout_seconds * 1000)}</dd>
                <dt>Execution timeout</dt>
                <dd>{fmtDuration(st.execution.execution_timeout_seconds * 1000)}</dd>
                <dt>Tool calls per task</dt>
                <dd>
                  {st.execution.max_tool_calls_per_task} (configurable up to {st.execution.max_tool_calls_limit})
                </dd>
                <dt>Planning attempts</dt>
                <dd>{st.execution.max_planning_attempts} (one plan + at most one repair)</dd>
              </dl>
            </Card>
            <Card title="Workspace & storage">
              <dl className="kv">
                <dt>Layout</dt>
                <dd>
                  <code>{st.workspace.layout}</code>
                </dd>
                <dt>File size limit</dt>
                <dd>{fmtBytes(st.workspace.max_file_bytes)}</dd>
                <dt>Files per execution</dt>
                <dd>{st.workspace.max_files_per_execution}</dd>
                <dt>History</dt>
                <dd>
                  {st.persistence.backend} · <code>{st.persistence.location}</code> ·{' '}
                  {st.persistence.executions_stored ?? '—'} stored
                </dd>
                <dt>Plan drafts</dt>
                <dd>{st.persistence.plan_drafts}</dd>
                <dt>Test runner</dt>
                <dd>
                  {!st.runner.configured ? (
                    <span className="pill tone-muted">not configured (run_tests disabled)</span>
                  ) : st.runner.reachable ? (
                    <span className="pill tone-ok">reachable</span>
                  ) : (
                    <span className="pill tone-bad">unreachable</span>
                  )}
                  {st.runner.limits && (
                    <span className="muted small">
                      {' '}
                      {String(st.runner.limits.timeout_seconds)}s · {String(st.runner.limits.memory_mb)} MB · network{' '}
                      {String(st.runner.limits.network)}
                    </span>
                  )}
                </dd>
              </dl>
            </Card>
          </div>

          <Card title="Agent permissions">
            <div className="table-wrap">
              <table className="table">
                <thead>
                  <tr>
                    <th>Agent</th>
                    {st.tools.map((t) => (
                      <th key={t.name} className="c">
                        <code>{t.name}</code>
                      </th>
                    ))}
                    <th>Write scope</th>
                  </tr>
                </thead>
                <tbody>
                  {st.agents.map((a) => (
                    <tr key={a.agent_type}>
                      <td>
                        <AgentTag agent={a.agent_type} />
                      </td>
                      {st.tools.map((t) => (
                        <td key={t.name} className="c">
                          {a.tools.includes(t.name) ? <span className="ok">✓</span> : <span className="muted">—</span>}
                        </td>
                      ))}
                      <td>
                        {a.write_scope === null ? (
                          <span className="muted">no writes</span>
                        ) : a.write_scope === '' ? (
                          'whole workspace'
                        ) : (
                          <code>{a.write_scope}</code>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <ul className="tool-desc small">
              {st.tools.map((t) => (
                <li key={t.name}>
                  <code>{t.name}</code> <span className="pill">{t.permission}</span>{' '}
                  <span className="muted">{t.description}</span>
                </li>
              ))}
            </ul>
            <p className="muted small note">
              Tools are available only with providers that support native tool calling (Anthropic, OpenAI). Agents have
              no shell and no file access outside their execution's workspace. <code>run_tests</code> runs pytest in an
              isolated runner container without network or secrets.
            </p>
          </Card>

          <Card title="Backend environment variables">
            <div className="table-wrap">
              <table className="table">
                <thead>
                  <tr>
                    <th>Variable</th>
                    <th>Status</th>
                    <th>Purpose</th>
                  </tr>
                </thead>
                <tbody>
                  {st.environment.map((e) => (
                    <tr key={e.name}>
                      <td>
                        <code>{e.name}</code>
                        {e.secret && <span className="pill tone-warn">secret</span>}
                      </td>
                      <td>{e.is_set ? <span className="ok">set</span> : <span className="muted">default</span>}</td>
                      <td className="muted">{e.purpose}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Card>
          <div className="muted small">API version {st.version}</div>
        </>
      )}
    </>
  )
}
