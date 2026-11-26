import { useState } from 'react'
import { api } from '../api/client'
import type { ProjectSummary } from '../api/types'
import { Card, Empty, ErrorBox, PageHeader, Progress, Spinner, StatusBadge } from '../components'
import { fmtAgo, fmtBytes, fmtDuration, fmtTokens, href, navigate, shortId, useResource, type Route } from '../lib'
import { Composer } from './Composer'
import { FileBrowser } from './Files'
import { useConfirm } from '../useConfirm'

export function NewProject() {
  return (
    <>
      <div className="crumbs">
        <a href={href('/projects')}>Projects</a> / new
      </div>
      <PageHeader
        title="New project"
        subtitle="Describe what you want. The planner splits it into tasks for the agents; you review the plan before anything runs."
      />
      <Composer />
    </>
  )
}

export function Projects() {
  const page = useResource('projects', (s) => api.projects({ limit: 100 }, s), {
    pollMs: 4000,
    keepPolling: (d) => d.items.some((p) => p.active),
  })
  const [confirmDialog, ask] = useConfirm()
  const [notice, setNotice] = useState<string>()

  const deleteProject = (p: ProjectSummary) =>
    ask({
      title: 'Delete project?',
      body: (
        <>
          <strong>{p.name}</strong>: its {p.executions} run{p.executions === 1 ? '' : 's'} and all workspace files are
          deleted permanently. Chats that used it as context are kept, without the project. This cannot be undone.
        </>
      ),
      action: async () => {
        await api.deleteProject(p.project_id)
        page.reload()
      },
    })
  const deleteAll = () =>
    ask({
      title: 'Delete all projects?',
      body: (
        <>
          Every project, with all its runs and workspace files, is deleted permanently. Projects with a run in progress
          are skipped. Chats are kept. This cannot be undone.
        </>
      ),
      confirmLabel: 'Delete all',
      action: async () => {
        const result = await api.deleteAllProjects()
        setNotice(
          `Deleted ${result.deleted} project${result.deleted === 1 ? '' : 's'}` +
            (result.skipped_active ? `; ${result.skipped_active} with a run in progress kept.` : '.'),
        )
        page.reload()
      },
    })

  return (
    <>
      {confirmDialog}
      <PageHeader
        title="Projects"
        subtitle="Each project keeps one workspace and the history of every run. Open one to continue working on it."
        actions={
          <>
            {page.data && page.data.items.length > 0 && (
              <button className="btn btn-danger" onClick={deleteAll}>
                Delete all
              </button>
            )}
            <a className="btn btn-primary" href={href('/projects/new')}>
              New project
            </a>
          </>
        }
      />
      {notice && (
        <div className="alert alert-info">
          <div>{notice}</div>
        </div>
      )}
      {page.error && !page.data && <ErrorBox error={page.error} onRetry={page.reload} />}
      {page.loading && <Spinner label="Loading projects…" />}
      {page.data && page.data.items.length === 0 && (
        <Card>
          <Empty title="No projects yet">
            <a href={href('/projects/new')}>Start your first project</a>, or think it through first in{' '}
            <a href={href('/chat')}>Chat</a>.
          </Empty>
        </Card>
      )}
      {page.data && page.data.items.length > 0 && (
        <div className="project-grid">
          {page.data.items.map((p) => (
            <ProjectCard key={p.project_id} project={p} onDelete={() => deleteProject(p)} />
          ))}
        </div>
      )}
    </>
  )
}

function ProjectCard({ project: p, onDelete }: { project: ProjectSummary; onDelete: () => void }) {
  return (
    <div className="card-wrap">
    <a className="project-card" href={href(`/projects/${p.project_id}`)}>
      <div className="project-card-head">
        <strong className="project-name">{p.name}</strong>
        <StatusBadge status={p.last_status} />
      </div>
      <div className="muted small ellipsis">Last: {p.last_objective}</div>
      <div className="project-card-meta small muted">
        <span>
          {p.executions} run{p.executions === 1 ? '' : 's'}
        </span>
        <span>{p.last_provider}/{p.last_model}</span>
        <span>{fmtTokens(p.usage.input_tokens + p.usage.output_tokens)} tokens</span>
        <span className="push">{fmtAgo(p.updated_at)}</span>
      </div>
    </a>
      {!p.active && (
        <button className="card-delete" title="Delete project" aria-label={`Delete project ${p.name}`} onClick={onDelete}>
          ×
        </button>
      )}
    </div>
  )
}

type Tab = 'work' | 'files'

