import { Fragment, useState } from 'react'
import { api } from '../api/client'
import { isActive, type Execution, type TaskRun, type ToolInvocation } from '../api/types'
import { AgentTag, Card, ErrorBox, PageHeader, Progress, Spinner, Stat, StatusBadge } from '../components'
import {
  computeStages,
  fmtDuration,
  fmtInt,
  fmtTime,
  fmtTokens,
  href,
  loadSession,
  navigate,
  saveSession,
  useNow,
  useResource,
  type Route,
} from '../lib'
import { FileBrowser } from './Files'
import { useConfirm } from '../useConfirm'

type Tab = 'tasks' | 'report' | 'files' | 'plan'
const TABS: Tab[] = ['tasks', 'report', 'files', 'plan']
const POLL_MS = 1500

const ACTION_TOOLS = new Set(['write_file', 'run_tests'])

export function ExecutionDetail({ route }: { route: Route }) {
  const id = route.path[1]
  const tab = (TABS.includes(route.query.get('tab') as Tab) ? route.query.get('tab') : 'tasks') as Tab
  const exec = useResource(`exec:${id}`, (s) => api.execution(id, s), {
    pollMs: POLL_MS,
    keepPolling: (e) => isActive(e.status),
  })
  const [cancelling, setCancelling] = useState(false)
  const [cancelError, setCancelError] = useState<Error>()
  const [confirmDialog, ask] = useConfirm()
  const e = exec.data
  const live = !!e && isActive(e.status)
  const now = useNow(live)

  if (exec.error && !e)
    return (
      <>
        <PageHeader title="Execution" subtitle={<code>{id}</code>} />
        <ErrorBox
          error={exec.error}
          onRetry={exec.reload}
          title={(exec.error as { status?: number }).status === 404 ? 'Execution not found' : 'Cannot load execution'}
        />
        <a className="link" href={href('/executions')}>
          ← Back to history
        </a>
      </>
    )
  if (!e) return <Spinner label="Loading execution…" />

  const cancel = async () => {
    setCancelling(true)
    setCancelError(undefined)
    try {
      await api.cancel(e.execution_id)
      exec.reload()
    } catch (err) {
      setCancelError(err as Error)
    } finally {
      setCancelling(false)
    }
  }

  const deleteRun = () =>
    ask({
      title: 'Delete this run?',
      body: (
        <>
          The run record (plan, task outputs, report) is deleted permanently. The project's files stay. If this is the
          project's only run, the project and its files are deleted too.
        </>
      ),
      action: async () => {
        await api.deleteExecution(e.execution_id)
        try {
          await api.project(e.project_id)
          navigate(`/projects/${e.project_id}`)
        } catch {
          navigate('/projects') // that was its last run
        }
      },
    })

  const elapsed = e.duration_ms ?? (e.started_at ? now - new Date(e.started_at).getTime() : null)
  const toolCalls = e.tasks.flatMap((t) => t.tool_calls)
  const actions = toolCalls.filter((c) => ACTION_TOOLS.has(c.tool) && c.status === 'succeeded').length
  const setTab = (t: Tab) => navigate(`/executions/${id}`, { tab: t === 'tasks' ? undefined : t })

  return (
    <>
      {confirmDialog}
      <div className="crumbs">
        <a href={href('/projects')}>Projects</a> / <a href={href(`/projects/${e.project_id}`)}>project {e.project_id.slice(0, 8)}</a> / run{' '}
        <code>{id.slice(0, 8)}</code>
      </div>
      <PageHeader
        title={e.objective}
        subtitle={
          <span className="head-meta">
            <StatusBadge status={e.status} />
            <span>
              {e.provider}/{e.model}
            </span>
            <span>concurrency {e.max_concurrency}</span>
            <span>created {fmtTime(e.created_at)}</span>
            {live && <span className="live">● live</span>}
          </span>
        }
        actions={
          <>
            {live && (
              <button className="btn btn-danger" onClick={cancel} disabled={cancelling}>
                {cancelling ? 'Cancelling…' : 'Cancel'}
              </button>
            )}
            {!live && (
              <a className="btn btn-primary" href={href(`/projects/${e.project_id}`)}>
                Continue project
              </a>
            )}
            <button className="btn" onClick={exec.reload}>
              Refresh
            </button>
            {!live && (
              <button className="btn btn-danger" onClick={deleteRun}>
                Delete run
              </button>
            )}
          </>
        }
      />
      {e.provider === 'mock' && (
        <div className="alert alert-warn">
          <div>
            Demo run on the <code>mock</code> provider: the plan and agent outputs are canned placeholders, not real
            reasoning, and no tools were called.
          </div>
        </div>
      )}
      {cancelError && <ErrorBox error={cancelError} title="Cancel failed" />}
      {exec.error && <div className="alert alert-warn">Connection problem: {exec.error.message} Retrying…</div>}
      {e.error && (
        <div className={`alert ${e.status === 'cancelled' ? 'alert-warn' : 'alert-error'}`}>
          <div>
            <strong>{e.status === 'failed' ? 'Execution failed' : 'Execution stopped'}</strong>
            <code className="code-chip">{e.error.code}</code>
            <div className="alert-msg">{e.error.message}</div>
          </div>
        </div>
      )}

      <Card className="summary-card">
        <div className="progress-head">
          <span>
            {e.status === 'planning' ? 'Generating plan…' : `${Math.round(e.progress)}% of tasks finished`}
          </span>
          <span className="muted small">
            {e.counts.completed} completed · {e.counts.running} running · {e.counts.pending} pending
            {e.counts.failed > 0 && <span className="bad"> · {e.counts.failed} failed</span>}
            {e.counts.skipped > 0 && <> · {e.counts.skipped} skipped</>}
            {e.counts.cancelled > 0 && <> · {e.counts.cancelled} cancelled</>}
          </span>
        </div>
        <Progress value={e.status === 'planning' ? 3 : e.progress} status={e.status} />
        <div className="stats-grid compact">
          <Stat label="Tasks" value={e.counts.total || '—'} />
          <Stat label="Duration" value={fmtDuration(elapsed)} />
          <Stat
            label="Tokens"
            value={fmtTokens(e.usage.input_tokens + e.usage.output_tokens)}
            hint={`${fmtInt(e.usage.input_tokens)} in · ${fmtInt(e.usage.output_tokens)} out`}
          />
          <Stat label="Tool calls" value={toolCalls.length} hint={`${actions} changed the workspace`} />
          <Stat
            label="Planning"
            value={`${e.planning.attempts || '—'} call${e.planning.attempts === 1 ? '' : 's'}`}
            hint={
              e.planning.source === 'approved_draft'
                ? 'approved plan'
                : e.planning.repair_attempted
                  ? e.planning.repair_succeeded
                    ? 'repaired'
                    : 'repair failed'
                  : 'generated'
            }
          />
        </div>
        {e.summary && <p className="plan-summary">{e.summary}</p>}
      </Card>

      <div className="tabs" role="tablist">
        {TABS.map((t) => (
          <button key={t} role="tab" aria-selected={tab === t} className={`tab ${tab === t ? 'on' : ''}`} onClick={() => setTab(t)}>
            {t === 'tasks' ? `Tasks (${e.tasks.length})` : t === 'files' ? 'Files' : t === 'report' ? 'Report' : 'Plan'}
          </button>
        ))}
      </div>

      {tab === 'tasks' && <TasksView execution={e} now={now} />}
      {tab === 'report' && (
        <Card title="Final report">
          {e.report ? <pre className="report">{e.report}</pre> : <div className="muted small">The report is written when the execution finishes.</div>}
        </Card>
      )}
      {tab === 'files' && (
        <Card title="Project workspace files">
          <FileBrowser scope="executions" id={e.execution_id} live={live} />
        </Card>
      )}
      {tab === 'plan' && <PlanJson execution={e} />}
    </>
  )
}

