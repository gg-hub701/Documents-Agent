import { useQuery } from '@tanstack/react-query';
import type { CSSProperties, ReactNode } from 'react';

import type {
  ExecutionEvent,
  Schemas,
} from '../../lib/api/types';
import { TASK_EVENT_QUERY_KEYS } from '../../lib/sse/taskEvents';
import { buildJobDagModel, type JobDagNode } from './jobDagModel';
import {
  getJobStatusMeta,
  getJobTypeLabel,
  JobStatusLabel,
} from './jobStatus';
import './jobs.css';

type JobSummary = Schemas['JobSummary'];

export interface JobDagTimelineProps {
  jobs: JobSummary[];
  taskId?: string;
  events?: ExecutionEvent[];
  publishedArtifactIds?: string[];
  publishedGroupIds?: string[];
  title?: string;
}

export function JobDagTimeline({
  taskId,
  events,
  ...props
}: JobDagTimelineProps) {
  const eventsQuery = useQuery<ExecutionEvent[]>({
    queryKey: TASK_EVENT_QUERY_KEYS.timeline(taskId ?? ''),
    queryFn: () => Promise.resolve<ExecutionEvent[]>([]),
    enabled: false,
    initialData: [],
    staleTime: Infinity,
  });
  return (
    <JobDagTimelineView
      {...props}
      events={events ?? eventsQuery.data ?? []}
    />
  );
}

export type JobDagTimelineViewProps = Omit<
  JobDagTimelineProps,
  'taskId'
> & {
  events: ExecutionEvent[];
};

export function JobDagTimelineView({
  jobs,
  events,
  publishedArtifactIds = [],
  publishedGroupIds = [],
  title = '执行时间线',
}: JobDagTimelineViewProps) {
  const model = buildJobDagModel({
    jobs,
    events,
    publishedArtifactIds,
    publishedGroupIds,
  });

  return (
    <section
      className="job-dag-timeline job-timeline"
      aria-label={title}
    >
      <header className="job-timeline__header">
        <h2 className="job-timeline__heading">{title}</h2>
        {model.summary.total > 0 ? (
          <>
            <span className="job-timeline__progress">
              {model.summary.completed}/{model.summary.total} 已完成
            </span>
            <span
              className={`job-dag-timeline__summary ${
                model.summary.partialSuccess
                  ? 'job-dag-timeline__summary--partial'
                  : ''
              }`}
            >
              {summaryLabel(model.summary)}
            </span>
          </>
        ) : null}
      </header>

      {model.nodes.length === 0 ? (
        <p className="job-timeline__empty">
          暂无执行步骤。任务开始后，读取、转换和验证步骤会显示在这里。
        </p>
      ) : (
        <ol className="job-timeline__list job-dag-timeline__list">
          {model.nodes.map((node) => (
            <JobDagNodeView key={node.jobId} node={node} />
          ))}
        </ol>
      )}
    </section>
  );
}

