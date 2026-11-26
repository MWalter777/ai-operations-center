import { useState, type ChangeEvent } from 'react'
import { api } from '../api/client'
import type { BatchJob, BatchTask } from '../api/types'
import { Empty, ErrorBox, PageHeader, Progress, Spinner, StatusBadge } from '../components'
import { fmtAgo, fmtDuration, fmtInt, fmtTokens, href, navigate, shortId, useResource, type Route } from '../lib'
import { ModelPicker } from '../ModelPicker'
import { defaultModel, type ModelChoice } from '../prefs'
import { useConfirm } from '../useConfirm'

const TEXT_MAX = 2_000_000
const FILE_MAX_BYTES = 8_000_000
const TASKS: { value: BatchTask; label: string; hint: string }[] = [
  { value: 'summarize', label: 'Summarize', hint: 'Each part is summarized, then the summaries are merged into one.' },
  { value: 'translate', label: 'Translate', hint: 'Each part is translated; the results are joined in order.' },
  { value: 'rewrite', label: 'Rewrite / edit', hint: 'Each part is rewritten following your instructions (default: improve style).' },
  { value: 'custom', label: 'Custom instruction', hint: 'Your instruction is applied to each part; the results are joined in order.' },
]
const ACTIVE = ['pending', 'running']
const RESUMABLE = ['cancelled', 'interrupted', 'failed', 'completed_with_errors']

export function Batch({ route }: { route: Route }) {
  const id = route.path[1]
  return id ? <BatchDetail key={id} id={id} /> : <BatchHome />
}

