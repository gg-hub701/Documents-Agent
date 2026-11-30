import { ReloadOutlined } from '@ant-design/icons';
import { Button, Empty, Segmented, Spin, Tag } from 'antd';
import { useMemo } from 'react';
import type { ReactNode } from 'react';

import { isUuid } from '../preview/ids';
import { PreviewPanel } from '../preview/PreviewPanel';
import { usePreviewStore, type PreviewView } from '../preview/previewStore';
import type { ManifestLoader, TablePageLoader } from '../preview/usePreview';
import { ResultCard, IntermediateSection } from './ResultCard';
import { JobBlockedNotice, ResultGroupCard } from './ConversionSummary';
import { StatusIcon } from './StatusIcon';
import { ValidationSummary } from './ValidationSummary';
import { LineageChain } from './LineageChain';
import { buildTaskResultModel, previewCandidates, type TaskResultModel } from './resultModel';
import {
  describeTaskStatus,
  formatBytes,
  formatLabel,
  formatTimestamp,
} from './resultStatus';
import {
  useTaskResultDetail,
  type TaskDetailLoader,
  type TaskLoadFailure,
} from './useTaskResultDetail';
import '../../styles/tokens.css';
import './results.css';

function Notice({
  title,
  message,
  action,
  tone = 'info',
}: {
  title: string;
  message: string;
  action?: { label: string; onClick: () => void };
  tone?: 'info' | 'warning' | 'danger';
}) {
  return (
    <div className={`results-notice tone-${tone}`} role="status">
      <strong>{title}</strong>
      <p>{message}</p>
      {action === undefined ? null : (
        <Button size="small" onClick={action.onClick}>
          {action.label}
        </Button>
      )}
    </div>
  );
}

export interface OriginalPaneProps {
  model: TaskResultModel;
  activeOriginalId: string | null;
  onPreview: (uploadId: string) => void;
  onPreviewArtifact: (artifactId: string) => void;
}

/**
 * 原稿查看（Design.md §12.2 右栏「原稿/结果查看切换」）。
 *
 * 契约现状：预览接口以 artifact ID 为入口（Design.md §9.3），原件目前只以
 * `uploaded_files` 的形式出现，还没有对应的预览产物，因此这里展示原稿事实信息
 * 并明确提示契约缺口，而不是伪造一个原稿预览。
 */
