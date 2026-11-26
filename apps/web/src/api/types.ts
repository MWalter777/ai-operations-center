// Types mirroring the FastAPI response models (apps/api/routers, core/orchestrator).

export type ExecutionStatus =
  | 'planning'
  | 'pending'
  | 'running'
  | 'completed'
  | 'completed_with_errors'
  | 'failed'
  | 'cancelled'
  | 'interrupted'

export type TaskStatus = 'pending' | 'running' | 'completed' | 'failed' | 'skipped' | 'cancelled'

export type AgentType = 'researcher' | 'analyst' | 'developer' | 'qa' | 'reviewer'

export const ACTIVE_STATUSES: readonly ExecutionStatus[] = ['planning', 'pending', 'running']
export const ALL_STATUSES: readonly ExecutionStatus[] = [
  'planning',
  'pending',
  'running',
  'completed',
  'completed_with_errors',
  'failed',
  'cancelled',
  'interrupted',
]

export const isActive = (status: ExecutionStatus) => ACTIVE_STATUSES.includes(status)

export interface Usage {
  input_tokens: number
  output_tokens: number
}

export interface ErrorInfo {
  code: string
  message: string
}

export interface ToolInvocation {
  id: string
  tool: string
  permission: string | null
  arguments: Record<string, unknown>
  status: 'succeeded' | 'failed' | 'rejected'
  result: Record<string, unknown> | null
  error: ErrorInfo | null
  started_at: string
  finished_at: string
  duration_ms: number
}

export interface TaskRun {
  id: string
  title: string
  description: string
  agent_type: AgentType
  dependencies: string[]
  status: TaskStatus
  started_at: string | null
  finished_at: string | null
  duration_ms: number | null
  summary: string | null
  output: string | null
  error: ErrorInfo | null
  usage: Usage
  model: string | null
  tools_available: string[]
  tools_note: string | null
  tool_calls: ToolInvocation[]
}

export interface TaskCounts {
  total: number
  pending: number
  running: number
  completed: number
  failed: number
  skipped: number
  cancelled: number
}

export interface PlanningInfo {
  attempts: number
  repair_attempted: boolean
  repair_succeeded: boolean | null
  usage: Usage
  source: 'generated' | 'approved_draft'
}

export interface Execution {
  execution_id: string
  project_id: string
  status: ExecutionStatus
  objective: string
  summary: string
  provider: string
  model: string
  max_concurrency: number
  created_at: string
  started_at: string | null
  finished_at: string | null
  duration_ms: number | null
  planning: PlanningInfo
  tasks: TaskRun[]
  counts: TaskCounts
  progress: number
  usage: Usage
  error: ErrorInfo | null
  report: string | null
}

export interface ExecutionSummary {
  execution_id: string
  project_id: string
  status: ExecutionStatus
  objective: string
  provider: string
  model: string
  created_at: string
  started_at: string | null
  finished_at: string | null
  duration_ms: number | null
  counts: TaskCounts
  progress: number
  usage: Usage
  error: ErrorInfo | null
  agents: string[]
  tool_calls: number
}

export interface ExecutionPage {
  items: ExecutionSummary[]
  total: number
  limit: number
  offset: number
}

export interface PlanTask {
  id: string
  title: string
  description: string
  agent_type: AgentType
  dependencies: string[]
  status: TaskStatus
}

export interface ExecutionPlan {
  objective: string
  summary: string
  tasks: PlanTask[]
}

export interface ExecutionRequest {
  objective: string
  provider: string
  model: string
  temperature?: number
  max_tokens?: number
  max_concurrency?: number | null
  project_id?: string | null
}

export interface PlanDraft {
  plan_id: string
  plan: ExecutionPlan
  provider: string
  model: string
  usage: Usage
  attempts: number
  repair_attempted: boolean
  repair_succeeded: boolean | null
  created_at: string
  expires_at: string
  request: ExecutionRequest
}

export interface AgentActivity {
  agent_type: string
  total: number
  completed: number
  failed: number
  skipped: number
  cancelled: number
  running: number
  pending: number
  tool_calls: number
  input_tokens: number
  output_tokens: number
}

export interface RecentFailure {
  execution_id: string
  objective: string
  status: ExecutionStatus
  created_at: string
  task_id: string | null
  agent_type: string | null
  code: string
  message: string
}

export interface ExecutionStats {
  window: number
  executions_total: number
  by_status: Partial<Record<ExecutionStatus, number>>
  active: number
  usage: Usage
  agents: AgentActivity[]
  tools: Record<string, Record<string, number>>
  recent_failures: RecentFailure[]
}