function BatchHome() {
  const providers = useResource('providers', (s) => api.providers(s), { pollMs: 15000, keepPolling: () => true })
  const jobs = useResource('batch-jobs', (s) => api.batchJobs(s), {
    pollMs: 3000,
    keepPolling: (d) => d.items.some((j) => ACTIVE.includes(j.status)),
  })
  const [picked, setPicked] = useState<ModelChoice>()
  const choice = picked ?? defaultModel(providers.data)
  const [task, setTask] = useState<BatchTask>('summarize')
  const [language, setLanguage] = useState('')
  const [instruction, setInstruction] = useState('')
  const [title, setTitle] = useState('')
  const [text, setText] = useState('')
  const [fileNote, setFileNote] = useState<string>()
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<Error>()
  const [confirmDialog, ask] = useConfirm()
  const [notice, setNotice] = useState<string>()

  const provider = providers.data?.find((p) => p.name === choice.provider)
  const window = provider?.context_windows?.[choice.model] || undefined
  const missing =
    !text.trim()
      ? 'Paste a text or open a file.'
      : !choice.model
        ? 'Pick a model.'
        : task === 'translate' && !language.trim()
          ? 'Enter the target language.'
          : task === 'custom' && !instruction.trim()
            ? 'Write the instruction.'
            : undefined

  const openFile = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (!file) return
    if (file.size > FILE_MAX_BYTES) {
      setFileNote(`${file.name} is too large (max 8 MB of text).`)
      return
    }
    const content = await file.text()
    if (content.includes('\u0000')) {
      setFileNote(`${file.name} is not a plain text file. Use .txt, .md or similar (for Word/PDF, copy the text).`)
      return
    }
    setText(content.slice(0, TEXT_MAX))
    if (!title) setTitle(file.name.replace(/\.[^.]+$/, ''))
    setFileNote(
      `${file.name}: ${fmtInt(content.length)} characters` + (content.length > TEXT_MAX ? ' (cut to 2,000,000).' : '.'),
    )
  }

  const submit = async () => {
    setSubmitting(true)
    setError(undefined)
    try {
      const job = await api.createBatch({
        provider: choice.provider,
        model: choice.model,
        task,
        text,
        title: title.trim() || undefined,
        language: task === 'translate' ? language.trim() : undefined,
        instruction: task === 'rewrite' || task === 'custom' ? instruction.trim() : undefined,
      })
      navigate(`/batch/${job.job_id}`)
    } catch (err) {
      setError(err as Error)
      setSubmitting(false)
    }
  }

  const deleteAll = () =>
    ask({
      title: 'Delete all batch jobs?',
      body: <>Every job, with its source text and result, is deleted permanently. Running jobs are skipped.</>,
      confirmLabel: 'Delete all',
      action: async () => {
        const r = await api.deleteAllBatches()
        setNotice(`Deleted ${r.deleted} job${r.deleted === 1 ? '' : 's'}` + (r.skipped_active ? `; ${r.skipped_active} running kept.` : '.'))
        jobs.reload()
      },
    })

  return (
    <>
      {confirmDialog}
      <PageHeader
        title="Batch"
        subtitle="Process a text of any length (a book, a long document) in parts that fit the model, in the background."
      />
      <section className="panel batch-form">
        <div className="batch-row">
          <ModelPicker providers={providers.data} value={choice} onChange={setPicked} onOpen={providers.reload} />
          <label className="field">
            <span>Task</span>
            <select value={task} onChange={(e) => setTask(e.target.value as BatchTask)}>
              {TASKS.map((t) => (
                <option key={t.value} value={t.value}>
                  {t.label}
                </option>
              ))}
            </select>
          </label>
          {task === 'translate' && (
            <label className="field">
              <span>Into</span>
              <input value={language} maxLength={60} placeholder="e.g. Spanish" onChange={(e) => setLanguage(e.target.value)} />
            </label>
          )}
        </div>
        <p className="muted small">{TASKS.find((t) => t.value === task)?.hint}</p>
        {(task === 'rewrite' || task === 'custom') && (
          <label className="field">
            <span>Instructions{task === 'rewrite' && ' (optional)'}</span>
            <textarea
              rows={2}
              value={instruction}
              maxLength={4000}
              placeholder={
                task === 'rewrite'
                  ? 'e.g. make it darker and more suspenseful, first person, keep the plot'
                  : 'e.g. extract every character and what they do, as a list'
              }
              onChange={(e) => setInstruction(e.target.value)}
            />
          </label>
        )}
        <label className="field">
          <span>Title (optional)</span>
          <input value={title} maxLength={120} onChange={(e) => setTitle(e.target.value)} />
        </label>
        <label className="field">
          <span className="batch-text-label">
            Text
            <span className="muted small">
              {fmtInt(text.length)} / {fmtInt(TEXT_MAX)} characters
              {text.length > 0 && <> · ≈ {fmtInt(Math.ceil(text.length / 3))} tokens</>}
              {window && <> · {choice.model} reads ≈ {fmtInt(window)} tokens at once, so it will be split into parts</>}
            </span>
          </span>
          <textarea
            className="batch-text"
            rows={12}
            value={text}
            maxLength={TEXT_MAX}
            placeholder="Paste the text here, or open a text file…"
            onChange={(e) => setText(e.target.value)}
          />
        </label>
        <div className="batch-actions">
          <label className="btn">
            Open text file…
            <input type="file" accept=".txt,.md,.markdown,.csv,.json,.html,.srt,.log,text/*" hidden onChange={(e) => void openFile(e)} />
          </label>
          {fileNote && <span className="muted small">{fileNote}</span>}
          <span className="push" />
          {missing && text && <span className="muted small">{missing}</span>}
          <button className="btn btn-primary" disabled={!!missing || submitting} onClick={() => void submit()}>
            {submitting ? 'Starting…' : 'Start batch'}
          </button>
        </div>
        {error && <ErrorBox error={error} />}
      </section>

      <div className="section-head">
        <h2>Jobs</h2>
        {jobs.data && jobs.data.items.length > 0 && (
          <button className="btn btn-sm btn-danger" onClick={deleteAll}>
            Delete all
          </button>
        )}
      </div>
      {notice && (
        <div className="alert alert-info">
          <div>{notice}</div>
        </div>
      )}
      {jobs.error && !jobs.data && <ErrorBox error={jobs.error} onRetry={jobs.reload} />}
      {!jobs.data && !jobs.error && <Spinner />}
      {jobs.data && jobs.data.items.length === 0 && <Empty title="No batch jobs yet">Start one above.</Empty>}
      {jobs.data && jobs.data.items.length > 0 && (
        <ul className="batch-list">
          {jobs.data.items.map((j) => (
            <li key={j.job_id}>
              <a className="batch-item" href={href(`/batch/${j.job_id}`)}>
                <div className="batch-item-top">
                  <strong>{j.title}</strong>
                  <StatusBadge status={j.status} />
                </div>
                <div className="muted small">
                  {j.model} · {fmtInt(j.input_chars)} chars · part {j.parts_done}/{j.parts}
                  {j.parts_failed > 0 && <span className="bad"> · {j.parts_failed} failed</span>} · {fmtAgo(j.created_at)}
                </div>
                {ACTIVE.includes(j.status) && <Progress value={j.progress * 100} status={j.status} />}
              </a>
            </li>
          ))}
        </ul>
      )}
    </>
  )
}

