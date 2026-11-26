import { api } from '../api/client'
import type { ExecutionStatus } from '../api/types'
import { AgentTag, Card, Empty, ErrorBox, PageHeader, Progress, Spinner, Stat, StatusBadge } from '../components'
import { fmtAgo, fmtDuration, fmtInt, fmtTokens, href, shortId, useResource } from '../lib'
import { ProviderList } from './Settings'

const STATUS_ORDER: ExecutionStatus[] = [
  'running',
  'planning',
  'pending',
  'completed',
  'completed_with_errors',
  'failed',
  'cancelled',
  'interrupted',
]

export function Dashboard() {
  const stats = useResource('stats', (s) => api.stats(s), { pollMs: 4000, keepPolling: () => true })
  const recent = useResource('recent', (s) => api.executions({ limit: 8 }, s), {
    pollMs: 4000,
    keepPolling: () => true,
  })
  const providers = useResource('providers', (s) => api.providers(s))

  const st = stats.data
  const totalTools = st ? Object.values(st.tools).reduce((sum, c) => sum + Object.values(c).reduce((a, b) => a + b, 0), 0) : 0
  const failedTools = st ? Object.values(st.tools).reduce((sum, c) => sum + (c.failed ?? 0) + (c.rejected ?? 0), 0) : 0

  return (
    <>
      <PageHeader
        title="Dashboard"
        subtitle={st ? `Computed from the ${fmtInt(Math.min(st.window, st.executions_total))} most recent recorded executions` : 'Live overview'}
        actions={
          <>
            <a className="btn" href={href('/chat')}>
              Open chat
            </a>
            <a className="btn btn-primary" href={href('/projects/new')}>
              New project
            </a>
          </>
        }
      />
      {stats.error && !st && <ErrorBox error={stats.error} onRetry={stats.reload} title="Cannot load statistics" />}
      {stats.loading && <Spinner label="Loading statistics…" />}
      {st && (
        <div className="stats-grid">
          <Stat label="Executions" value={fmtInt(st.executions_total)} hint={`${st.active} active`} tone={st.active ? 'info' : undefined} />
          <Stat
            label="Completed"
            value={fmtInt(st.by_status.completed ?? 0)}
            hint={`${st.by_status.completed_with_errors ?? 0} with errors`}
            tone="ok"
          />
          <Stat
            label="Failed / cancelled"
            value={fmtInt((st.by_status.failed ?? 0) + (st.by_status.cancelled ?? 0) + (st.by_status.interrupted ?? 0))}
            hint={`${st.by_status.interrupted ?? 0} interrupted by restarts`}
            tone={(st.by_status.failed ?? 0) > 0 ? 'bad' : undefined}
          />
          <Stat
            label="Tokens"
            value={fmtTokens(st.usage.input_tokens + st.usage.output_tokens)}
            hint={`${fmtTokens(st.usage.input_tokens)} in · ${fmtTokens(st.usage.output_tokens)} out`}
          />
          <Stat label="Tool calls" value={fmtInt(totalTools)} hint={`${failedTools} failed or rejected`} />
        </div>
      )}

      <div className="grid-2">
        <Card
          title="Recent runs"
          actions={
            <a className="link" href={href('/executions')}>
              View all →
            </a>
          }
        >
          {recent.error && !recent.data && <ErrorBox error={recent.error} onRetry={recent.reload} />}
          {recent.loading && <Spinner />}
          {recent.data && recent.data.items.length === 0 && (
            <Empty title="No executions yet">
              Start a <a href={href('/projects/new')}>new project</a>. Ollama (local) and the <code>mock</code> demo work
              without any API key.
            </Empty>
          )}
          {recent.data && recent.data.items.length > 0 && (
            <ul className="exec-list">
              {recent.data.items.map((e) => (
                <li key={e.execution_id}>
                  <a href={href(`/executions/${e.execution_id}`)} className="exec-row">
                    <div className="exec-main">
                      <div className="exec-title">{e.objective}</div>
                      <div className="exec-meta muted">
                        <code>{shortId(e.execution_id)}</code> · {e.provider}/{e.model} · {fmtAgo(e.created_at)} ·{' '}
                        {fmtDuration(e.duration_ms)}
                      </div>
                      {['running', 'pending', 'planning'].includes(e.status) && <Progress value={e.progress} status={e.status} />}
                    </div>
                    <StatusBadge status={e.status} />
                  </a>
                </li>
              ))}
            </ul>
          )}
        </Card>

        <div className="stack">
          <Card title="Execution status">
            {st && st.executions_total > 0 ? (
              <div className="status-bars">
                {STATUS_ORDER.filter((s) => st.by_status[s]).map((s) => (
                  <div key={s} className="status-bar-row">
                    <StatusBadge status={s} />
                    <div className="bar">
                      <div
                        className={`bar-fill s-${s}`}
                        style={{ width: `${((st.by_status[s] ?? 0) / st.executions_total) * 100}%` }}
                      />
                    </div>
                    <span className="num">{st.by_status[s]}</span>
                  </div>
                ))}
              </div>
            ) : (
              <div className="muted small">No executions recorded.</div>
            )}
          </Card>
          <Card
            title="Providers"
            actions={
              <a className="link" href={href('/settings')}>
                Details →
              </a>
            }
          >
            {providers.error && <ErrorBox error={providers.error} onRetry={providers.reload} />}
            {providers.loading && <Spinner />}
            {providers.data && <ProviderList providers={providers.data} compact />}
          </Card>
        </div>
      </div>

      <div className="grid-2">
        <Card title="Agent activity">
          {st && st.agents.length === 0 && <div className="muted small">No agent has run yet.</div>}
          {st && st.agents.length > 0 && (
            <div className="table-wrap">
              <table className="table">
                <thead>
                  <tr>
                    <th>Agent</th>
                    <th className="r">Tasks</th>
                    <th className="r">Done</th>
                    <th className="r">Failed</th>
                    <th className="r">Skipped</th>
                    <th className="r">Running</th>
                    <th className="r">Tools</th>
                    <th className="r">Tokens</th>
                  </tr>
                </thead>
                <tbody>
                  {st.agents.map((a) => (
                    <tr key={a.agent_type}>
                      <td>
                        <AgentTag agent={a.agent_type} />
                      </td>
                      <td className="r">{a.total}</td>
                      <td className="r ok">{a.completed}</td>
                      <td className={`r ${a.failed ? 'bad' : ''}`}>{a.failed}</td>
                      <td className="r">{a.skipped + a.cancelled}</td>
                      <td className={`r ${a.running ? 'info' : ''}`}>{a.running}</td>
                      <td className="r">{a.tool_calls}</td>
                      <td className="r">{fmtTokens(a.input_tokens + a.output_tokens)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
        <Card title="Recent failures">
          {st && st.recent_failures.length === 0 && <div className="muted small">No failures recorded.</div>}
          {st && st.recent_failures.length > 0 && (
            <ul className="failure-list">
              {st.recent_failures.map((f, i) => (
                <li key={`${f.execution_id}-${f.task_id}-${i}`}>
                  <a href={href(`/executions/${f.execution_id}`)}>
                    <div className="failure-head">
                      <code className="code-chip">{f.code}</code>
                      {f.agent_type && <AgentTag agent={f.agent_type} />}
                      {f.task_id && <span className="muted small">task {f.task_id}</span>}
                      <span className="muted small push">{fmtAgo(f.created_at)}</span>
                    </div>
                    <div className="failure-msg">{f.message}</div>
                    <div className="muted small ellipsis">{f.objective}</div>
                  </a>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>
    </>
  )
}
