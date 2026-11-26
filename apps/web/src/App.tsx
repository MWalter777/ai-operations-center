import { api } from './api/client'
import { Empty } from './components'
import { href, useResource, useRoute } from './lib'
import { Batch } from './pages/Batch'
import { Chat } from './pages/Chat'
import { Dashboard } from './pages/Dashboard'
import { ExecutionDetail } from './pages/ExecutionDetail'
import { Executions } from './pages/Executions'
import { NewProject, ProjectDetailPage, Projects } from './pages/Projects'
import { Settings } from './pages/Settings'

const NAV = [
  { path: '/', label: 'Dashboard', match: [''] },
  { path: '/projects', label: 'Projects', match: ['projects', 'new', 'workspaces'] },
  { path: '/chat', label: 'Chat', match: ['chat'] },
  { path: '/batch', label: 'Batch', match: ['batch'] },
  { path: '/executions', label: 'Runs', match: ['executions'] },
  { path: '/settings', label: 'Settings', match: ['settings'] },
]

function ApiStatus() {
  const health = useResource('health', (s) => api.health(s), { pollMs: 10000, keepPolling: () => true })
  const ok = !!health.data && !health.error
  return (
    <div className={`api-status ${health.loading ? '' : ok ? 'ok' : 'bad'}`} title={health.error?.message}>
      <span className="dot" />
      {health.loading ? 'connecting…' : ok ? `API v${health.data?.version}` : 'API offline'}
    </div>
  )
}

export default function App() {
  const route = useRoute()
  const [section, sub] = route.path

  let page
  if (section === undefined) page = <Dashboard />
  else if ((section === 'projects' && sub === 'new') || section === 'new') page = <NewProject />
  else if (section === 'projects' && sub) page = <ProjectDetailPage key={sub} route={route} />
  else if (section === 'projects' || section === 'workspaces') page = <Projects />
  else if (section === 'chat') page = <Chat key={`${sub ?? ''}|${route.query.get('project') ?? ''}`} route={route} />
  else if (section === 'batch') page = <Batch route={route} />
  else if (section === 'executions' && sub) page = <ExecutionDetail key={sub} route={route} />
  else if (section === 'executions') page = <Executions route={route} />
  else if (section === 'settings') page = <Settings />
  else
    page = (
      <Empty title="Page not found">
        <a href={href('/')}>Go to the dashboard</a>
      </Empty>
    )

  return (
    <div className="shell">
      <header className="topbar">
        <a className="brand" href={href('/')}>
          <span className="logo">◆</span> AI Operations Center
        </a>
        <nav className="nav">
          {NAV.map((n) => (
            <a key={n.path} href={href(n.path)} className={n.match.includes(section ?? '') ? 'on' : ''}>
              {n.label}
            </a>
          ))}
        </nav>
        <a className="btn btn-primary btn-sm topbar-cta" href={href('/projects/new')}>
          + New project
        </a>
        <ApiStatus />
      </header>
      <main className={`main ${section === 'chat' ? 'main-chat' : ''}`}>{page}</main>
    </div>
  )
}