type Grouping = 'stage' | 'agent'

function TasksView({ execution, now }: { execution: Execution; now: number }) {
  const [grouping, setGrouping] = useState<Grouping>(() => loadSession<Grouping>('aoc.grouping') ?? 'stage')
  const choose = (g: Grouping) => {
    setGrouping(g)
    saveSession('aoc.grouping', g)
  }
  if (execution.tasks.length === 0)
    return (
      <Card>
        {execution.status === 'planning' ? <Spinner label="Waiting for the plan…" /> : <div className="muted small">No tasks.</div>}
      </Card>
    )

  const groups: { label: string; tasks: TaskRun[] }[] =
    grouping === 'stage'
      ? computeStages(execution.tasks).map((tasks, i) => ({ label: `Stage ${i + 1}`, tasks }))
      : [...new Set(execution.tasks.map((t) => t.agent_type))].map((agent) => ({
          label: agent,
          tasks: execution.tasks.filter((t) => t.agent_type === agent),
        }))

  return (
    <>
      <div className="seg">
        <span className="muted small">Group by</span>
        <button className={`chip ${grouping === 'stage' ? 'on' : ''}`} onClick={() => choose('stage')}>
          dependency stage
        </button>
        <button className={`chip ${grouping === 'agent' ? 'on' : ''}`} onClick={() => choose('agent')}>
          agent
        </button>
      </div>
      {groups.map((g) => (
        <div key={g.label} className="task-group">
          <div className="stage-label">
            {grouping === 'agent' ? <AgentTag agent={g.label} /> : g.label}
            <span className="muted"> · {g.tasks.length} task{g.tasks.length === 1 ? '' : 's'}</span>
          </div>
          {g.tasks.map((t) => (
            <TaskCard key={t.id} task={t} now={now} />
          ))}
        </div>
      ))}
    </>
  )
}

