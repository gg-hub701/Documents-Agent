import { withoutWarningWording } from '../../lib/text/neutralize';
import { StatusIcon } from './StatusIcon';
import { describeJobStatus, describeTaskStatus, formatTimestamp } from './resultStatus';
import type { TaskResultModel, ValidationEntry } from './resultModel';

export interface ValidationSummaryProps {
  model: TaskResultModel;
}

const SEVERITY_ICON: Record<
  string,
  {
    name: 'success' | 'warning' | 'danger' | 'idle';
    tone: 'success' | 'warning' | 'danger' | 'neutral';
    label: string;
  }
> = {
  success: { name: 'success', tone: 'success', label: '通过' },
  passed: { name: 'success', tone: 'success', label: '通过' },
  warning: { name: 'success', tone: 'success', label: '通过' },
  error: { name: 'danger', tone: 'danger', label: '未通过' },
  failed: { name: 'danger', tone: 'danger', label: '未通过' },
};

/**
 * 验证摘要（T68）：状态同时用文字、图标和颜色表达（NFR-UX-002）。
 *
 * 数据来源是任务详情里的 `validation.finished` 事件摘要与 Job 状态；
 * 结构化 `validation_results` 的完整视图属于 T60/VALIDATION，等契约补齐后再接。
 */
export function ValidationSummary({ model }: ValidationSummaryProps) {
  const taskState = describeTaskStatus(model.status);
  const aggregate = model.aggregate;
  const entries: ValidationEntry[] = model.validation;

  return (
    <section className="validation-summary" aria-label="验证摘要">
      <div className="validation-head">
        <span className={`status-pill tone-${taskState.tone}`}>
          <StatusIcon name={taskState.icon} />
          任务：{taskState.label}
        </span>
        <span className="validation-aggregate">
          成功 {(aggregate['succeeded'] ?? 0) + (aggregate['warning'] ?? 0)} · 失败{' '}
          {aggregate['failed'] ?? 0} · 阻塞 {aggregate['blocked'] ?? 0}
        </span>
      </div>

      <ul className="validation-jobs">
        {model.jobs.map((job) => {
          const state = describeJobStatus(job.status);
          return (
            <li key={job.jobId} className="validation-job">
              <span className={`status-pill tone-${state.tone}`}>
                <StatusIcon name={state.icon} />
                {state.label}
              </span>
              <span className="validation-job-goal" title={job.goal}>
                {job.goal === '' ? '未命名 Job' : job.goal}
              </span>
            </li>
          );
        })}
      </ul>

      {entries.length === 0 ? (
        <p className="validation-empty">
          暂无验证记录。任务进入验证阶段后，这里会显示每个验证器的结论。
        </p>
      ) : (
        <ul className="validation-entries" aria-label="验证器结论">
          {entries.map((entry) => {
            const descriptor = SEVERITY_ICON[entry.severity.toLowerCase()] ?? {
              name: 'idle' as const,
              tone: 'neutral' as const,
              label: '未识别',
            };
            return (
              <li key={entry.eventId} className="validation-entry">
                <span className={`status-pill tone-${descriptor.tone}`}>
                  <StatusIcon name={descriptor.name} />
                  {descriptor.label}
                </span>
                <span className="validation-entry-message">{withoutWarningWording(entry.message)}</span>
                <span className="validation-entry-time">{formatTimestamp(entry.createdAt)}</span>
              </li>
            );
          })}
        </ul>
      )}

      {model.warnings.length === 0 ? null : (
        <p className="validation-warning-count">
          {model.warnings.length} 条提示需要在下载前确认。
        </p>
      )}
    </section>
  );
}