export function ProjectDetailPage({ route }: { route: Route }) {
  const id = route.path[1]
  const tab: Tab = route.query.get('tab') === 'files' ? 'files' : 'work'
  const detail = useResource(`project:${id}`, (s) => api.project(id, s), {
    pollMs: 2500,
    keepPolling: (d) => d.project.active,
  })
  const [renaming, setRenaming] = useState<string>()
  const [renameError, setRenameError] = useState<Error>()
  const [confirmDialog, ask] = useConfirm()

  if (detail.error && !detail.data)
    return (
      <>
        <PageHeader title="Project" subtitle={<code>{id}</code>} />
        <ErrorBox error={detail.error} onRetry={detail.reload} title="Cannot load project" />
        <a className="link" href={href('/projects')}>
          ← All projects
        </a>
      </>
    )
  if (!detail.data) return <Spinner label="Loading project…" />
  const { project, executions } = detail.data

  const saveName = async () => {
    if (renaming === undefined || !renaming.trim() || renaming.trim() === project.name) {
      setRenaming(undefined)
      return
    }
    try {
      await api.renameProject(id, renaming.trim())
      setRenaming(undefined)
      setRenameError(undefined)
      detail.reload()
    } catch (err) {
      setRenameError(err as Error)
    }
  }
  const setTab = (t: Tab) => navigate(`/projects/${id}`, { tab: t === 'work' ? undefined : t })

  const deleteProject = () =>
    ask({
      title: 'Delete project?',
      body: (
        <>
          <strong>{project.name}</strong>: its {project.executions} run{project.executions === 1 ? '' : 's'} and{' '}
          {detail.data?.total_files ?? 0} workspace file{detail.data?.total_files === 1 ? '' : 's'} are deleted
          permanently. Chats that used it as context are kept, without the project. This cannot be undone.
        </>
      ),
      action: async () => {
        await api.deleteProject(id)
        navigate('/projects')
      },
    })
  const deleteRun = (executionId: string, label: string) =>
    ask({
      title: 'Delete this run?',
      body: (
        <>
          Run <strong>{label}</strong> (plan, task outputs, report) is deleted permanently. The project's files stay.
          {executions.length === 1 && ' It is the only run, so the project and its files are deleted too.'}
        </>
      ),
      action: async () => {
        await api.deleteExecution(executionId)
        if (executions.length === 1) navigate('/projects')
        else detail.reload()
      },
    })

  return (
    <>
      {confirmDialog}
      <div className="crumbs">
        <a href={href('/projects')}>Projects</a> / <code>{shortId(id)}</code>
      </div>
      <div className="page-head">
        <div>
          {renaming === undefined ? (
            <h1 className="editable" title="Rename" onClick={() => setRenaming(project.name)}>
              {project.name} <span className="edit-hint">✎</span>
            </h1>
          ) : (
            <input
              className="title-input"
              autoFocus
              value={renaming}
              maxLength={120}
              onChange={(e) => setRenaming(e.target.value)}
              onBlur={saveName}
              onKeyDown={(e) => {
                if (e.key === 'Enter') void saveName()
                if (e.key === 'Escape') setRenaming(undefined)
              }}
            />
          )}
          <div className="muted head-meta">
            <StatusBadge status={project.last_status} />
            <span>
              {project.executions} run{project.executions === 1 ? '' : 's'}
            </span>
            <span>
              {detail.data.total_files} files · {fmtBytes(detail.data.total_bytes)}
            </span>
            <span>started {fmtAgo(project.created_at)}</span>
          </div>
        </div>
        <div className="page-actions">
          <button className="btn" onClick={() => navigate('/chat', { project: id })}>
            Chat about this project
          </button>
          <button
            className="btn btn-danger"
            onClick={deleteProject}
            disabled={project.active}
            title={project.active ? 'A run is in progress' : 'Delete project'}
          >
            Delete project
          </button>
        </div>
      </div>
      {renameError && <ErrorBox error={renameError} title="Rename failed" />}

      <div className="tabs" role="tablist">
        <button role="tab" aria-selected={tab === 'work'} className={`tab ${tab === 'work' ? 'on' : ''}`} onClick={() => setTab('work')}>
          Continue & history
        </button>
        <button role="tab" aria-selected={tab === 'files'} className={`tab ${tab === 'files' ? 'on' : ''}`} onClick={() => setTab('files')}>
          Files ({detail.data.total_files})
        </button>
      </div>

      {tab === 'work' && (
        <>
          <Composer key={id} project={project} />
          <Card title={`Runs (${executions.length})`}>
            <ol className="timeline">
              {executions.map((e, i) => (
                <li key={e.execution_id} className={`tl-item tl-${e.status}`}>
                  <a href={href(`/executions/${e.execution_id}`)} className="tl-link">
                    <div className="tl-head">
                      <span className="tl-num">#{executions.length - i}</span>
                      <span className="tl-objective">{e.objective}</span>
                      <StatusBadge status={e.status} />
                    </div>
                    <div className="muted small tl-meta">
                      <span>{fmtAgo(e.created_at)}</span>
                      <span>{e.provider}/{e.model}</span>
                      <span>
                        {e.counts.completed}/{e.counts.total} tasks
                      </span>
                      <span>{e.tool_calls} tool calls</span>
                      <span>{fmtDuration(e.duration_ms)}</span>
                      {e.error && <span className="bad">{e.error.code}</span>}
                    </div>
                    {['planning', 'pending', 'running'].includes(e.status) && <Progress value={e.progress} status={e.status} />}
                  </a>
                  {!['planning', 'pending', 'running'].includes(e.status) && (
                    <button
                      className="card-delete"
                      title="Delete run"
                      aria-label={`Delete run ${executions.length - i}`}
                      onClick={() => deleteRun(e.execution_id, `#${executions.length - i}`)}
                    >
                      ×
                    </button>
                  )}
                </li>
              ))}
            </ol>
          </Card>
        </>
      )}
      {tab === 'files' && (
        <Card title="Workspace files">
          <FileBrowser scope="projects" id={id} live={project.active} onChange={detail.reload} />
        </Card>
      )}
    </>
  )
}
