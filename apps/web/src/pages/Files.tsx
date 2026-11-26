import { useState } from 'react'
import { api, type FileScope } from '../api/client'
import { Empty, ErrorBox, Spinner } from '../components'
import { fmtAgo, fmtBytes, useResource } from '../lib'
import { useConfirm } from '../useConfirm'

/** Files in a project's workspace. Everything is read through the API, which
 *  confines access to workspace/<project_id>/. */
export function FileBrowser({
  scope,
  id,
  live = false,
  onChange,
}: {
  scope: FileScope
  id: string
  live?: boolean
  /** Called after a file was deleted (e.g. to refresh totals elsewhere). */
  onChange?: () => void
}) {
  const [confirmDialog, ask] = useConfirm()
  // Files are deleted through the project; not while a run may be writing them.
  const deletable = scope === 'projects' && !live
  const listing = useResource(`files:${scope}:${id}`, (s) => api.files(scope, id, s), {
    pollMs: 3000,
    keepPolling: () => live,
  })
  const [selected, setSelected] = useState<string>()
  const preview = useResource(selected ? `${scope}:${id}:${selected}` : null, (s) =>
    api.fileContent(scope, id, selected ?? '', s),
  )

  if (listing.error && !listing.data) return <ErrorBox error={listing.error} onRetry={listing.reload} />
  if (listing.loading) return <Spinner label="Loading files…" />
  const data = listing.data
  if (!data || data.total_files === 0)
    return (
      <Empty title="No files yet">
        Files appear when an agent writes them with the <code>write_file</code> tool, which needs a provider with
        tool calling (Anthropic or OpenAI). Text-only runs (Ollama, demo) produce no files.
      </Empty>
    )

  const deleteFile = (path: string) =>
    ask({
      title: 'Delete this file?',
      body: (
        <>
          <code>{path}</code> is deleted permanently from the project workspace. This cannot be undone.
        </>
      ),
      action: async () => {
        await api.deleteProjectFile(id, path)
        if (selected === path) setSelected(undefined)
        listing.reload()
        onChange?.()
      },
    })

  return (
    <div className="files">
      {confirmDialog}
      <div className="file-list">
        <div className="muted small file-total">
          {data.total_files} file{data.total_files === 1 ? '' : 's'} · {fmtBytes(data.total_bytes)}
        </div>
        <ul>
          {data.files.map((f) => (
            <li key={f.path}>
              <button className={`file-item ${selected === f.path ? 'on' : ''}`} onClick={() => setSelected(f.path)}>
                <span className="file-path">{f.path}</span>
                <span className="muted small">
                  {fmtBytes(f.size_bytes)} · {fmtAgo(f.modified_at)}
                </span>
              </button>
            </li>
          ))}
        </ul>
      </div>
      <div className="file-preview">
        {!selected && <div className="muted small">Select a file to preview it.</div>}
        {selected && (
          <>
            <div className="file-preview-head">
              <code>{selected}</code>
              <span className="file-preview-actions">
                <a className="btn btn-sm" href={api.downloadUrl(scope, id, selected)} download>
                  Download
                </a>
                {deletable && (
                  <button className="btn btn-sm btn-danger" onClick={() => deleteFile(selected)}>
                    Delete
                  </button>
                )}
              </span>
            </div>
            {preview.loading && <Spinner />}
            {preview.error && <ErrorBox error={preview.error} onRetry={preview.reload} />}
            {preview.data && preview.data.binary && (
              <div className="muted small">Binary file ({fmtBytes(preview.data.size_bytes)}). Download to inspect it.</div>
            )}
            {preview.data && !preview.data.binary && (
              <>
                <pre className="code">{preview.data.content}</pre>
                {preview.data.truncated && <div className="muted small">Preview truncated. Download for the full file.</div>}
              </>
            )}
          </>
        )}
      </div>
    </div>
  )
}
