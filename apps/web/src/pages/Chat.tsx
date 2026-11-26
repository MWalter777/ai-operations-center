import { Fragment, useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { api } from '../api/client'
import type { ChatMessage, Conversation } from '../api/types'
import { ErrorBox, Spinner } from '../components'
import { fmtAgo, fmtDuration, fmtTokens, href, navigate, useResource, type Route } from '../lib'
import { ModelPicker, ProviderNotes } from '../ModelPicker'
import { defaultModel, setPrefill, type ModelChoice } from '../prefs'

/** Plain text with ``` fenced code blocks rendered as code. */
function MessageText({ text }: { text: string }) {
  const parts = text.split(/```[^\n]*\n?/)
  return (
    <>
      {parts.map((part, i) =>
        i % 2 === 1 ? (
          <pre key={i} className="code chat-code">
            {part.replace(/\n$/, '')}
          </pre>
        ) : (
          part && (
            <div key={i} className="chat-text">
              {part}
            </div>
          )
        ),
      )}
    </>
  )
}

export function Chat({ route }: { route: Route }) {
  const conversationId = route.path[1]
  const projectFromQuery = route.query.get('project') ?? null
  const list = useResource('conversations', (s) => api.conversations(s))
  const providers = useResource('providers', (s) => api.providers(s))
  const projects = useResource('projects-all', (s) => api.projects({ limit: 200 }, s))
  const loaded = useResource(conversationId ? `conv:${conversationId}` : null, (s) => api.conversation(conversationId, s))

  // Latest server copy after a send/update (fresher than `loaded`).
  const [latest, setLatest] = useState<Conversation>()
  const [draftChoice, setDraftChoice] = useState<ModelChoice>()
  const [draftProject, setDraftProject] = useState<string | null>(projectFromQuery)
  const [input, setInput] = useState('')
  // The turn in flight: the user's text and the reply streamed so far.
  const [pendingTurn, setPendingTurn] = useState<{ user: string; reply: string }>()
  const pending = pendingTurn?.user
  const [error, setError] = useState<Error>()
  const bottom = useRef<HTMLDivElement>(null)
  const scroller = useRef<HTMLDivElement>(null)
  const stickToBottom = useRef(true)
  const abort = useRef<AbortController | null>(null)

  // Leaving the page stops generation; the server keeps what arrived so far.
  useEffect(() => () => abort.current?.abort(), [])

  const conversation = latest?.conversation_id === conversationId ? latest : loaded.data
  const choice: ModelChoice = conversation
    ? { provider: conversation.provider, model: conversation.model }
    : (draftChoice ?? defaultModel(providers.data))
  const projectId = conversation ? conversation.project_id : draftProject
  const provider = providers.data?.find((p) => p.name === choice.provider)
  const project = projects.data?.items.find((p) => p.project_id === projectId)
  const messages = conversation?.messages ?? []

  // Follow the reply while it streams, unless the user scrolled up to read.
  useEffect(() => {
    if (stickToBottom.current) bottom.current?.scrollIntoView({ block: 'end' })
  }, [messages.length, pendingTurn, conversationId])
  const onScroll = () => {
    const el = scroller.current
    if (el) stickToBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80
  }

  const update = async (body: { provider?: string; model?: string; project_id?: string | null }) => {
    if (!conversation) return
    try {
      setLatest(await api.updateConversation(conversation.conversation_id, body))
      list.reload()
    } catch (err) {
      setError(err as Error)
    }
  }

  const send = async () => {
    const content = input.trim()
    if (!content || pending) return
    if (!choice.model.trim()) {
      setError(new Error('Choose a model first.'))
      return
    }
    setPendingTurn({ user: content, reply: '' })
    setInput('')
    setError(undefined)
    stickToBottom.current = true
    const controller = new AbortController()
    abort.current = controller
    let target = conversation
    let reply = ''
    let kept = false // the turn was stored: show it under the conversation's own URL
    try {
      if (!target) {
        target = await api.createConversation({ provider: choice.provider, model: choice.model, project_id: projectId })
      }
      const updated = await api.streamMessage(
        target.conversation_id,
        content,
        (text) => {
          reply += text
          setPendingTurn({ user: content, reply })
        },
        controller.signal,
      )
      setLatest(updated)
      kept = true
    } catch (err) {
      if (err instanceof DOMException && err.name === 'AbortError') {
        // Stopped by the user. The server saves the partial reply (if any text
        // arrived); mirror that locally so it doesn't vanish.
        if (target && reply.trim()) {
          kept = true
          const now = new Date().toISOString()
          const base = { created_at: now, usage: null, duration_ms: null }
          setLatest({
            ...target,
            title: target.title || content.slice(0, 80),
            messages: [
              ...target.messages,
              { ...base, id: `local-u-${now}`, role: 'user', content, provider: null, model: null },
              { ...base, id: `local-a-${now}`, role: 'assistant', content: reply, provider: target.provider,
                model: target.model, stopped: true },
            ],
          })
        } else setInput(content)
      } else {
        setError(err as Error)
        setInput(content) // nothing was stored; let the user resend
      }
    } finally {
      abort.current = null
      setPendingTurn(undefined)
      list.reload()
      if (kept && target && target.conversation_id !== conversationId) navigate(`/chat/${target.conversation_id}`)
    }
  }

  const stop = () => abort.current?.abort()

  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault()
      void send()
    }
  }

  const remove = async () => {
    if (!conversation || !window.confirm(`Delete "${conversation.title || 'this conversation'}"? This cannot be undone.`)) return
    try {
      await api.deleteConversation(conversation.conversation_id)
      list.reload()
      navigate('/chat')
    } catch (err) {
      setError(err as Error)
    }
  }

  const runAsObjective = (text: string) => {
    setPrefill(text.slice(0, 4000), projectId)
    navigate(projectId ? `/projects/${projectId}` : '/projects/new')
  }

  return (
    <div className="chat">
      <aside className="chat-side">
        <a className="btn btn-primary chat-new" href={href('/chat')} onClick={() => setLatest(undefined)}>
          + New chat
        </a>
        {list.loading && <Spinner />}
        {list.error && <ErrorBox error={list.error} onRetry={list.reload} />}
        {list.data && list.data.items.length === 0 && <div className="muted small chat-empty-list">No conversations yet.</div>}
        <ul className="chat-list">
          {list.data?.items.map((c) => (
            <li key={c.conversation_id}>
              <a href={href(`/chat/${c.conversation_id}`)} className={c.conversation_id === conversationId ? 'on' : ''}>
                <div className="ellipsis">{c.title}</div>
                <div className="muted small ellipsis">
                  {c.model} · {fmtAgo(c.updated_at)}
                </div>
              </a>
            </li>
          ))}
        </ul>
      </aside>

      <section className="chat-main">
        <header className="chat-head">
          <div className="chat-title ellipsis">{conversation?.title || 'New conversation'}</div>
          <div className="chat-controls">
            <ModelPicker
              compact
              providers={providers.data}
              value={choice}
              onChange={(next) => (conversation ? void update(next) : setDraftChoice(next))}
            />
            <select
              aria-label="Project context"
              value={projectId ?? ''}
              onChange={(e) => {
                const value = e.target.value || null
                if (conversation) void update({ project_id: value })
                else setDraftProject(value)
              }}
            >
              <option value="">No project context</option>
              {projects.data?.items.map((p) => (
                <option key={p.project_id} value={p.project_id}>
                  Project: {p.name}
                </option>
              ))}
            </select>
            {conversation && (
              <button className="btn btn-sm btn-danger" onClick={remove} title="Delete conversation">
                Delete
              </button>
            )}
          </div>
        </header>

        <div className="chat-scroll" ref={scroller} onScroll={onScroll}>
          {conversationId && loaded.loading && !conversation && <Spinner label="Loading conversation…" />}
          {conversationId && loaded.error && !conversation && (
            <ErrorBox error={loaded.error} onRetry={loaded.reload} title="Cannot load conversation" />
          )}
          {messages.length === 0 && !pending && !(conversationId && loaded.loading) && (
            <div className="chat-welcome">
              <h2>Chat with a model</h2>
              <p className="muted">
                Think through an idea, ask questions or paste code. Chat only talks: it cannot run agents or change
                files. When you're ready, use <strong>Run this</strong> on a message to turn it into a{' '}
                {project ? 'new run of the project' : 'new project'}.
              </p>
              {project && (
                <p className="muted small">
                  The model sees a summary of <a href={href(`/projects/${project.project_id}`)}>{project.name}</a>: its
                  runs and small files.
                </p>
              )}
            </div>
          )}
          {messages.map((m) => (
            <Message key={m.id} message={m} onRun={runAsObjective} />
          ))}
          {pending && (
            <Fragment>
              <div className="msg msg-user">
                <div className="bubble">
                  <MessageText text={pending} />
                </div>
              </div>
              <div className="msg msg-assistant">
                {pendingTurn?.reply ? (
                  <div className="bubble streaming">
                    <MessageText text={pendingTurn.reply} />
                  </div>
                ) : (
                  <div className="bubble typing" aria-label="Waiting for the reply">
                    <span />
                    <span />
                    <span />
                  </div>
                )}
              </div>
            </Fragment>
          )}
          <div ref={bottom} />
        </div>

        <footer className="chat-compose">
          <ProviderNotes provider={provider} forAgents={false} />
          {error && <ErrorBox error={error} title="Message not sent" />}
          <div className="compose-row">
            <textarea
              rows={2}
              value={input}
              maxLength={20000}
              placeholder={project ? `Ask about ${project.name}…` : 'Message… (Enter to send, Shift+Enter for a new line)'}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={onKey}
            />
            {pending ? (
              <button className="btn" onClick={stop} title="Stop generating (the text so far is kept)">
                ■ Stop
              </button>
            ) : (
              <button className="btn btn-primary" onClick={() => void send()} disabled={!input.trim()}>
                Send
              </button>
            )}
          </div>
        </footer>
      </section>
    </div>
  )
}

function Message({ message: m, onRun }: { message: ChatMessage; onRun: (text: string) => void }) {
  const [copied, setCopied] = useState(false)
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(m.content)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1200)
    } catch {
      /* clipboard unavailable */
    }
  }
  return (
    <div className={`msg msg-${m.role}`}>
      <div className="bubble">
        <MessageText text={m.content} />
      </div>
      <div className="msg-meta muted small">
        {m.role === 'assistant' && m.model && <span>{m.model}</span>}
        {m.stopped && <span className="warn">stopped</span>}
        {m.usage && <span>{fmtTokens(m.usage.input_tokens + m.usage.output_tokens)} tok</span>}
        {m.duration_ms !== null && <span>{fmtDuration(m.duration_ms)}</span>}
        <button className="msg-action" onClick={copy}>
          {copied ? 'Copied' : 'Copy'}
        </button>
        <button className="msg-action" onClick={() => onRun(m.content)} title="Use this text as the objective of a run">
          Run this →
        </button>
      </div>
    </div>
  )
}
