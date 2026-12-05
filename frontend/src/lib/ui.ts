import { useEffect, useRef } from 'react';
import type { Artifact, Job } from '../types';

/** 文件格式 → 文件牌样式类 */
export function kindOf(format?: string): string {
  const f = (format ?? '').toLowerCase();
  if (f === 'jpg') return 'jpeg';
  if (['doc', 'docm'].includes(f)) return 'docx';
  if (['xls', 'xlsm'].includes(f)) return 'xlsx';
  if (['ppt', 'pptm'].includes(f)) return 'pptx';
  if (['markdown', 'md'].includes(f)) return 'md';
  if (['png', 'jpeg', 'webp', 'gif', 'svg'].includes(f)) return f;
  if (['csv', 'xlsx', 'pdf', 'docx', 'pptx', 'txt'].includes(f)) return f;
  return 'txt';
}

/** 文件牌上的文字 */
export function badgeOf(format?: string): string {
  const f = (format ?? '').toUpperCase();
  return f.length > 4 ? f.slice(0, 4) : f || 'FILE';
}

export function shortHash(hash?: string, n = 8): string {
  if (!hash) return '—';
  return hash.replace(/^sha256:/i, '').slice(0, n);
}

/** Job 实际耗时（毫秒），无时间戳时回退到工具耗时累加 */
export function jobDuration(job: Job): number {
  if (job.started_at && job.finished_at) {
    const d = new Date(job.finished_at).getTime() - new Date(job.started_at).getTime();
    if (Number.isFinite(d) && d >= 0) return d;
  }
  return job.tools.reduce((sum, t) => sum + (t.duration_ms ?? 0), 0);
}

/** 产物在任务中的序号，用于「1 / 3」定位 */
export function artifactIndex(artifacts: Artifact[], id: string | null): number {
  if (!id) return 0;
  return artifacts.findIndex((a) => a.artifact_id === id);
}

/** 点击浮层外部关闭 */
export function useDismiss(open: boolean, close: () => void) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) close();
    };
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') close(); };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [open, close]);
  return ref;
}
