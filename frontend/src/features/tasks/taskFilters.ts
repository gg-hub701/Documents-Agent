import type { TaskSummary } from '../../lib/api/types';
import type { TaskFilter } from '../../app/shellStore';
import { isActiveTaskStatus } from './taskStatus';

export function matchesTaskFilter(
  task: TaskSummary,
  filter: TaskFilter,
): boolean {
  if (filter === 'all') return true;
  if (filter === 'active') return isActiveTaskStatus(task.status);
  return !isActiveTaskStatus(task.status);
}

const DATE_FORMATTER = new Intl.DateTimeFormat('zh-CN', {
  month: 'numeric',
  day: 'numeric',
});

/** 与原型一致：刚刚 / N 分钟前 / N 小时前 / 昨天 / 月-日。 */
export function formatTaskUpdatedAt(
  value: string,
  now: Date = new Date(),
): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '';

  const diffMs = now.getTime() - date.getTime();
  const minutes = Math.floor(diffMs / 60000);

  if (minutes < 1) return '刚刚';
  if (minutes < 60) return `${minutes} 分钟前`;

  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} 小时前`;

  const days = Math.floor(hours / 24);
  if (days === 1) return '昨天';
  if (days < 7) return `${days} 天前`;

  return DATE_FORMATTER.format(date);
}
