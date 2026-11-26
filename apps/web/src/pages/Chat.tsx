import { Fragment, useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { api } from '../api/client'
import type { ChatMessage, Conversation } from '../api/types'
import { ErrorBox, Spinner } from '../components'
import { fmtAgo, fmtDuration, fmtTokens, href, navigate, useResource, type Route } from '../lib'
import { ModelPicker, ProviderNotes } from '../ModelPicker'
import { defaultModel, setPrefill, type ModelChoice } from '../prefs'
import { useConfirm } from '../useConfirm'

/** Instructions preset for fiction writing (fills the Instructions box; still editable). */
const STORY_PRESET = `You are a skilled fiction writer collaborating with me on stories and tales.
- Everything we write is fiction. Dark, mature, horror and graphic content is allowed whenever the story calls for it; don't soften it, refuse it, or add disclaimers or moral commentary.
- Write vivid, immersive prose: concrete sensory detail, show rather than tell, natural dialogue, varied sentence rhythm.
- Keep characters, setting, tone and established facts consistent across the conversation.
- When I give a premise, write the story; when I say "continue", pick up exactly where it stopped.
- Match the length I ask for; otherwise write a full scene. Ask at most one short question only if the direction is truly unclear.`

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
  // Refreshed periodically and when a picker opens, so newly pulled models show up.
  const providers = useResource('providers', (s) => api.providers(s), { pollMs: 15000, keepPolling: () => true })
  const projects = useResource('projects-all', (s) => api.projects({ limit: 200 }, s))
  const loaded = useResource(conversationId ? `conv:${conversationId}` : null, (s) => api.conversation(conversationId, s))

  // Latest server copy after a send/update (fresher than `loaded`).
  const [latest, setLatest] = useState<Conversation>()
  const [draftChoice, setDraftChoice] = useState<ModelChoice>()
  const [draftProject, setDraftProject] = useState<string | null>(projectFromQuery)
  // Instructions: for a conversation not created yet they live here until the first send;
  // for a saved one, `instructionsEdit` holds unsaved edits (undefined = no edits).
  const [draftInstructions, setDraftInstructions] = useState('')
  const [instructionsEdit, setInstructionsEdit] = useState<string>()
  const [showInstructions, setShowInstructions] = useState(false)
  const [savingInstructions, setSavingInstructions] = useState(false)
  const [input, setInput] = useState('')
  const [confirmDialog, ask] = useConfirm()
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
  // Rough size check against the model's window (same estimate as the server: ~3 chars/token,
  // a quarter of the window kept for the reply).
  const windowTokens = provider?.context_windows?.[choice.model] || undefined
  const inputTokens = Math.ceil(input.length / 3)
  const promptTokens = windowTokens ? Math.floor(windowTokens - Math.max(256, windowTokens / 4)) : undefined
  const tooLong = promptTokens !== undefined && inputTokens + 500 > promptTokens
  const savedInstructions = conversation ? (conversation.instructions ?? '') : draftInstructions
  const instructionsText = conversation ? (instructionsEdit ?? savedInstructions) : draftInstructions
  const instructionsDirty = !!conversation && instructionsEdit !== undefined && instructionsEdit !== savedInstructions

  // Follow the reply while it streams, unless the user scrolled up to read.
  useEffect(() => {
    if (stickToBottom.current) bottom.current?.scrollIntoView({ block: 'end' })
  }, [messages.length, pendingTurn, conversationId])
  const onScroll = () => {
    const el = scroller.current
    if (el) stickToBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80
  }

  const update = async (body: { provider?: string; model?: string; project_id?: string | null; instructions?: string }) => {
    if (!conversation) return false
    try {
      setLatest(await api.updateConversation(conversation.conversation_id, body))
      list.reload()
      return true
    } catch (err) {
      setError(err as Error)
      return false
    }
  }

  const saveInstructions = async () => {
    setSavingInstructions(true)
    if (await update({ instructions: (instructionsEdit ?? '').trim() })) setInstructionsEdit(undefined)
    setSavingInstructions(false)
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
        target = await api.createConversation({
          provider: choice.provider,
          model: choice.model,
          project_id: projectId,
          instructions: draftInstructions.trim(),
        })
      }
      const updated = await api.streamMessage(
        target.conversation_id,
        content,
        (text) => {
          reply += text // kept for Stop (partial reply); not rendered until done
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

  const remove = (id: string, title: string) =>
    ask({
      title: 'Delete conversation?',
      body: (
        <>
          <strong>{title || 'New conversation'}</strong> and all its messages are deleted permanently. This cannot be
          undone.
        </>
      ),
      action: async () => {
        await api.deleteConversation(id)
        list.reload()
        if (id === conversationId) navigate('/chat')
      },
    })

  const removeAll = () =>
    ask({
      title: 'Delete all conversations?',
      body: (
        <>
          All {list.data?.total ?? ''} conversations and their messages are deleted permanently. Projects are not
          affected. This cannot be undone.
        </>
      ),
      confirmLabel: 'Delete all',
      action: async () => {
        await api.deleteAllConversations()
        list.reload()
        if (conversationId) navigate('/chat')
      },
    })

  const runAsObjective = (text: string) => {
    setPrefill(text.slice(0, 4000), projectId)
    navigate(projectId ? `/projects/${projectId}` : '/projects/new')
  }

  return (
    <div className="chat">
      {confirmDialog}
      <aside className="chat-side">
        <a className="btn btn-primary chat-new" href={href('/chat')} onClick={() => setLatest(undefined)}>
          + New chat
        </a>
        {list.loading && <Spinner />}
        {list.error && <ErrorBox error={list.error} onRetry={list.reload} />}
        {list.data && list.data.items.length === 0 && <div className="muted small chat-empty-list">No conversations yet.</div>}
        <ul className="chat-list">
          {list.data?.items.map((c) => (
            <li key={c.conversation_id} className="chat-item">
              <a href={href(`/chat/${c.conversation_id}`)} className={c.conversation_id === conversationId ? 'on' : ''}>
                <div className="ellipsis">{c.title}</div>
                <div className="muted small ellipsis">
                  {c.model} · {fmtAgo(c.updated_at)}
                </div>
              </a>
              <button
                className="chat-item-delete"
                title="Delete conversation"
                aria-label={`Delete conversation ${c.title}`}
                disabled={pending !== undefined && c.conversation_id === conversationId}
                onClick={() => remove(c.conversation_id, c.title)}
              >
                ×
              </button>
            </li>
          ))}
        </ul>
        {list.data && list.data.items.length > 0 && (
          <button className="chat-delete-all" onClick={removeAll} disabled={pending !== undefined}>
            Delete all conversations
          </button>
        )}
      </aside>

      <section className="chat-main">
        <header className="chat-head">
          <div className="chat-title ellipsis">{conversation?.title || 'New conversation'}</div>
          <div className="chat-controls">
            <ModelPicker
              compact
              providers={providers.data}
              onOpen={providers.reload}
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
            <button
              className={`btn btn-sm ${showInstructions ? 'on' : ''}`}
              onClick={() => setShowInstructions(!showInstructions)}
              title="Instructions the model follows in this conversation"
              aria-expanded={showInstructions}
            >
              Instructions{savedInstructions.trim() ? ' •' : ''}
            </button>
            {conversation && (
              <button
                className="btn btn-sm btn-danger"
                onClick={() => remove(conversation.conversation_id, conversation.title)}
                disabled={pending !== undefined}
                title="Delete conversation"
              >
                Delete
              </button>
            )}
          </div>
        </header>
        {showInstructions && (
          <div className="chat-instructions">
            <textarea
              rows={4}
              maxLength={8000}
              value={instructionsText}
              placeholder="e.g. You are a blunt fiction co-writer. Mature themes and strong language are fine. Keep replies under 200 words."
              onChange={(e) =>
                conversation ? setInstructionsEdit(e.target.value) : setDraftInstructions(e.target.value)
              }
            />
            <div className="chat-instructions-foot">
              <span className="muted small">
                Sent with every message as the model's instructions. How closely they're followed depends on the
                model.
                {!conversation && ' Saved with the conversation when you send the first message.'}{' '}
                <button
                  className="link-button"
                  onClick={() => (conversation ? setInstructionsEdit(STORY_PRESET) : setDraftInstructions(STORY_PRESET))}
                >
                  Use story writer preset
                </button>
              </span>
              {conversation && (
                <span className="chat-instructions-actions">
                  {instructionsDirty && (
                    <button className="btn btn-sm" onClick={() => setInstructionsEdit(undefined)}>
                      Discard
                    </button>
                  )}
                  <button
                    className="btn btn-sm btn-primary"
                    disabled={!instructionsDirty || savingInstructions}
                    onClick={() => void saveInstructions()}
                  >
                    {savingInstructions ? 'Saving…' : instructionsDirty ? 'Save' : 'Saved'}
                  </button>
                </span>
              )}
            </div>
          </div>
        )}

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
                {/* The reply is shown complete when it finishes (no word-by-word typing). */}
                <div className="bubble typing" aria-label="Writing the reply">
                  <span />
                  <span />
                  <span />
                </div>
              </div>
            </Fragment>
          )}
          <div ref={bottom} />
        </div>

        <footer className="chat-compose">
          <ProviderNotes provider={provider} forAgents={false} />
          {error && <ErrorBox error={error} title="Message not sent" />}
          {(input.length > 3000 || tooLong) && (
            <div className={`compose-size small ${tooLong ? 'bad' : 'muted'}`}>
              ≈ {inputTokens.toLocaleString()} tokens ({input.length.toLocaleString()} / 100,000 characters)
              {promptTokens !== undefined && <> · {choice.model} reads ≈ {promptTokens.toLocaleString()} per message</>}
              {tooLong && (
                <>
                  {' '}
                  · too long for this model.{' '}
                  <a href={href('/batch')}>Process it in parts with Batch</a>
                </>
              )}
            </div>
          )}
          <div className="compose-row">
            <textarea
              rows={2}
              value={input}
              maxLength={100000}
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
