import { Tag } from 'antd';

import { StatusIcon } from './StatusIcon';
import { describeArtifactState, describeJobStatus, formatLabel } from './resultStatus';
import type { JobResultView, ResultArtifactView, ResultGroupView } from './resultModel';

export interface ConversionSummaryProps {
  view: ResultArtifactView;
}

/**
 * 转换摘要（T68，Design.md §12.4 `ConversionSummary`）：
 * 显示 source→target、结果关系、Job 依赖和（可用时）保真级别与损失项。
 *
 * 契约现状：`ArtifactSummary` 还没有保真字段，保真与损失只能来自预览清单
 * （Design.md §9.8）。拿不到时不猜测、不编造，只显示已知的转换对。
 */
export function ConversionSummary({ view }: ConversionSummaryProps) {
  if (view.conversion === null && view.relation !== 'converted') {
    return null;
  }

  const source = view.conversion?.sourceFormat ?? null;
  const target = view.conversion?.targetFormat ?? view.format;
  const fidelity = view.conversion?.fidelity ?? null;
  const losses: string[] = view.conversion?.losses ?? [];
  const jobState = view.jobStatus === null ? null : describeJobStatus(view.jobStatus);
  const artifactState = describeArtifactState(view.state);

  return (
    <div className="conversion-summary" aria-label="转换摘要">
      <div className="conversion-pair">
        <Tag color="blue">{source === null ? '来源' : formatLabel(source)}</Tag>
        <span className="conversion-arrow" aria-hidden="true">
          →
        </span>
        <Tag color="blue">{formatLabel(target)}</Tag>
        <span className="conversion-relation">{view.relationLabel}</span>
      </div>
      <p className="conversion-detail">{view.relationDetail}</p>
      <ul className="conversion-facts">
        <li>
          <span className={`status-pill tone-${artifactState.tone}`}>
            <StatusIcon name={artifactState.icon} />
            {artifactState.label}
          </span>
        </li>
        {jobState === null ? null : (
          <li>
            <span className={`status-pill tone-${jobState.tone}`}>
              <StatusIcon name={jobState.icon} />
            Job 状态：{jobState.label}
            </span>
          </li>
        )}
        <li>保真：{fidelity === null ? '以验证摘要为准' : fidelity}</li>
      </ul>
      {losses.length > 0 ? (
        <ul className="conversion-losses" aria-label="转换损失项">
          {losses.map((loss) => (
            <li key={loss}>{loss}</li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

export interface JobBlockedNoticeProps {
  job: JobResultView;
}

/** 被阻塞/失败的 Job 只显示原因与必要前驱，绝不渲染可点击的下载按钮（T68 验收）。 */
export function JobBlockedNotice({ job }: JobBlockedNoticeProps) {
  const state = describeJobStatus(job.status);
  return (
    <div className={`job-notice tone-${state.tone}`} role="status" data-job={job.jobId}>
      <div className="job-notice-head">
        <span className={`status-pill tone-${state.tone}`}>
          <StatusIcon name={state.icon} />
          {state.label}
        </span>
        <strong className="job-notice-goal" title={job.goal}>
          {job.goal === '' ? '未命名 Job' : job.goal}
        </strong>
      </div>
      {job.blockedReason === null ? null : (
        <p className="job-notice-reason">{job.blockedReason}</p>
      )}
      {job.dependsOn.length > 0 ? (
        <p className="job-notice-deps">
          必要前驱：{job.dependsOn.map((dep) => dep.slice(0, 8)).join('、')}
        </p>
      ) : null}
      <p className="job-notice-no-download">该 Job 没有可交付文件，因此不提供下载入口。</p>
    </div>
  );
}

export interface ResultGroupCardProps {
  group: ResultGroupView;
  onPreview: (artifactId: string) => void;
}

/** 多文件逻辑结果集：先看顺序，再用独立 ZIP 下载（Design.md §12.6 第 6 条）。 */
export function ResultGroupCard({ group, onPreview }: ResultGroupCardProps) {
  return (
    <article className="result-group-card" data-group={group.groupId}>
      <header className="result-group-head">
        <strong>{group.label === '' ? '结果集' : group.label}</strong>
        <Tag>{formatLabel(group.targetFormat)}</Tag>
        <span className="result-group-count">共 {group.artifactIds.length} 个文件</span>
      </header>
      <ol className="result-group-order">
        {group.artifactIds.map((artifactId, index) => (
          <li key={artifactId}>
            <span className="group-ordinal">{index + 1}</span>
            <button type="button" className="lineage-link" onClick={() => onPreview(artifactId)}>
              {artifactId.slice(0, 8)}
            </button>
          </li>
        ))}
      </ol>
      {group.warnings.length > 0 ? (
        <ul className="result-warnings" aria-label="结果集提示">
          {group.warnings.map((warning) => (
            <li key={warning}>{warning}</li>
          ))}
        </ul>
      ) : null}
      {group.download === null ? (
        <p className="result-download-unavailable">结果集尚未发布，不提供下载入口。</p>
      ) : (
        <a className="result-download" href={group.download.href} download>
          下载结果集 ZIP（含 manifest.json）
        </a>
      )}
    </article>
  );
}
