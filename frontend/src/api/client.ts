/**
 * 后端契约（/api/v1）的前端类型与请求封装。
 * 形状对齐 backend/app/api/schemas，字段名与后端保持一致。
 */
const BASE = '/api/v1';

export type TaskStatusDto =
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

export type JobStatusDto =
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

export type JobTypeDto =
  | 'read'
  | 'edit'
  | 'convert'
  | 'template_generate'
  | 'generate_from_scratch'
  | 'image_compose';

export interface TaskSummaryDto {
  task_id: string;
  title: string;
  status: TaskStatusDto;
  created_at: string;
  updated_at: string;
}

export interface TurnSummaryDto {
  turn_id: string;
  sequence: number;
  instruction: string;
  task_kinds: JobTypeDto[];
  status: string;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface MessageDto {
  message_id: string;
  turn_id: string;
  role: 'user' | 'assistant' | 'system_notice';
  content: string;
  created_at: string;
}

export interface BaseRef {
  kind: 'artifact' | 'uploaded_file';
  id: string;
}

export interface JobInputRefDto {
  kind: string;
  role: string;
  id: string;
}

export interface JobDto {
  job_id: string;
  job_type: JobTypeDto;
  goal: string;
  status: JobStatusDto;
  depends_on: string[];
  input_refs: JobInputRefDto[];
  target_format: string | null;
  dependency_state: string;
  result_artifact_id: string | null;
  result_group_id: string | null;
  result_artifact_ids: string[];
  warnings: string[];
  blocked_reason: string | null;
}

export interface ArtifactDto {
  artifact_id: string;
  job_id: string | null;
  kind: string;
  format: string;
  sha256: string;
  size_bytes: number;
  state: string;
  published_at: string | null;
}

export interface ResultGroupDto {
  result_group_id: string;
  job_id: string;
  target_format: string;
  label: string;
  artifact_ids: string[];
  state: string;
}

export interface FileRoleSummaryDto {
  role: string;
  confidence: number;
  evidence: string[];
}

export interface UploadedFileDto {
  file_id: string;
  upload_id: string;
  original_name: string;
  format: string;
  size_bytes: number;
  sha256: string;
  candidate_roles: FileRoleSummaryDto[];
  selected_role: string | null;
}

export interface TaskDetailDto extends TaskSummaryDto {
  current_turn_id: string | null;
  aggregate: Record<string, unknown>;
  turns: TurnSummaryDto[];
  messages: MessageDto[];
  jobs: JobDto[];
  uploaded_files: UploadedFileDto[];
  artifacts: ArtifactDto[];
  result_groups: ResultGroupDto[];
  recent_events: { event_id: number; type: string; message: string }[];
  pending_clarification: {
    clarification_id: string;
    question: string;
    status: 'pending' | 'answered' | 'cancelled' | 'expired';
    options: { label: string; value: string; rationale: string | null; recommended: boolean }[];
    answer: string | null;
  } | null;
  started_at: string | null;
  finished_at: string | null;
}

export interface UploadRecordDto {
  upload_id: string;
  original_name: string;
  format: string;
  size_bytes: number;
  sha256: string;
  status: 'uploading' | 'validating' | 'validated' | 'failed';
  preflight: {
    page_count?: number | null;
    row_count?: number | null;
    slide_count?: number | null;
    template_candidate: boolean;
    warnings: string[];
  };
  expires_at: string | null;
}

export interface PreviewPageDto {
  page: number;
  label: string;
  thumbnail_url: string;
  width: number | null;
  height: number | null;
}

export interface PreviewTextBlockDto {
  block_id: string;
  kind: 'heading' | 'paragraph' | 'list_item' | 'code' | 'quote' | 'divider';
  level: number | null;
  text: string;
  source_line: number;
}

export interface PreviewTableColumnDto {
  key: string;
  title: string;
  type: 'text' | 'number' | 'date' | 'boolean' | 'empty';
}

export interface PreviewTableDto {
  columns: PreviewTableColumnDto[];
  rows: string[][];
  page: number;
  page_size: number;
  total_rows: number;
  next_cursor: string | null;
  sheet_name: string | null;
  header_truncated: boolean;
  statistics: unknown;
}

export interface PreviewManifestDto {
  artifact_id: string;
  kind: 'pages' | 'table' | 'text' | 'image';
  content_sha256: string;
  page_count: number | null;
  pages: PreviewPageDto[];
  sheets: { name: string; index: number; row_count: number; column_count: number }[];
  text_blocks: PreviewTextBlockDto[];
  table: PreviewTableDto | null;
  image: {
    thumbnail_url: string;
    large_url: string | null;
    logical_width: number;
    logical_height: number;
  } | null;
  warnings: { code: string; message: string; severity: 'info' | 'warning' | 'error' }[];
  conversion: {
    source_format: string;
    target_format: string;
    fidelity: string | null;
    losses: string[];
  } | null;
}

export class ApiError extends Error {
  code: string;
  status: number;

  constructor(message: string, code: string, status: number) {
    super(message);
    this.name = 'ApiError';
    this.code = code;
    this.status = status;
  }
}

export async function apiRequest<T>(
  path: string,
  init: RequestInit = {},
): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set('X-Doc-Agent-Request', '1');
  if (typeof init.body === 'string' && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }

