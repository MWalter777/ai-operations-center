import { useState, type ReactNode } from 'react'
import { ConfirmDialog } from './components'

export interface ConfirmRequest {
  title: string
  body?: ReactNode
  confirmLabel?: string
  /** Runs when the user confirms. The modal stays open (busy) until it settles;
   *  a rejection is shown inside the modal. */
  action: () => Promise<unknown>
}

/**
 * In-app confirmation for destructive actions (never window.confirm).
 * Render the returned element once; call ``ask`` to open it.
 */
export function useConfirm(): [ReactNode, (request: ConfirmRequest) => void] {
  const [request, setRequest] = useState<ConfirmRequest>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<Error>()

  const close = () => {
    setRequest(undefined)
    setError(undefined)
  }
  const confirm = async () => {
    if (!request) return
    setBusy(true)
    setError(undefined)
    try {
      await request.action()
      close()
    } catch (err) {
      setError(err as Error)
    } finally {
      setBusy(false)
    }
  }

  const dialog = (
    <ConfirmDialog
      open={request !== undefined}
      title={request?.title ?? ''}
      confirmLabel={request?.confirmLabel}
      busy={busy}
      error={error}
      onConfirm={() => void confirm()}
      onCancel={close}
    >
      {request?.body}
    </ConfirmDialog>
  )
  const ask = (next: ConfirmRequest) => {
    setError(undefined)
    setRequest(next)
  }
  return [dialog, ask]
}
