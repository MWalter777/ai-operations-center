import { useEffect, useRef, type ReactNode } from 'react'
import type { ExecutionStatus, TaskStatus } from './api/types'

const LABELS: Record<string, string> = {
  completed_with_errors: 'partial',
  planning: 'planning',
}

export function StatusBadge({ status }: { status: ExecutionStatus | TaskStatus | string }) {
  return (
    <span className={`badge s-${status}`}>
      <span className="dot" />
      {LABELS[status] ?? status.replace(/_/g, ' ')}
    </span>
  )
}

export function Spinner({ label }: { label?: string }) {
  return (
    <div className="spinner-row" role="status">
      <span className="spinner" />
      {label && <span className="muted">{label}</span>}
    </div>
  )
}

export function ErrorBox({ error, onRetry, title }: { error: Error; onRetry?: () => void; title?: string }) {
  const code = (error as { code?: string }).code
  return (
    <div className="alert alert-error" role="alert">
      <div>
        <strong>{title ?? 'Something went wrong'}</strong>
        {code && <code className="code-chip">{code}</code>}
        <div className="alert-msg">{error.message}</div>
      </div>
      {onRetry && (
        <button className="btn btn-sm" onClick={onRetry}>
          Retry
        </button>
      )}
    </div>
  )
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="empty">
      <div className="empty-title">{title}</div>
      {children && <div className="muted">{children}</div>}
    </div>
  )
}

export function Progress({ value, status }: { value: number; status?: string }) {
  return (
    <div className={`progress ${status ? `p-${status}` : ''}`} aria-valuenow={value} role="progressbar">
      <div className="progress-fill" style={{ width: `${Math.max(0, Math.min(100, value))}%` }} />
    </div>
  )
}

export function Card({
  title,
  actions,
  children,
  className = '',
}: {
  title?: ReactNode
  actions?: ReactNode
  children: ReactNode
  className?: string
}) {
  return (
    <section className={`card ${className}`}>
      {(title || actions) && (
        <header className="card-head">
          {title && <h2>{title}</h2>}
          {actions && <div className="card-actions">{actions}</div>}
        </header>
      )}
      {children}
    </section>
  )
}

export function Stat({ label, value, hint, tone }: { label: string; value: ReactNode; hint?: ReactNode; tone?: string }) {
  return (
    <div className={`stat ${tone ? `tone-${tone}` : ''}`}>
      <div className="stat-label">{label}</div>
      <div className="stat-value">{value}</div>
      {hint && <div className="stat-hint">{hint}</div>}
    </div>
  )
}

export function AgentTag({ agent }: { agent: string }) {
  return <span className={`agent a-${agent}`}>{agent}</span>
}

export function PageHeader({ title, subtitle, actions }: { title: string; subtitle?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="page-head">
      <div>
        <h1>{title}</h1>
        {subtitle && <div className="muted">{subtitle}</div>}
      </div>
      {actions && <div className="page-actions">{actions}</div>}
    </div>
  )
}

/**
 * In-app confirmation modal (never window.confirm). Uses <dialog> for focus
 * trapping and Escape; clicking the backdrop or Escape cancels.
 */
export function ConfirmDialog({
  open,
  title,
  children,
  confirmLabel = 'Delete',
  tone = 'danger',
  busy = false,
  error,
  onConfirm,
  onCancel,
}: {
  open: boolean
  title: string
  children?: ReactNode
  confirmLabel?: string
  tone?: 'danger' | 'primary'
  busy?: boolean
  /** Shown inside the modal, e.g. when the action failed. */
  error?: Error
  onConfirm: () => void
  onCancel: () => void
}) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const dialog = ref.current
    if (!dialog) return
    if (open && !dialog.open) dialog.showModal()
    if (!open && dialog.open) dialog.close()
  }, [open])

  return (
    <dialog
      ref={ref}
      className="modal"
      aria-labelledby="modal-title"
      onCancel={(e) => {
        e.preventDefault()
        if (!busy) onCancel()
      }}
      onClick={(e) => {
        if (e.target === e.currentTarget && !busy) onCancel()
      }}
    >
      {open && (
        <div className="modal-body">
          <h2 id="modal-title" className="modal-title">
            {title}
          </h2>
          {children && <div className="modal-text">{children}</div>}
          {error && <ErrorBox error={error} title="Could not complete this" />}
          <div className="modal-actions">
            <button className="btn" onClick={onCancel} disabled={busy} autoFocus>
              Cancel
            </button>
            <button className={`btn ${tone === 'danger' ? 'btn-danger-solid' : 'btn-primary'}`} onClick={onConfirm} disabled={busy}>
              {busy ? 'Working…' : confirmLabel}
            </button>
          </div>
        </div>
      )}
    </dialog>
  )
}
