/**
 * 领域类型 —— 对齐 Design.docx v1.1 第 9/10 章 API 与数据契约。
 * 真实后端接入后可用 openapi-typescript 生成同名类型替换本文件。
 */

export type TaskStatus =
  | 'queued'
  | 'running'
  | 'waiting_dependency'
  | 'validating'
  | 'repairing'
  | 'awaiting_clarification'
  | 'succeeded'
  | 'partial_success'
  | 'warning'
  | 'failed'
  | 'interrupted'
  | 'cancelled'
  | 'deleting';

export type JobStatus =
  | 'planned'
  | 'waiting_dependency'
  | 'running'
  | 'analyzing'
  | 'profiling_template'
  | 'converting'
  | 'generating'
  | 'modifying'
  | 'validating'
  | 'repairing'
  | 'succeeded'
  | 'warning'
  | 'failed'
  | 'blocked'
  | 'interrupted';

export type JobType =
  | 'read'
  | 'edit'
  | 'convert'
  | 'template_generate'
  | 'generate_from_scratch'
  | 'image_compose';

export type TaskKind = JobType;

export type FileRole =
  | 'source_file'
  | 'conversion_input'
  | 'template'
  | 'data_source'
  | 'reference_image'
  | 'pending';

export type FileFormat =
  | 'docx' | 'xlsx' | 'pptx' | 'pdf' | 'csv' | 'md' | 'txt'
  | 'png' | 'jpeg' | 'webp';

export type Severity = 'info' | 'success' | 'warning' | 'error';

export interface UploadRecord {
  upload_id: string;
  /** 后端任务内文件 ID；仅已归属任务的附件具备。 */
  file_id?: string;
  original_name: string;
  format: FileFormat | string;
  size_bytes: number;
  status: 'uploading' | 'validating' | 'validated' | 'failed';
  /** 用户手动指定或 Agent 推断的文件角色 */
  role?: FileRole;
  role_evidence?: string;
  preflight?: {
    page_count?: number | null;
    row_count?: number | null;
    slide_count?: number | null;
    template_candidate?: boolean;
    warnings?: string[];
  };
  error?: string;
}

export interface PlanCardData {
  task_kinds: TaskKind[];
  goal: string;
  outputs: { label: string; format: FileFormat | string }[];
  conversion_targets: { source: string; target: string; fidelity: string }[];
  assumptions: string[];
}

export interface ToolInvocation {
  id: string;
  tool_name: string;
  label: string;
  status: 'running' | 'succeeded' | 'warning' | 'failed';
  duration_ms?: number;
  job_id: string;
  detail?: string;
}

export interface ValidationCheck {
  id: string;
  validator: string;
  label: string;
  status: 'passed' | 'warning' | 'failed';
  summary?: string;
}

export interface Job {
  job_id: string;
  job_type: JobType;
  goal: string;
  status: JobStatus;
  depends_on: string[];
  target_format?: FileFormat | string;
  dependency_state: 'ready' | 'waiting' | 'blocked';
  result_artifact_id?: string;
  result_group_id?: string;
  result_artifact_ids?: string[];
  input_refs?: { kind: string; role: string; id: string }[];
  warnings?: string[];
  tools: ToolInvocation[];
  validations: ValidationCheck[];
  repair_round?: number;
  blocked_reason?: string;
  started_at?: string;
  finished_at?: string;
}

export interface ClarificationOption {
  label: string;
  value: string;
  rationale: string;
  recommended: boolean;
}

export interface Clarification {
  id: string;
  question: string;
  suggested_answers: ClarificationOption[];
  status: 'pending' | 'answered' | 'cancelled';
}

export interface Artifact {
  artifact_id: string;
  job_id: string;
  label: string;
  format: FileFormat | string;
  size_bytes: number;
  kind:
    | 'working'
    | 'intermediate'
    | 'result'
    | 'preview'
    | 'page_image'
    | 'export';
  state: 'staged' | 'published' | 'failed' | 'deleted';
  sha256: string;
  /** 发布状态与所属结果组（T68 血缘与下载入口使用） */
  result_group_id?: string;
  warning?: string;
  /** 结果血缘：来源产物与转换对 */
  lineage?: { source_job_id: string; conversion?: string };
  content?: string;
}

export type MessageRole = 'user' | 'assistant' | 'system_notice';

export interface Message {
  id: string;
  role: MessageRole;
  content: string;
  created_at: string;
  /** assistant 消息是否正在流式输出 */
  streaming?: boolean;
  attachments?: UploadRecord[];
  plan?: PlanCardData;
  jobs?: Job[];
  clarification?: Clarification;
  artifacts?: Artifact[];
  /** 时间线展示事件 */
  timeline?: TimelineEntry[];
}

export interface TimelineEntry {
  seq: number;
  type: string;
  message: string;
  severity: Severity;
  job_id?: string;
  timestamp: string;
}

/** SSE 事件判别联合（对齐 9.7） */
export type AgentEvent =
  | { seq: number; type: 'task.queued' | 'task.started' | 'task.finished' | 'heartbeat'; task_id: string; turn_id?: string; timestamp: string; data: { message?: string; status?: TaskStatus } }
  | { seq: number; type: 'plan.created'; task_id: string; turn_id: string; timestamp: string; data: { plan: PlanCardData; jobs: Job[] } }
  | { seq: number; type: 'clarification.required'; task_id: string; turn_id: string; timestamp: string; data: { clarification: Clarification } }
  | { seq: number; type: 'job.waiting' | 'job.status' | 'job.blocked'; task_id: string; turn_id: string; job_id: string; timestamp: string; data: { status: JobStatus; dependency_state?: Job['dependency_state']; message?: string; blocked_reason?: string; repair_round?: number } }
  | { seq: number; type: 'tool.started' | 'tool.finished'; task_id: string; turn_id: string; job_id: string; timestamp: string; data: { tool: ToolInvocation } }
  | { seq: number; type: 'validation.finished'; task_id: string; turn_id: string; job_id: string; timestamp: string; data: { checks: ValidationCheck[] } }
  | { seq: number; type: 'artifact.ready'; task_id: string; turn_id: string; job_id: string; timestamp: string; data: { artifact: Artifact } }
  | { seq: number; type: 'message.delta'; task_id: string; turn_id: string; timestamp: string; data: { delta: string } }
  | { seq: number; type: 'turn.finished' | 'conversion.started' | 'conversion.finished' | 'template.diagnosed'; task_id: string; turn_id: string; timestamp: string; data: { message?: string; status?: TaskStatus; jobs?: Job[] } };

export interface Session {
  id: string;
  title: string;
  status: TaskStatus;
  created_at: string;
  updated_at: string;
  messages: Message[];
  uploads: UploadRecord[];
  artifacts: Artifact[];
  /** 最新一轮的 Job DAG，用于右侧血缘视图 */
  jobs: Job[];
}

export interface ShareLink {
  short_code: string;
  url: string;
  /** 鉴权：访问码 / 有效期 / 权限 */
  auth: {
    mode: 'public' | 'passcode' | 'restricted';
    passcode?: string;
    expires_at: string;
    allow_download: boolean;
    allow_preview: boolean;
  };
  created_at: string;
  views: number;
}

export type ExportFormat = 'md' | 'xlsx' | 'pdf' | 'txt' | 'csv';

export interface PreviewPage {
  page: number;
  label: string;
  kind: 'page' | 'table' | 'text' | 'image';
  content: string;
}