function BatchDetail({ id }: { id: string }) {
  const job = useResource(`batch-${id}`, (s) => api.batchJob(id, s), {
    pollMs: 2000,
    keepPolling: (d) => ACTIVE.includes(d.status),
  })
  const [confirmDialog, ask] = useConfirm()
  const [actionError, setActionError] = useState<Error>()
  const [busy, setBusy] = useState(false)
  const [open, setOpen] = useState<number>()

  if (job.error && !job.data) return <ErrorBox error={job.error} onRetry={job.reload} />
  if (!job.data) return <Spinner />
  const j: BatchJob = job.data
  const active = ACTIVE.includes(j.status)
  const done = j.chunks.filter((c) => c.status === 'completed').length
  const steps = j.chunks.length + (j.combine_status !== 'not_needed' ? 1 : 0)
  const doneSteps = done + (j.combine_status === 'completed' ? 1 : 0)

  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true)
    setActionError(undefined)
    try {
      await fn()
      job.reload()
    } catch (err) {
      setActionError(err as Error)
    } finally {
      setBusy(false)
    }
  }
  const remove = () =>
    ask({
      title: 'Delete this batch job?',
      body: (
        <>
          <strong>{j.title}</strong>: its source text, every part's output and the result are deleted permanently.
        </>
      ),
      action: async () => {
        await api.deleteBatch(j.job_id)
        navigate('/batch')
      },
    })

  return (
    <>
      {confirmDialog}
      <div className="crumbs">
        <a href={href('/batch')}>Batch</a> / <code>{shortId(j.job_id)}</code>
      </div>
      <PageHeader
        title={j.title}
        subtitle={
          <>
            <StatusBadge status={j.status} /> {j.model} · {fmtInt(j.input_chars)} characters in {j.chunks.length} part
            {j.chunks.length === 1 ? '' : 's'} of ≤ {fmtInt(j.chunk_chars)} · {fmtTokens(j.usage.input_tokens + j.usage.output_tokens)}{' '}
            tokens
          </>
        }
        actions={
          <>
            {active && (
              <button className="btn btn-danger" disabled={busy} onClick={() => void act(() => api.cancelBatch(j.job_id))}>
                Stop
              </button>
            )}
            {RESUMABLE.includes(j.status) && (
              <button className="btn btn-primary" disabled={busy} onClick={() => void act(() => api.resumeBatch(j.job_id))}>
                {j.status === 'completed_with_errors' ? 'Retry failed parts' : 'Resume'}
              </button>
            )}
            {j.result !== null && (
              <a className="btn" href={api.batchResultUrl(j.job_id)} download>
                Download result
              </a>
            )}
            {!active && (
              <button className="btn btn-danger" onClick={remove}>
                Delete
              </button>
            )}
          </>
        }
      />
      {actionError && <ErrorBox error={actionError} />}
      {j.error && <ErrorBox error={Object.assign(new Error(j.error.message), { code: j.error.code })} title="Problem" />}
      {active && (
        <div className="panel">
          <div className="batch-progress-label small">
            {j.combine_status === 'running' ? 'Merging the summaries…' : `Part ${Math.min(done + 1, j.chunks.length)} of ${j.chunks.length}`} ·{' '}
            {doneSteps}/{steps} steps done. You can leave this page; the job keeps running.
          </div>
          <Progress value={(doneSteps / steps) * 100} status={j.status} />
        </div>
      )}

      {j.result !== null && (
        <section className="panel">
          <div className="section-head">
            <h2>Result</h2>
            <span className="muted small">{fmtInt(j.result.length)} characters</span>
          </div>
          <pre className="batch-result">{j.result}</pre>
        </section>
      )}

      <section className="panel">
        <h2>Parts</h2>
        <ol className="batch-parts">
          {j.chunks.map((c) => (
            <li key={c.index} className={`batch-part s-${c.status}`}>
              <button className="batch-part-head" onClick={() => setOpen(open === c.index ? undefined : c.index)} disabled={!c.output && !c.error}>
                <span>Part {c.index + 1}</span>
                <StatusBadge status={c.status} />
                <span className="muted small">
                  {fmtInt(c.chars)} chars{c.duration_ms !== null && <> · {fmtDuration(c.duration_ms)}</>}
                  {c.attempts > 1 && <> · {c.attempts} attempts</>}
                </span>
              </button>
              {open === c.index && (
                <div className="batch-part-body">
                  {c.error && <div className="bad small">{c.error.message}</div>}
                  {c.output && <pre className="batch-result">{c.output}</pre>}
                </div>
              )}
            </li>
          ))}
        </ol>
      </section>
    </>
  )
}