function OriginalPane({
  model,
  activeOriginalId,
  onPreview,
  onPreviewArtifact,
}: OriginalPaneProps) {
  const workingViews = model.pending.filter((view) => view.kind === 'working');

  return (
    <div className="originals-pane" aria-label="原稿查看">
      {model.originals.length === 0 ? (
        <p className="results-empty-line">本任务没有上传原件（属于从零生成任务）。</p>
      ) : (
        <ul className="originals-list">
          {model.originals.map((original) => (
            <li key={original.nodeId} className="original-item">
              <div className="original-head">
                <strong title={original.label}>{original.label}</strong>
                <Tag>{formatLabel(original.format)}</Tag>
              </div>
              <span className="original-meta">
                原件 · {formatLabel(original.format)} · 只读保留
              </span>
              <Button size="small" onClick={() => onPreview(original.nodeId)}>
                {activeOriginalId === original.nodeId ? '正在预览' : '预览原稿'}
              </Button>
            </li>
          ))}
        </ul>
      )}
      {workingViews.length > 0 ? (
        <div className="originals-working">
          <h3 className="result-section-title">当前工作副本</h3>
          {workingViews.map((view) => (
            <div key={view.artifactId} className="original-item">
              <div className="original-head">
                <strong title={view.label}>{view.label}</strong>
                {view.deliverable ? <Tag color="green">已发布</Tag> : <Tag>未发布</Tag>}
              </div>
              <span className="original-meta">{formatBytes(view.sizeBytes)}</span>
              {view.state === 'published' ? (
                <Button
                  size="small"
                  onClick={() => onPreviewArtifact(view.artifactId)}
                >
                  预览工作副本
                </Button>
              ) : null}
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}

export interface ResultsPanelViewProps {
  taskId: string | null;
  model: TaskResultModel | null;
  loading: boolean;
  fetching?: boolean;
  failure: TaskLoadFailure | null;
  focusedArtifactId: string | null;
  view: PreviewView;
  onViewChange: (view: PreviewView) => void;
  onFocusArtifact: (artifactId: string) => void;
  onPreviewOriginal: (uploadId: string) => void;
  onRefresh: () => void;
  loadManifest?: ManifestLoader;
  loadTablePage?: TablePageLoader;
}

/** 结果区纯视图：不发起请求，便于用固定样例断言 T24/T68 的渲染口径。 */
export function ResultsPanelView({
  taskId,
  model,
  loading,
  fetching = false,
  failure,
  focusedArtifactId,
  view,
  onViewChange,
  onFocusArtifact,
  onPreviewOriginal,
  onRefresh,
  loadManifest,
  loadTablePage,
}: ResultsPanelViewProps) {
  const candidates = useMemo(
    () => (model === null ? { results: [], originals: [] } : previewCandidates(model)),
    [model],
  );

  const focused =
    candidates.results.find((candidate) => candidate.artifactId === focusedArtifactId) ??
    candidates.results[0] ??
    null;
  const focusedOriginal =
    candidates.originals.find(
      (candidate) => candidate.nodeId === focusedArtifactId,
    ) ??
    candidates.originals[0] ??
    null;

  const header = (
    <div className="panel-header results-header">
      <h2 className="panel-title sr-only">结果与验证</h2>
      {taskId !== null ? (
        <>
          <Segmented<PreviewView>
            size="small"
            value={view}
            onChange={onViewChange}
            options={[
              { label: '结果', value: 'result' },
              { label: '原稿', value: 'original' },
            ]}
          />
          <Button
            size="small"
            type="text"
            icon={<ReloadOutlined />}
            aria-label="刷新结果"
            loading={fetching}
            onClick={onRefresh}
          />
        </>
      ) : null}
    </div>
  );

  let body: ReactNode;

  if (taskId === null) {
    body = (
      <Empty
        image={Empty.PRESENTED_IMAGE_SIMPLE}
        description="新建或打开任务后，这里显示预览、结果与验证"
      />
    );
  } else if (!isUuid(taskId)) {
    body = (
      <Notice
        tone="warning"
        title="无法加载任务结果"
        message="任务标识无效：结果区只接受后端签发的任务 UUID，因此没有发起任何预览或下载请求。"
      />
    );
  } else if (failure !== null) {
    body = (
      <Notice
        tone={failure.notFound ? 'warning' : 'danger'}
        title={failure.message}
        message={
          failure.requestId === null
            ? failure.suggestion
            : `${failure.suggestion}（请求 ID ${failure.requestId}）`
        }
        action={{ label: '重新加载', onClick: onRefresh }}
      />
    );
  } else if (loading || model === null) {
    body = (
      <div className="results-loading" role="status">
        <Spin size="small" />
        <span>正在加载任务结果…</span>
      </div>
    );
  } else {
    const taskState = describeTaskStatus(model.status);
    const progress = model.jobs.filter((job) => job.deliveryState === 'pending').length;

    body = (
      <>
        <div className="results-summary">
          <span className={`status-pill tone-${taskState.tone}`}>
            <StatusIcon name={taskState.icon} />
            {taskState.label}
          </span>
          <span className="results-summary-title" title={model.title}>
            {model.title === '' ? '未命名任务' : model.title}
          </span>
          <span className="results-summary-count">
            Job {model.jobs.length} 个 · 结果 {model.results.length} 个 · 中间产物{' '}
            {model.intermediates.length} 个
            {progress > 0 ? ` · ${progress} 个进行中` : ''}
          </span>
          <span className="results-summary-time">更新于 {formatTimestamp(model.updatedAt)}</span>
        </div>

        {model.warnings.length > 0 ? (
          <ul className="results-warnings" aria-label="任务级警告">
            {model.warnings.map((warning, index) => (
              <li key={`${warning.source}-${warning.jobId ?? 'task'}-${index}`}>
                <StatusIcon name="warning" />
                <span>{warning.message}</span>
              </li>
            ))}
          </ul>
        ) : null}

        {view === 'original' ? (
          <>
            <OriginalPane
              model={model}
              activeOriginalId={focusedOriginal?.nodeId ?? null}
              onPreview={onPreviewOriginal}
              onPreviewArtifact={onFocusArtifact}
            />
            <PreviewPanel
              taskId={taskId}
              artifactId={null}
              originalUploadId={focusedOriginal?.nodeId ?? null}
              format={focusedOriginal?.format ?? null}
              label={focusedOriginal?.label}
              loadManifest={loadManifest}
              loadTablePage={loadTablePage}
            />
          </>
        ) : (
          <PreviewPanel
            taskId={taskId}
            artifactId={focused?.artifactId ?? null}
            format={focused?.format ?? null}
            label={focused?.label ?? undefined}
            download={focused?.download ?? null}
            loadManifest={loadManifest}
            loadTablePage={loadTablePage}
          />
        )}

        {model.results.length === 0 && model.intermediates.length === 0 ? (
          <p className="results-empty-line">
            还没有可交付结果。任务产生已发布产物后会出现在这里。
          </p>
        ) : null}

        {model.results.length > 0 ? (
          <section className="result-section" aria-label="结果列表">
            <h3 className="result-section-title">结果（{model.results.length}）</h3>
            {model.results.map((resultView) => (
              <ResultCard
                key={resultView.artifactId}
                view={resultView}
                active={focused?.artifactId === resultView.artifactId}
                onPreview={onFocusArtifact}
              />
            ))}
          </section>
        ) : null}

        <IntermediateSection
          views={model.intermediates}
          activeId={focused?.artifactId ?? null}
          onPreview={onFocusArtifact}
        />

        {model.groups.length > 0 ? (
          <section className="result-section" aria-label="结果组">
            <h3 className="result-section-title">多文件结果集（{model.groups.length}）</h3>
            <p className="result-section-hint">
              结果集按固定顺序打包为 ZIP，包内含 manifest.json 记录顺序、来源与验证状态。
            </p>
            {model.groups.map((group) => (
              <ResultGroupCard key={group.groupId} group={group} onPreview={onFocusArtifact} />
            ))}
          </section>
        ) : null}

        {model.blockedJobs.length > 0 || model.failedJobs.length > 0 ? (
          <section className="result-section" aria-label="阻塞与失败">
            <h3 className="result-section-title">阻塞与失败（{model.blockedJobs.length + model.failedJobs.length}）</h3>
            {[...model.blockedJobs, ...model.failedJobs].map((job) => (
              <JobBlockedNotice key={job.jobId} job={job} />
            ))}
          </section>
        ) : null}

        <ValidationSummary model={model} />

        {focused !== null ? (
          <section className="result-section" aria-label="当前预览产物血缘">
            <h3 className="result-section-title">产物血缘</h3>
            <LineageChain view={focused} onPreviewNode={onFocusArtifact} />
          </section>
        ) : null}

        <div className="results-footer">
          {model.archive === null ? (
            <span className="results-empty-line">没有可批量下载的结果。</span>
          ) : (
            <a className="result-download" href={model.archive.href} download>
              {model.archive.label}
            </a>
          )}
        </div>
      </>
    );
  }

  return (
    <div className="results-panel-root" data-testid="results-panel">
      {header}
      <div className="panel-content results-panel">{body}</div>
    </div>
  );
}

export interface ResultsPanelProps {
  /** 路由参数：可能是 undefined（/tasks）或非法值，视图会分别给出空态与提示 */
  taskId: string | null | undefined;
  loadTaskDetail?: TaskDetailLoader;
  loadManifest?: ManifestLoader;
  loadTablePage?: TablePageLoader;
}

/** 右栏容器：读取任务详情 → 聚合结果模型 → 渲染纯视图。 */
export function ResultsPanel({
  taskId,
  loadTaskDetail,
  loadManifest,
  loadTablePage,
}: ResultsPanelProps) {
  const { detail, isLoading, isFetching, failure, refresh } = useTaskResultDetail(
    taskId,
    loadTaskDetail,
  );
  const model = useMemo<TaskResultModel | null>(
    () => (detail === null ? null : buildTaskResultModel(detail)),
    [detail],
  );

  const view = usePreviewStore((state) => state.view);
  const setView = usePreviewStore((state) => state.setView);
  const selectedArtifactId = usePreviewStore((state) => state.selectedArtifactId);
  const selectArtifact = usePreviewStore((state) => state.selectArtifact);

  return (
    <ResultsPanelView
      taskId={typeof taskId === 'string' ? taskId : null}
      model={model}
      loading={isLoading}
      fetching={isFetching}
      failure={failure}
      focusedArtifactId={selectedArtifactId}
      view={view}
      onViewChange={(next) => {
        setView(next);
        if (next === 'result' && selectedArtifactId !== null) {
          selectArtifact(selectedArtifactId);
        }
      }}
      onFocusArtifact={(artifactId) => {
        selectArtifact(artifactId);
        setView('result');
      }}
      onPreviewOriginal={(uploadId) => {
        selectArtifact(uploadId);
        setView('original');
      }}
      onRefresh={() => void refresh()}
      loadManifest={loadManifest}
      loadTablePage={loadTablePage}
    />
  );
}
