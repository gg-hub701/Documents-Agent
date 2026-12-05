import { Button, Tag, Tooltip } from 'antd';

import { ConversionSummary } from './ConversionSummary';
import { LineageChain } from './LineageChain';
import { StatusIcon } from './StatusIcon';
import {
  describeArtifactState,
  describeJobStatus,
  formatBytes,
  formatLabel,
  formatTimestamp,
} from './resultStatus';
import type { ResultArtifactView } from './resultModel';

export interface ResultCardProps {
  view: ResultArtifactView;
  active: boolean;
  onPreview: (artifactId: string) => void;
}

/**
 * 单个结果卡（T68 / FR-DLV-001/002/008）。
 *
 * 每张卡必须让用户一眼看到：预览入口、关系（生成/编辑/转换/依赖）、
 * 转换来源、验证与发布状态、警告、下载入口与血缘位置。
 * 警告贴在下载入口附近并常驻，不允许「可下载但风险看不见」。
 */
export function ResultCard({ view, active, onPreview }: ResultCardProps) {
  const artifactState = describeArtifactState(view.state);
  const jobState = view.jobStatus === null ? null : describeJobStatus(view.jobStatus);

  return (
    <article
      className={active ? 'result-card active' : 'result-card'}
      data-artifact={view.artifactId}
      aria-label={`结果 ${view.label}`}
    >
      <header className="result-card-head">
        <div className="result-card-title">
          <strong title={view.label}>{view.label}</strong>
          <Tag className="result-format-tag">{formatLabel(view.format)}</Tag>
          <Tag className="result-relation-tag">{view.relationLabel}</Tag>
        </div>
        <span className={`status-pill tone-${artifactState.tone}`}>
          <StatusIcon name={artifactState.icon} />
          {artifactState.label}
        </span>
      </header>

      <div className="result-card-meta">
        <span>{formatBytes(view.sizeBytes)}</span>
        <span>发布：{formatTimestamp(view.publishedAt)}</span>
        {jobState === null ? null : (
          <span className={`tone-${jobState.tone}`}>
            <StatusIcon name={jobState.icon} /> Job：{jobState.label}
          </span>
        )}
      </div>

      <ConversionSummary view={view} />
      <LineageChain view={view} onPreviewNode={onPreview} compact />

      {view.warnings.length > 0 ? (
        <ul className="result-warnings" aria-label="结果提示">
          {view.warnings.map((warning) => (
            <li key={warning}>{warning}</li>
          ))}
        </ul>
      ) : null}

      <div className="result-actions">
        <Button size="small" onClick={() => onPreview(view.artifactId)}>
          {active ? '正在预览' : '预览'}
        </Button>
        {view.download === null ? (
          <Tooltip title="未发布或不可交付的产物不提供下载">
            <span className="result-download-unavailable" role="note">
              暂不可下载
            </span>
          </Tooltip>
        ) : (
          <a className="result-download" href={view.download.href} download>
            下载 {formatLabel(view.format)}
          </a>
        )}
      </div>
    </article>
  );
}

export interface IntermediateSectionProps {
  views: ResultArtifactView[];
  activeId: string | null;
  onPreview: (artifactId: string) => void;
}

/** 中间产物区：生成后再转换时，中间产物与最终产物都必须可下载（FR-DLV-008）。 */
export function IntermediateSection({ views, activeId, onPreview }: IntermediateSectionProps) {
  if (views.length === 0) return null;
  return (
    <section className="result-section" aria-label="中间产物">
      <h3 className="result-section-title">中间产物（{views.length}）</h3>
      <p className="result-section-hint">
        依赖链上的中间文件同样保留，可单独下载；最终产物由它们转换而来。
      </p>
      {views.map((view) => (
        <ResultCard
          key={view.artifactId}
          view={view}
          active={activeId === view.artifactId}
          onPreview={onPreview}
        />
      ))}
    </section>
  );
}