function TaskCard({ task, now }: { task: TaskRun; now: number }) {
  const [open, setOpen] = useState(task.status === 'failed')
  const duration = task.duration_ms ?? (task.started_at && task.status === 'running' ? now - new Date(task.started_at).getTime() : null)
  return (
    <div className={`task t-${task.status}`}>
      <button className="task-head" onClick={() => setOpen(!open)} aria-expanded={open}>
        <span className={`chev ${open ? 'open' : ''}`}>▸</span>
        <code>{task.id}</code>
        <AgentTag agent={task.agent_type} />
        <span className="task-title">{task.title}</span>
        <span className="task-meta muted small">
          {task.tool_calls.length > 0 && <span>{task.tool_calls.length} tools</span>}
          <span>{fmtTokens(task.usage.input_tokens + task.usage.output_tokens)} tok</span>
          <span>{fmtDuration(duration)}</span>
        </span>
        <StatusBadge status={task.status} />
      </button>
      {task.summary && !open && <div className="task-summary muted small">{task.summary}</div>}
      {open && (
        <div className="task-body">
          <div className="small">{task.description}</div>
          <div className="task-facts small muted">
            {task.dependencies.length > 0 ? (
              <span>
                depends on{' '}
                {task.dependencies.map((d) => (
                  <code key={d}>{d}</code>
                ))}
              </span>
            ) : (
              <span>no dependencies</span>
            )}
            {task.model && <span>model {task.model}</span>}
            {task.started_at && <span>started {fmtTime(task.started_at)}</span>}
            <span>
              tools: {task.tools_available.length ? task.tools_available.join(', ') : 'none'}
            </span>
          </div>
          {task.tools_note && <div className="tools-note small">{task.tools_note}</div>}
          {task.error && (
            <div className="alert alert-error">
              <div>
                <code className="code-chip">{task.error.code}</code>
                <div className="alert-msg">{task.error.message}</div>
              </div>
            </div>
          )}
          {task.summary && (
            <div>
              <div className="label">Summary</div>
              <div className="small">{task.summary}</div>
            </div>
          )}
          {task.output && (
            <div>
              <div className="label">Output (agent text — claims about files or tests are only true if a tool call below confirms them)</div>
              <pre className="code output">{task.output}</pre>
            </div>
          )}
          {task.tool_calls.length > 0 && <ToolCalls calls={task.tool_calls} />}
        </div>
      )}
    </div>
  )
}

function summarize(obj: Record<string, unknown> | null): string {
  if (!obj) return ''
  return Object.entries(obj)
    .filter(([, v]) => v !== null && v !== undefined && typeof v !== 'object')
    .map(([k, v]) => `${k}=${String(v).length > 60 ? `${String(v).slice(0, 60)}…` : String(v)}`)
    .join(' · ')
}

function ToolCalls({ calls }: { calls: ToolInvocation[] }) {
  const [open, setOpen] = useState<string>()
  return (
    <div>
      <div className="label">Tool calls</div>
      <div className="table-wrap">
        <table className="table tools-table">
          <thead>
            <tr>
              <th>Tool</th>
              <th>Kind</th>
              <th>Status</th>
              <th>Arguments</th>
              <th>Result</th>
              <th className="r">Time</th>
            </tr>
          </thead>
          <tbody>
            {calls.map((c) => (
              <Fragment key={c.id}>
                <tr className="clickable" onClick={() => setOpen(open === c.id ? undefined : c.id)}>
                  <td>
                    <code>{c.tool}</code>
                  </td>
                  <td>
                    <span className={`pill ${ACTION_TOOLS.has(c.tool) ? 'tone-info' : ''}`}>
                      {ACTION_TOOLS.has(c.tool) ? 'action' : 'read'}
                    </span>
                  </td>
                  <td>
                    <StatusBadge status={c.status === 'succeeded' ? 'completed' : c.status === 'rejected' ? 'skipped' : 'failed'} />
                  </td>
                  <td className="small mono ellipsis-cell">{summarize(c.arguments)}</td>
                  <td className="small ellipsis-cell">
                    {c.error ? <span className="bad">{c.error.code}</span> : summarize(c.result)}
                  </td>
                  <td className="r small nowrap">{fmtDuration(c.duration_ms)}</td>
                </tr>
                {open === c.id && (
                  <tr className="detail-row">
                    <td colSpan={6}>
                      {c.error && <div className="bad small">{c.error.message}</div>}
                      <pre className="code">{JSON.stringify({ arguments: c.arguments, result: c.result, permission: c.permission }, null, 2)}</pre>
                    </td>
                  </tr>
                )}
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function PlanJson({ execution }: { execution: Execution }) {
  const plan = {
    objective: execution.objective,
    summary: execution.summary,
    tasks: execution.tasks.map(({ id, title, description, agent_type, dependencies }) => ({
      id,
      title,
      description,
      agent_type,
      dependencies,
    })),
  }
  return (
    <Card title="Validated plan">
      <div className="muted small">
        Source: {execution.planning.source === 'approved_draft' ? 'approved draft' : 'generated at start'} ·{' '}
        {execution.planning.attempts} planner call(s) · {fmtInt(execution.planning.usage.input_tokens + execution.planning.usage.output_tokens)} tokens
      </div>
      <pre className="code">{JSON.stringify(plan, null, 2)}</pre>
    </Card>
  )
}
