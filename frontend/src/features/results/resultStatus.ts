/**
 * 状态映射（Design.md §8 / Requirements.md §8）：每个状态都必须给出
 * 「文字 + 图标 + 颜色」三重编码（NFR-UX-002），不允许只靠颜色区分。
 */

import type {
  ArtifactState,
  JobStatus,
  SupportedFormat,
  TaskStatus,
  TurnStatus,
} from './contractTypes';
import type { StatusIconName } from './StatusIcon';

export type StatusTone = 'success' | 'warning' | 'danger' | 'info' | 'neutral';

export interface StatusDescriptor {
  /** 稳定状态码，便于测试与排查 */
  code: string;
  label: string;
  tone: StatusTone;
  icon: StatusIconName;
}

const JOB_STATUS: Record<JobStatus, Omit<StatusDescriptor, 'code'>> = {
  planned: { label: '已计划', tone: 'neutral', icon: 'idle' },
  waiting_dependency: { label: '等待前驱', tone: 'info', icon: 'waiting' },
  analyzing: { label: '分析中', tone: 'info', icon: 'running' },
  profiling_template: { label: '解析模板中', tone: 'info', icon: 'running' },
  converting: { label: '转换中', tone: 'info', icon: 'running' },
  generating: { label: '生成中', tone: 'info', icon: 'running' },
  modifying: { label: '修改中', tone: 'info', icon: 'running' },
  validating: { label: '验证中', tone: 'info', icon: 'running' },
  repairing: { label: '修复中', tone: 'warning', icon: 'running' },
  succeeded: { label: '成功', tone: 'success', icon: 'success' },
  warning: { label: '已完成', tone: 'success', icon: 'success' },
  failed: { label: '失败', tone: 'danger', icon: 'danger' },
  blocked: { label: '被阻塞', tone: 'danger', icon: 'blocked' },
  interrupted: { label: '中断', tone: 'danger', icon: 'danger' },
};

const TASK_STATUS: Record<TaskStatus, Omit<StatusDescriptor, 'code'>> = {
  queued: { label: '排队中', tone: 'neutral', icon: 'waiting' },
  running: { label: '执行中', tone: 'info', icon: 'running' },
  waiting_dependency: { label: '等待前驱', tone: 'info', icon: 'waiting' },
  validating: { label: '验证中', tone: 'info', icon: 'running' },
  repairing: { label: '修复中', tone: 'warning', icon: 'running' },
  awaiting_clarification: { label: '等待澄清', tone: 'warning', icon: 'idle' },
  succeeded: { label: '成功', tone: 'success', icon: 'success' },
  partial_success: { label: '部分成功', tone: 'warning', icon: 'warning' },
  warning: { label: '已完成', tone: 'success', icon: 'success' },
  failed: { label: '失败', tone: 'danger', icon: 'danger' },
  interrupted: { label: '中断', tone: 'danger', icon: 'danger' },
  deleting: { label: '删除中', tone: 'neutral', icon: 'running' },
};

const TURN_STATUS: Record<TurnStatus, Omit<StatusDescriptor, 'code'>> = {
  queued: { label: '排队中', tone: 'neutral', icon: 'waiting' },
  planning: { label: '规划中', tone: 'info', icon: 'running' },
  awaiting_clarification: { label: '等待澄清', tone: 'warning', icon: 'idle' },
  running: { label: '执行中', tone: 'info', icon: 'running' },
  waiting_dependency: { label: '等待前驱', tone: 'info', icon: 'waiting' },
  validating: { label: '验证中', tone: 'info', icon: 'running' },
  repairing: { label: '修复中', tone: 'warning', icon: 'running' },
  succeeded: { label: '成功', tone: 'success', icon: 'success' },
  partial_success: { label: '部分成功', tone: 'warning', icon: 'warning' },
  warning: { label: '已完成', tone: 'success', icon: 'success' },
  failed: { label: '失败', tone: 'danger', icon: 'danger' },
  interrupted: { label: '中断', tone: 'danger', icon: 'danger' },
  cancelled: { label: '已取消', tone: 'neutral', icon: 'idle' },
};

const ARTIFACT_STATE: Record<ArtifactState, Omit<StatusDescriptor, 'code'>> = {
  staged: { label: '暂存（未发布）', tone: 'neutral', icon: 'waiting' },
  published: { label: '已发布', tone: 'success', icon: 'success' },
  failed: { label: '生成失败', tone: 'danger', icon: 'danger' },
  deleted: { label: '已删除', tone: 'danger', icon: 'danger' },
};

function withCode<T extends string>(
  table: Record<T, Omit<StatusDescriptor, 'code'>>,
  code: T,
): StatusDescriptor {
  const entry = table[code];
  return { code, ...entry };
}

export function describeJobStatus(status: JobStatus): StatusDescriptor {
  return withCode(JOB_STATUS, status);
}

export function describeTaskStatus(status: TaskStatus): StatusDescriptor {
  return withCode(TASK_STATUS, status);
}

export function describeTurnStatus(status: TurnStatus): StatusDescriptor {
  return withCode(TURN_STATUS, status);
}

export function describeArtifactState(state: ArtifactState): StatusDescriptor {
  return withCode(ARTIFACT_STATE, state);
}

/** 终态 Job 不再变化，用于「还可以等多久」类文案。 */
export const TERMINAL_JOB_STATUSES: readonly JobStatus[] = [
  'succeeded',
  'warning',
  'failed',
  'blocked',
  'interrupted',
];

export function isTerminalJobStatus(status: JobStatus): boolean {
  return TERMINAL_JOB_STATUSES.includes(status);
}

export const FORMAT_LABELS: Record<SupportedFormat, string> = {
  docx: 'Word',
  xlsx: 'Excel',
  pptx: 'PPT',
  pdf: 'PDF',
  csv: 'CSV',
  md: 'Markdown',
  txt: '文本',
  png: 'PNG',
  jpeg: 'JPEG',
  webp: 'WebP',
};

export function formatLabel(format: SupportedFormat | null | undefined): string {
  if (format === null || format === undefined) return '未知格式';
  return FORMAT_LABELS[format] ?? String(format).toUpperCase();
}

/** 可预览的格式族：决定右栏用哪种预览器（Design.md §6.12）。 */
export type PreviewFamily = 'pages' | 'table' | 'text' | 'image';

export function previewFamilyOf(format: SupportedFormat | null | undefined): PreviewFamily {
  switch (format) {
    case 'docx':
    case 'pptx':
    case 'pdf':
      return 'pages';
    case 'xlsx':
    case 'csv':
      return 'table';
    case 'md':
    case 'txt':
      return 'text';
    case 'png':
    case 'jpeg':
    case 'webp':
      return 'image';
    default:
      return 'pages';
  }
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes) || bytes < 0) {
    return '未知大小';
  }
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/** 时间只用于展示；解析失败时返回原值，避免出现 "Invalid Date"。 */
export function formatTimestamp(value: string | null | undefined): string {
  if (value === null || value === undefined || value === '') return '—';
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return value;
  const pad = (input: number): string => String(input).padStart(2, '0');
  return `${parsed.getFullYear()}-${pad(parsed.getMonth() + 1)}-${pad(parsed.getDate())} ${pad(
    parsed.getHours(),
  )}:${pad(parsed.getMinutes())}`;
}
