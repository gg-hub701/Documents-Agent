import type { JobStatus, TaskStatus, JobType, Severity, FileFormat } from '../types';

export const uid = (prefix = 'id'): string =>
  `${prefix}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 9)}`;

export const nowISO = (): string => new Date().toISOString();

export function formatTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  return d.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false });
}

export function formatRelative(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const diff = Date.now() - d.getTime();
  if (diff < 60_000) return '刚刚';
  if (diff < 3_600_000) return `${Math.floor(diff / 60_000)} 分钟前`;
  if (diff < 86_400_000) return `${Math.floor(diff / 3_600_000)} 小时前`;
  if (diff < 172_800_000) return '昨天';
  return d.toLocaleDateString('zh-CN', { month: '2-digit', day: '2-digit' });
}

export function formatBytes(n: number): string {
  if (!Number.isFinite(n) || n < 0) return '—';
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(2)} MB`;
}

export function formatDuration(ms: number): string {
  if (ms < 1000) return `${ms} ms`;
  return `${(ms / 1000).toFixed(1)} s`;
}

export const TASK_STATUS_LABEL: Record<TaskStatus, string> = {
  queued: '排队中',
  running: '执行中',
  waiting_dependency: '等待前置',
  validating: '验证中',
  repairing: '修复中',
  awaiting_clarification: '待澄清',
  succeeded: '已完成',
  partial_success: '部分成功',
  warning: '有警告',
  failed: '失败',
  interrupted: '已中断',
  cancelled: '已取消',
  deleting: '删除中',
};

export function taskStatusTone(s: TaskStatus): Severity {
  if (s === 'succeeded') return 'success';
  if (s === 'warning' || s === 'partial_success' || s === 'awaiting_clarification') return 'warning';
  if (s === 'failed' || s === 'interrupted' || s === 'cancelled') return 'error';
  if (
    s === 'running'
    || s === 'queued'
    || s === 'waiting_dependency'
    || s === 'validating'
    || s === 'repairing'
  ) return 'info';
  return 'info';
}

export const JOB_STATUS_LABEL: Record<JobStatus, string> = {
  planned: '已规划',
  waiting_dependency: '等待前驱',
  running: '执行中',
  analyzing: '分析中',
  profiling_template: '分析模板',
  converting: '转换中',
  generating: '生成中',
  modifying: '修改中',
  validating: '验证中',
  repairing: '修复中',
  succeeded: '已发布',
  warning: '有警告',
  failed: '失败',
  blocked: '被阻塞',
  interrupted: '已中断',
};

export function jobStatusTone(s: JobStatus): 'success' | 'warning' | 'danger' | 'running' | 'neutral' {
  if (s === 'succeeded') return 'success';
  if (s === 'warning' || s === 'repairing') return 'warning';
  if (s === 'failed' || s === 'blocked' || s === 'interrupted') return 'danger';
  if (
    s === 'running'
    || s === 'analyzing'
    || s === 'profiling_template'
    || s === 'converting'
    || s === 'generating'
    || s === 'modifying'
    || s === 'validating'
    || s === 'planned'
  ) return 'running';
  return 'neutral';
}

export const JOB_TYPE_LABEL: Record<JobType, string> = {
  read: '读取分析',
  edit: '编辑修改',
  convert: '格式转换',
  template_generate: '模板生成',
  generate_from_scratch: '从零生成',
  image_compose: '图片合成',
};

export const ROLE_LABEL: Record<string, string> = {
  source_file: '源文件',
  conversion_input: '待转换',
  template: '模板',
  data_source: '数据源',
  reference_image: '参考图片',
  pending: '待识别',
};

export function guessFormat(name: string): FileFormat | string {
  const ext = name.split('.').pop()?.toLowerCase() ?? '';
  const map: Record<string, FileFormat> = {
    docx: 'docx', xlsx: 'xlsx', pptx: 'pptx', pdf: 'pdf',
    csv: 'csv', md: 'md', markdown: 'md', txt: 'txt',
    png: 'png', jpg: 'jpeg', jpeg: 'jpeg', webp: 'webp',
  };
  return map[ext] ?? (ext || 'txt');
}

export function safeFileName(name: string): string {
  const cleaned = Array.from(name, (char) =>
    char.charCodeAt(0) < 32 || '\\/:*?"<>|'.includes(char) ? '_' : char,
  ).join('');
  return cleaned.slice(0, 120) || 'export';
}

export function escapeHtml(v: string): string {
  return String(v)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

export const sleep = (ms: number): Promise<void> => new Promise((r) => setTimeout(r, ms));
