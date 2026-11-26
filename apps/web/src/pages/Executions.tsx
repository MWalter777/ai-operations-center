import { api } from '../api/client'
import { ALL_STATUSES, isActive, type ExecutionStatus } from '../api/types'
import { Card, Empty, ErrorBox, PageHeader, Progress, Spinner, StatusBadge } from '../components'
import { fmtDuration, fmtTime, fmtTokens, href, navigate, shortId, useResource, type Route } from '../lib'
import { useConfirm } from '../useConfirm'

const PAGE = 25

export function Executions({ route }: { route: Route }) {
  const statuses = (route.query.get('status') ?? '').split(',').filter((s): s is ExecutionStatus =>
    ALL_STATUSES.includes(s as ExecutionStatus),
  )
  const offset = Math.max(0, Number(route.query.get('offset')) || 0)
  const key = `${statuses.join(',')}|${offset}`
  const page = useResource(key, (s) => api.executions({ status: statuses, limit: PAGE, offset }, s), {
    pollMs: 3000,
    keepPolling: (d) => d.items.some((e) => isActive(e.status)),
  })

  const [confirmDialog, ask] = useConfirm()
  const deleteRun = (id: string, objective: string) =>
    ask({
      title: 'Delete this run?',
      body: (
        <>
          <strong>{objective}</strong>: the run record is deleted permanently. Its project's files stay, unless this is
          the project's only run; then the project and its files are deleted too.
        </>
      ),
      action: async () => {
        await api.deleteExecution(id)
        page.reload()
      },
    })

  const setFilter = (next: ExecutionStatus[]) => navigate('/executions', { status: next.join(',') || undefined })
  const toggle = (s: ExecutionStatus) => setFilter(statuses.includes(s) ? statuses.filter((x) => x !== s) : [...statuses, s])
  const goto = (o: number) => navigate('/executions', { status: statuses.join(',') || undefined, offset: o ? String(o) : undefined })

  return (
    <>
      {confirmDialog}
      <PageHeader
        title="Runs"
        subtitle="Every run of every project, newest first. Stored in SQLite; survives restarts."
        actions={
          <>
            <button className="btn" onClick={page.reload}>
              Refresh
            </button>
            <a className="btn btn-primary" href={href('/projects/new')}>
              New project
            </a>
          </>
        }
      />
      <div className="filters">
        <button className={`chip ${statuses.length === 0 ? 'on' : ''}`} onClick={() => setFilter([])}>
          All
        </button>
        {ALL_STATUSES.map((s) => (
          <button key={s} className={`chip ${statuses.includes(s) ? 'on' : ''}`} onClick={() => toggle(s)}>
            {s === 'completed_with_errors' ? 'partial' : s}
          </button>
        ))}
      </div>
      <Card>
        {page.error && <ErrorBox error={page.error} onRetry={page.reload} />}
        {page.loading && <Spinner label="Loading executions…" />}
        {page.data && page.data.items.length === 0 && (
          <Empty title={statuses.length ? 'No executions match this filter' : 'No executions yet'}>
            {statuses.length ? 'Clear the filter to see everything.' : <a href={href('/projects/new')}>Start a project</a>}
          </Empty>
        )}
        {page.data && page.data.items.length > 0 && (
          <>
            <div className="table-wrap">
              <table className="table table-click">
                <thead>
                  <tr>
                    <th>Objective</th>
                    <th>Status</th>
                    <th>Tasks</th>
                    <th>Model</th>
                    <th className="r">Tools</th>
                    <th className="r">Tokens</th>
                    <th className="r">Duration</th>
                    <th>Created</th>
                    <th aria-label="Actions" />
                  </tr>
                </thead>
                <tbody>
                  {page.data.items.map((e) => (
                    <tr key={e.execution_id} onClick={() => navigate(`/executions/${e.execution_id}`)}>
                      <td className="objective-cell">
                        <a href={href(`/executions/${e.execution_id}`)} onClick={(ev) => ev.stopPropagation()}>
                          {e.objective}
                        </a>
                        <div className="muted small">
                          <code>{shortId(e.execution_id)}</code>
                          {e.error && <span className="bad"> · {e.error.code}</span>}
                        </div>
                      </td>
                      <td>
                        <StatusBadge status={e.status} />
                        {isActive(e.status) && <Progress value={e.progress} status={e.status} />}
                      </td>
                      <td className="nowrap small">
                        <span className="ok">{e.counts.completed}</span>/{e.counts.total}
                        {e.counts.failed > 0 && <span className="bad"> · {e.counts.failed} failed</span>}
                      </td>
                      <td className="small">
                        {e.provider}
                        <div className="muted">{e.model}</div>
                      </td>
                      <td className="r">{e.tool_calls}</td>
                      <td className="r">{fmtTokens(e.usage.input_tokens + e.usage.output_tokens)}</td>
                      <td className="r nowrap">{fmtDuration(e.duration_ms)}</td>
                      <td className="nowrap small muted">{fmtTime(e.created_at)}</td>
                      <td className="r">
                        {!isActive(e.status) && (
                          <button
                            className="row-delete"
                            title="Delete run"
                            aria-label={`Delete run ${shortId(e.execution_id)}`}
                            onClick={(ev) => {
                              ev.stopPropagation()
                              deleteRun(e.execution_id, e.objective)
                            }}
                          >
                            ×
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="pager">
              <span className="muted small">
                {offset + 1}–{offset + page.data.items.length} of {page.data.total}
              </span>
              <button className="btn btn-sm" disabled={offset === 0} onClick={() => goto(Math.max(0, offset - PAGE))}>
                ← Newer
              </button>
              <button
                className="btn btn-sm"
                disabled={offset + PAGE >= page.data.total}
                onClick={() => goto(offset + PAGE)}
              >
                Older →
              </button>
            </div>
          </>
        )}
      </Card>
    </>
  )
}