  const response = await fetch(`${BASE}${path}`, {
    ...init,
    headers,
    credentials: 'same-origin',
  });

  if (!response.ok) {
    let message = `HTTP ${response.status}`;
    let code = 'HTTP_ERROR';
    try {
      const body = (await response.json()) as { message?: string; code?: string };
      if (body.message) message = body.message;
      if (body.code) code = body.code;
    } catch {
      /* 非 JSON 错误体，保留状态码 */
    }
    throw new ApiError(message, code, response.status);
  }

  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export function listTasks(): Promise<{
  items: TaskSummaryDto[];
  next_cursor: string | null;
  has_more: boolean;
}> {
  return apiRequest('/tasks');
}

export function getTask(taskId: string): Promise<TaskDetailDto> {
  return apiRequest(`/tasks/${encodeURIComponent(taskId)}`);
}

export function createTask(
  instruction: string,
  uploadIds: string[],
): Promise<TaskDetailDto> {
  return apiRequest('/tasks', {
    method: 'POST',
    headers: { 'Idempotency-Key': newKey() },
    body: JSON.stringify({ instruction, upload_ids: uploadIds }),
  });
}

export function createTurn(
  taskId: string,
  instruction: string,
  baseRefs: BaseRef[],
): Promise<TaskDetailDto> {
  return apiRequest(`/tasks/${encodeURIComponent(taskId)}/turns`, {
    method: 'POST',
    headers: { 'Idempotency-Key': newKey() },
    body: JSON.stringify({ instruction, base_refs: baseRefs }),
  });
}

export function answerClarification(
  taskId: string,
  clarificationId: string,
  answer: string,
): Promise<TaskDetailDto> {
  return apiRequest(
    `/tasks/${encodeURIComponent(taskId)}/clarifications/${encodeURIComponent(clarificationId)}/answer`,
    { method: 'POST', body: JSON.stringify({ answer }) },
  );
}

export function cancelClarification(
  taskId: string,
  clarificationId: string,
): Promise<TaskDetailDto> {
  return apiRequest(
    `/tasks/${encodeURIComponent(taskId)}/clarifications/${encodeURIComponent(clarificationId)}/cancel`,
    { method: 'POST', body: JSON.stringify({}) },
  );
}

export function deleteTask(taskId: string): Promise<unknown> {
  return apiRequest(`/tasks/${encodeURIComponent(taskId)}`, { method: 'DELETE' });
}

export async function uploadFile(file: File): Promise<UploadRecordDto> {
  const form = new FormData();
  form.append('file', file);
  return apiRequest('/uploads', { method: 'POST', body: form });
}

export function getPreview(artifactId: string): Promise<PreviewManifestDto> {
  return apiRequest(`/artifacts/${encodeURIComponent(artifactId)}/preview`);
}

export interface PreviewTablePageDto {
  columns: PreviewTableColumnDto[];
  rows: string[][];
  page: number;
  page_size: number;
  total_rows: number;
  next_cursor: string | null;
  sheet_name: string | null;
  header_truncated: boolean;
}

/** 产物表格的第 N 页；传 sheet 可切到工作簿里的其它工作表。 */
export function getPreviewPage(
  artifactId: string,
  page = 1,
  sheet?: string | null,
): Promise<PreviewTablePageDto> {
  const query = sheet ? `?sheet=${encodeURIComponent(sheet)}` : "";
  return apiRequest(
    `/artifacts/${encodeURIComponent(artifactId)}/preview/pages/${page}${query}`,
  );
}

/** 上传原件的预览清单（与产物预览结构一致）。 */
export function getUploadPreview(
  taskId: string,
  uploadId: string,
): Promise<PreviewManifestDto> {
  return apiRequest(
    `/tasks/${encodeURIComponent(taskId)}/uploads/${encodeURIComponent(uploadId)}/preview`,
  );
}

export function getUploadPreviewPage(
  taskId: string,
  uploadId: string,
  page = 1,
  sheet?: string | null,
): Promise<PreviewTablePageDto> {
  const query = sheet ? `?sheet=${encodeURIComponent(sheet)}` : "";
  return apiRequest(
    `/tasks/${encodeURIComponent(taskId)}/uploads/${encodeURIComponent(uploadId)}/preview/pages/${page}${query}`,
  );
}

export function artifactDownloadUrl(artifactId: string): string {
  return `${BASE}/artifacts/${encodeURIComponent(artifactId)}/download`;
}

export function resultGroupDownloadUrl(resultGroupId: string): string {
  return `${BASE}/result-groups/${encodeURIComponent(resultGroupId)}/download`;
}

export function taskArchiveUrl(taskId: string): string {
  return `${BASE}/tasks/${taskId}/archive`;
}

export function taskEventsUrl(taskId: string, afterEventId = 0): string {
  return `${BASE}/tasks/${encodeURIComponent(taskId)}/events?after_event_id=${afterEventId}`;
}

function newKey(): string {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID();
  return `req-${Date.now()}-${Math.random().toString(36).slice(2)}`;
}