function JobDagNodeView({ node }: { node: JobDagNode }) {
  const meta = getJobStatusMeta(node.effectiveStatus);
  const waiting = node.effectiveStatus === 'waiting_dependency';
  const statusChanged =
    node.rawStatus !== node.effectiveStatus &&
    !waiting;

  return (
    <li
      className={`job-timeline__item job-timeline__item--${meta.tone}`}
      data-testid={`job-${node.jobId}`}
      data-job-id={node.jobId}
      style={
        {
          '--job-depth': node.depth,
        } as CSSProperties
      }
    >
      <span className="job-timeline__marker" aria-hidden="true">
        {meta.icon}
      </span>
      <div className="job-timeline__content">
        <div className="job-timeline__title">
          <span className="job-timeline__goal">{node.goal}</span>
          <JobStatusLabel status={node.effectiveStatus} />
        </div>
        <div className="job-timeline__meta">
          <span>{getJobTypeLabel(node.jobType)}</span>
          {node.targetFormat ? (
            <span>输出 {node.targetFormat}</span>
          ) : null}
          <span>层级 {node.depth + 1}</span>
          {statusChanged ? (
            <span>
              原状态 {getJobStatusMeta(node.rawStatus).label}
            </span>
          ) : null}
          {node.waitingAt && !waiting ? (
            <span>
              等待前驱自 {formatClock(node.waitingAt)}
            </span>
          ) : null}
        </div>

        {node.dependencies.length > 0 ? (
          <div
            className="job-dag-timeline__dependencies"
            aria-label="必要前驱"
          >
            <span>前驱</span>
            <ul>
              {node.dependencies.map((dependency) => (
                <li key={dependency.jobId}>
                  <span>{dependency.label}</span>
                  <strong
                    className={
                      dependency.released
                        ? 'job-dag-timeline__released'
                        : 'job-dag-timeline__pending'
                    }
                  >
                    {dependency.released ? '已发布' : '未发布'}
                  </strong>
                </li>
              ))}
            </ul>
          </div>
        ) : null}

        {waiting ? (
          <div className="job-dag-timeline__waiting">
            <span>前驱完成后才会执行</span>
            <span>前驱发布后才继续</span>
            {node.waitingAt ? (
              <time dateTime={node.waitingAt}>
                等待前驱自 {formatClock(node.waitingAt)}
              </time>
            ) : null}
          </div>
        ) : null}

        {node.blockedReason ? (
          <p className="job-timeline__blocked" role="note">
            阻塞原因：{node.blockedReason}
            {node.blockedAt ? (
              <time dateTime={node.blockedAt}>
                {' '}
                阻塞于 {formatClock(node.blockedAt)}
              </time>
            ) : null}
          </p>
        ) : null}

        {node.repairRounds > 0 ? (
          <p className="job-dag-timeline__repair">
            修复 {node.repairRounds} 轮
            {node.lastRepairAt ? (
              <time dateTime={node.lastRepairAt}>
                {' '}
                · 最近 {formatClock(node.lastRepairAt)}
              </time>
            ) : null}
          </p>
        ) : null}

        {node.warnings.length > 0 || node.warningAt ? (
          <div className="job-dag-timeline__warnings">
            <ul className="job-timeline__warnings">
              {node.warnings.map((warning) => (
                <li key={warning}>{warning}</li>
              ))}
            </ul>
            {node.warningAt ? (
              <time dateTime={node.warningAt}>
                警告于 {formatClock(node.warningAt)}
              </time>
            ) : null}
          </div>
        ) : null}

        {node.tools.length > 0 ? (
          <div className="job-dag-timeline__tools" aria-label="工具步骤">
            <span>工具步骤</span>
            <ul>
              {node.tools.map((tool) => (
                <li key={tool.id}>
                  <span>{tool.label}</span>
                  <span className={`tool-state tool-state--${tool.status}`}>
                    {toolStatusLabel(tool.status)}
                  </span>
                  {tool.durationMs !== null ? (
                    <time>{tool.durationMs} ms</time>
                  ) : null}
                </li>
              ))}
            </ul>
          </div>
        ) : null}
      </div>
    </li>
  );
}

function summaryLabel(
  summary: ReturnType<typeof buildJobDagModel>['summary'],
): ReactNode {
  if (summary.partialSuccess) {
    return [
      '部分成功',
      summary.blocked > 0 ? ` · ${summary.blocked} 个阻塞` : '',
      summary.failed > 0 ? ` · ${summary.failed} 个失败` : '',
      summary.interrupted > 0 ? ` · ${summary.interrupted} 个中断` : '',
    ].join('');
  }
  const parts = [
    summary.executing > 0 ? `${summary.executing} 个步骤处理中` : null,
    summary.waiting > 0 ? `${summary.waiting} 个步骤等待执行` : null,
    summary.blocked > 0 ? `${summary.blocked} 个步骤被阻塞` : null,
    summary.failed > 0 ? `${summary.failed} 个步骤失败` : null,
    summary.interrupted > 0
      ? `${summary.interrupted} 个步骤中断`
      : null,
    summary.warning > 0 ? `${summary.warning} 个步骤有警告` : null,
  ].filter((part): part is string => part !== null);
  if (parts.length > 0) return parts.join(' · ');
  return '所有步骤已结束';
}

function toolStatusLabel(
  status: 'running' | 'succeeded' | 'warning' | 'failed',
): string {
  switch (status) {
    case 'running':
      return '执行中';
    case 'succeeded':
      return '完成';
    case 'warning':
      return '完成（有警告）';
    case 'failed':
      return '失败';
  }
}

function formatClock(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  const pad = (part: number): string =>
    String(part).padStart(2, '0');
  return `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(
    date.getSeconds(),
  )}`;
}