export interface ProviderInfo {
  name: string
  label: string
  kind: 'cloud' | 'local' | 'demo' | string
  configured: boolean
  supports_tools: boolean
  supports_json: boolean
  suggested_models: string[]
  installed_models: string[] | null
  /** Tokens read per call, per installed model (Ollama). */
  context_windows?: Record<string, number> | null
  /** Installed models that support tool calling (Ollama: per model). */
  tool_models?: string[] | null
  reachable: boolean | null
  required_env: string[]
  notes: string
}

export interface WorkspaceFile {
  path: string
  size_bytes: number
  modified_at: string
}

export interface WorkspaceListing {
  execution_id: string
  files: WorkspaceFile[]
  total_files: number
  total_bytes: number
}

export interface FilePreview {
  execution_id: string
  path: string
  size_bytes: number
  binary: boolean
  content: string | null
  truncated: boolean
}

export interface SystemSettings {
  version: string
  execution: {
    default_max_concurrency: number
    max_concurrency_limit: number
    task_timeout_seconds: number
    execution_timeout_seconds: number
    max_tool_calls_per_task: number
    max_tool_calls_limit: number
    max_planning_attempts: number
  }
  workspace: { layout: string; max_file_bytes: number; max_files_per_execution: number }
  persistence: { backend: string; location: string; executions_stored: number | null; plan_drafts: string }
  runner: { configured: boolean; reachable: boolean | null; limits: Record<string, unknown> | null }
  tools: { name: string; description: string; permission: string }[]
  agents: { agent_type: string; role: string; instructions: string; tools: string[]; write_scope: string | null }[]
  environment: { name: string; purpose: string; secret: boolean; is_set: boolean }[]
}

export interface Health {
  status: string
  service: string
  version: string
}

export interface ProjectSummary {
  project_id: string
  name: string
  created_at: string
  updated_at: string
  executions: number
  active: boolean
  last_execution_id: string
  last_status: ExecutionStatus
  last_objective: string
  last_provider: string
  last_model: string
  usage: Usage
}

export interface ProjectPage {
  items: ProjectSummary[]
  total: number
  limit: number
  offset: number
}

export interface ProjectDetail {
  project: ProjectSummary
  executions: ExecutionSummary[]
  total_files: number
  total_bytes: number
}

export interface ChatMessage {
  id: string
  role: 'user' | 'assistant'
  content: string
  created_at: string
  provider: string | null
  model: string | null
  usage: Usage | null
  duration_ms: number | null
  /** The user stopped the reply while it streamed: content is partial. */
  stopped?: boolean
}

export interface Conversation {
  conversation_id: string
  title: string
  provider: string
  model: string
  project_id: string | null
  /** User-written system instructions for this conversation (persona, tone, ...). */
  instructions: string
  created_at: string
  updated_at: string
  messages: ChatMessage[]
  usage: Usage
}

export interface ConversationSummary {
  conversation_id: string
  title: string
  provider: string
  model: string
  project_id: string | null
  created_at: string
  updated_at: string
  message_count: number
  last_message: string
}

export interface ConversationPage {
  items: ConversationSummary[]
  total: number
  limit: number
  offset: number
}

// ---- Batch (long texts processed in parts) ----
export type BatchTask = 'summarize' | 'translate' | 'rewrite' | 'custom'
export type BatchStatus = 'pending' | 'running' | 'completed' | 'completed_with_errors' | 'failed' | 'cancelled' | 'interrupted'

export interface BatchError {
  code: string
  message: string
}

export interface BatchChunk {
  index: number
  chars: number
  status: 'pending' | 'running' | 'completed' | 'failed'
  output: string | null
  error: BatchError | null
  usage: Usage | null
  duration_ms: number | null
  attempts: number
}

export interface BatchSummary {
  job_id: string
  title: string
  provider: string
  model: string
  task: BatchTask
  status: BatchStatus
  created_at: string
  finished_at: string | null
  input_chars: number
  parts: number
  parts_done: number
  parts_failed: number
  progress: number
  result_chars: number
  error: BatchError | null
}

export interface BatchJob {
  job_id: string
  title: string
  provider: string
  model: string
  task: BatchTask
  instruction: string
  language: string
  status: BatchStatus
  created_at: string
  started_at: string | null
  finished_at: string | null
  input_chars: number
  chunk_chars: number
  chunks: BatchChunk[]
  combine_status: 'not_needed' | 'pending' | 'running' | 'completed' | 'failed'
  result: string | null
  error: BatchError | null
  usage: Usage
}

export interface CreateBatch {
  title?: string
  provider: string
  model: string
  task: BatchTask
  instruction?: string
  language?: string
  text: string
}

export interface BatchPage {
  items: BatchSummary[]
  total: number
  limit: number
  offset: number
}
