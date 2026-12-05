import { DownloadOutlined, EyeOutlined } from '@ant-design/icons';
import { Button, Tag } from 'antd';

import type {
  SupportedFormat,
  TaskDetail,
} from '../../lib/api/types';
import type { DownloadTarget } from '../results/downloads';
import { buildTaskResultModel } from '../results/resultModel';
import { TaskStatusLabel } from '../tasks/taskStatus';

export interface CurrentWorkingCopyView {
  artifactId: string | null;
  label: string;
  format: SupportedFormat | null;
  sourceLabel: '最新已发布交付物' | '原件' | '等待选择基准';
  download: DownloadTarget | null;
}

export interface TaskContextModel {
  completedJobs: number;
  totalJobs: number;
  activeJobs: number;
  failedJobs: number;
  interruptedJobs: number;
  blockedJobs: number;
  warningJobs: number;
  warningMessages: number;
  deliverableResults: number;
  hasDeliverable: boolean;
  workingCopy: CurrentWorkingCopyView | null;
  workingCopyNote: string;
}

export function buildTaskContextModel(
  detail: TaskDetail,
): TaskContextModel {
  const resultModel = buildTaskResultModel(detail);
  const latestArtifact = [
    ...resultModel.results,
    ...resultModel.intermediates,
  ]
    .filter((view) => view.deliverable)
    .sort((left, right) => {
      const byPublishedAt =
        publishedTime(right.publishedAt) - publishedTime(left.publishedAt);
      return byPublishedAt || right.artifactId.localeCompare(left.artifactId);
    })[0];
  const originals = detail.uploaded_files ?? [];
  const hasPublishedGroup = resultModel.groups.some(
    (group) => group.deliverable,
  );

  let workingCopy: CurrentWorkingCopyView | null = null;
  let workingCopyNote = '从零生成任务尚无工作副本';
  if (latestArtifact) {
    workingCopy = {
      artifactId: latestArtifact.artifactId,
      label: latestArtifact.label,
      format: latestArtifact.format,
      sourceLabel: '最新已发布交付物',
      download: latestArtifact.download,
    };
  } else if (hasPublishedGroup) {
    workingCopyNote = '结果组交付物没有可编辑工作副本';
  } else if (originals.length > 1) {
    workingCopy = {
      artifactId: null,
      label: `${originals.length} 个原件可选`,
      format: null,
      sourceLabel: '等待选择基准',
      download: null,
    };
  } else if (originals.length === 1) {
    const original = originals[0]!;
    workingCopy = {
      artifactId: null,
      label: original.original_name,
      format: original.format,
      sourceLabel: '原件',
      download: null,
    };
  }

  const completedJobs = resultModel.jobs.filter(
    (job) => job.status === 'succeeded' || job.status === 'warning',
  ).length;
  const blockedJobs = resultModel.jobs.filter(
    (job) => job.status === 'blocked',
  ).length;
  const failedJobs = resultModel.jobs.filter(
    (job) => job.status === 'failed',
  ).length;
  const interruptedJobs = resultModel.jobs.filter(
    (job) => job.status === 'interrupted',
  ).length;
  const warningJobs = resultModel.jobs.filter(
    (job) => job.status === 'warning',
  ).length;
  const warningMessages = resultModel.jobs.reduce(
    (count, job) => count + job.warnings.length,
    0,
  );
  const activeJobs =
    resultModel.jobs.length -
    completedJobs -
    blockedJobs -
    failedJobs -
    interruptedJobs;

  return {
    completedJobs,
    totalJobs: resultModel.jobs.length,
    activeJobs: Math.max(0, activeJobs),
    failedJobs,
    interruptedJobs,
    blockedJobs,
    warningJobs,
    warningMessages,
    deliverableResults:
      resultModel.results.filter((view) => view.deliverable).length +
      resultModel.intermediates.filter((view) => view.deliverable).length +
      resultModel.groups.filter((group) => group.deliverable).length,
    hasDeliverable: resultModel.hasDeliverable,
    workingCopy,
    workingCopyNote,
  };
}

export interface TaskContextBarProps {
  detail: TaskDetail;
  onViewResults?: (artifactId: string | null) => void;
}

export function TaskContextBar({
  detail,
  onViewResults,
}: TaskContextBarProps) {
  const model = buildTaskContextModel(detail);
  const progress = [
    `${model.completedJobs}/${model.totalJobs} 个步骤完成`,
    model.activeJobs > 0 ? `${model.activeJobs} 个未完成` : null,
    model.blockedJobs > 0 ? `${model.blockedJobs} 个阻塞` : null,
    model.failedJobs > 0 ? `${model.failedJobs} 个失败` : null,
    model.interruptedJobs > 0 ? `${model.interruptedJobs} 个中断` : null,
  ].filter((part): part is string => part !== null);

  return (
    <section className="task-context-bar" aria-label="任务上下文">
      <div
        className="task-context-bar__overview"
        role="status"
        aria-live="polite"
      >
        <div className="task-context-bar__status">
          <TaskStatusLabel status={detail.status} />
          <strong>{progress[0]}</strong>
          <span>{progress.slice(1).join(' · ') || '没有异常步骤'}</span>
        </div>
        <span className="task-context-bar__result-count">
          可交付结果 {model.deliverableResults} 个
        </span>
      </div>

      <div
        className="task-context-bar__working"
        aria-label="当前工作副本与操作"
      >
        <div className="task-context-bar__working-copy">
          <h2 className="task-context-bar__title">当前工作副本</h2>
          {model.workingCopy === null ? (
            <span className="task-context-bar__empty">
              {model.workingCopyNote}
            </span>
          ) : (
            <>
              <strong title={model.workingCopy.label}>
                {model.workingCopy.label}
              </strong>
              <span className="task-context-bar__meta">
                <span>{model.workingCopy.sourceLabel}</span>
                {model.workingCopy.format ? (
                  <Tag>{model.workingCopy.format.toUpperCase()}</Tag>
                ) : null}
              </span>
            </>
          )}
        </div>

        <div className="task-context-bar__actions">
          {model.workingCopy?.download ? (
            <div className="task-context-bar__download-block">
              <a
                className="result-download"
                href={model.workingCopy.download.href}
                download
              >
                <DownloadOutlined />
                下载当前版本
              </a>
              {model.workingCopy.download.warnings.length > 0 ? (
                <ul
                  className="task-context-bar__download-warnings"
                  aria-label="下载说明"
                >
                  {model.workingCopy.download.warnings.map((warning) => (
                    <li key={warning}>{warning}</li>
                  ))}
                </ul>
              ) : null}
            </div>
          ) : null}
          {onViewResults && model.hasDeliverable ? (
            <Button
              size="small"
              icon={<EyeOutlined />}
              onClick={() =>
                onViewResults(model.workingCopy?.artifactId ?? null)
              }
            >
              查看结果
            </Button>
          ) : null}
        </div>
      </div>
    </section>
  );
}

function publishedTime(value: string | null): number {
  if (value === null) return 0;
  const parsed = Date.parse(value);
  return Number.isNaN(parsed) ? 0 : parsed;
}
