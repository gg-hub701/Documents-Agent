/**
 * 结果区视图模型（T68）：把 `TaskDetail` 归一化成「可交付结果 / 中间产物 / 结果组 / 阻塞与失败 / 警告 / 验证摘要」。
 *
 * 只做展示层聚合，不改变任何后端语义：
 * - 是否可下载由 `ArtifactSummary.state === 'published'` 与产物分类共同决定；
 * - 被阻塞、失败、进行中的 Job 不会拿到下载入口（T68 验收）；
 * - 警告来自 Job.warnings、产物状态与事件摘要，下载按钮附近必须持续可见。
 */

import { withoutWarningWording } from '../../lib/text/neutralize';
import type {
  ArtifactState,
  ArtifactSummary,
  JobStatus,
  JobSummary,
  JobType,
  ResultGroupSummary,
  SupportedFormat,
  TaskDetail,
  TaskStatus,
} from './contractTypes';
import {
  artifactDownloadTarget,
  resultGroupDownloadTarget,
  taskArchiveTarget,
  tryDownloadTarget,
  type DownloadTarget,
} from './downloads';
import {
  buildLineage,
  deliveryClassOf,
  describeResultRelation,
  isArtifactDeliverable,
  jobDeliveryState,
  jobHasDeliverable,
  lineageAncestors,
  type ArtifactDeliveryClass,
  type ConversionPair,
  type JobDeliveryState,
  type LineageGraph,
  type LineageStep,
  type ResultRelation,
} from './lineage';

export interface ResultArtifactView {
  artifactId: string;
  format: SupportedFormat;
  kind: ArtifactSummary['kind'];
  deliveryClass: ArtifactDeliveryClass;
  state: ArtifactState;
  sizeBytes: number;
  sha256: string;
  publishedAt: string | null;
  jobId: string | null;
  jobType: JobType | null;
  jobStatus: JobStatus | null;
  goal: string;
  label: string;
  relation: ResultRelation;
  relationLabel: string;
  relationDetail: string;
  hasJobDependency: boolean;
  conversion: ConversionPair | null;
  warnings: string[];
  deliverable: boolean;
  download: DownloadTarget | null;
  ancestors: LineageStep[];
  childIds: string[];
  resultGroupId: string | null;
}

export interface ResultGroupView {
  groupId: string;
  label: string;
  targetFormat: SupportedFormat;
  jobId: string;
  state: ArtifactState;
  artifactIds: string[];
  warnings: string[];
  deliverable: boolean;
  download: DownloadTarget | null;
  /** 结果组内文件顺序（Design.md §9.8：ZIP 固化文件顺序） */
  ordinal: number;
}

export interface JobResultView {
  jobId: string;
  jobType: JobType;
  status: JobStatus;
  goal: string;
  warnings: string[];
  blockedReason: string | null;
  deliveryState: JobDeliveryState;
  hasDeliverable: boolean;
  artifactIds: string[];
  dependsOn: string[];
  targetFormat: SupportedFormat | null;
  inputLabels: string[];
}

export interface ValidationEntry {
  eventId: number;
  message: string;
  severity: string;
  createdAt: string;
}

export interface ResultWarning {
  message: string;
  source: 'job' | 'artifact' | 'task';
  jobId: string | null;
}

export interface TaskResultModel {
  taskId: string;
  title: string;
  status: TaskStatus;
  createdAt: string;
  updatedAt: string;
  aggregate: Record<string, number>;
  results: ResultArtifactView[];
  intermediates: ResultArtifactView[];
  pending: ResultArtifactView[];
  groups: ResultGroupView[];
  jobs: JobResultView[];
  blockedJobs: JobResultView[];
  failedJobs: JobResultView[];
  warnings: ResultWarning[];
  validation: ValidationEntry[];
  hasDeliverable: boolean;
  archive: DownloadTarget | null;
  originals: LineageStep[];
  graph: LineageGraph;
}

function toNumberValue(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) return value;
  if (typeof value === 'string' && value.trim() !== '') {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : null;
  }
  return null;
}

function readAggregate(raw: unknown): Record<string, number> {
  if (typeof raw !== 'object' || raw === null) return {};
  const result: Record<string, number> = {};
  Object.entries(raw as Record<string, unknown>).forEach(([key, value]) => {
    const parsed = toNumberValue(value);
    if (parsed !== null) result[key] = parsed;
  });
  return result;
}

/** 每个产物自身的风险：只描述已知事实，不推测内容。 */
function artifactWarnings(artifact: ArtifactSummary): string[] {
  switch (artifact.state) {
    case 'staged':
      return ['该文件仍是暂存状态，验证通过并发布前不可交付'];
    case 'failed':
      return ['该文件生成失败，没有可交付内容'];
    case 'deleted':
      return ['该文件已被删除，无法再预览或下载'];
    default:
      return [];
  }
}

/**
 * 单产物视图。`deliveryClass` 决定它出现在结果区还是中间产物区；
 * 只有已发布的可交付产物才会生成下载入口。
 */
function buildArtifactView(
  artifact: ArtifactSummary,
  graph: LineageGraph,
  index: number,
): ResultArtifactView {
  const job = artifact.job_id === null ? undefined : graph.jobById[artifact.job_id];
  const relation = graph.relationOfArtifact[artifact.artifact_id] ??
    (job === undefined ? 'generated' : 'generated');
  const relationDescriptor = describeResultRelation(
    relation,
    (job?.depends_on ?? []).length > 0,
  );
  const node = graph.nodeById[artifact.artifact_id];
  const warnings = [...artifactWarnings(artifact), ...(job?.warnings ?? [])];
  const deliverable = isArtifactDeliverable(artifact);
  const groupId = job?.result_group_id ?? null;
  const group = groupId === null ? undefined : graph.groupById[groupId];

  return {
    artifactId: artifact.artifact_id,
    format: artifact.format,
    kind: artifact.kind,
    deliveryClass: deliveryClassOf(artifact.kind),
    state: artifact.state,
    sizeBytes: artifact.size_bytes,
    sha256: artifact.sha256,
    publishedAt: artifact.published_at,
    jobId: artifact.job_id,
    jobType: job?.job_type ?? null,
    jobStatus: job?.status ?? null,
    goal: job?.goal ?? '',
    label: node?.label ?? `产物 ${index + 1}`,
    relation,
    relationLabel: relationDescriptor.label,
    relationDetail: relationDescriptor.detail,
    hasJobDependency: (job?.depends_on ?? []).length > 0,
    conversion: graph.conversionOfArtifact[artifact.artifact_id] ?? null,
    warnings,
    deliverable,
    download: deliverable
      ? tryDownloadTarget(() =>
          artifactDownloadTarget(artifact, {
            label: node?.label ?? undefined,
            warnings,
          }),
        )
      : null,
    ancestors: lineageAncestors(graph, artifact.artifact_id),
    childIds: graph.childrenOf[artifact.artifact_id] ?? [],
    resultGroupId: group?.result_group_id ?? null,
  };
}

function buildGroupView(
  group: ResultGroupSummary,
  graph: LineageGraph,
  ordinal: number,
): ResultGroupView {
  const job = graph.jobById[group.job_id];
  const warnings = job === undefined ? [] : [...(job.warnings ?? [])];
  const artifactIds = [...(group.artifact_ids ?? [])];
  const deliverable = group.state === 'published' && artifactIds.length > 0;
  return {
    groupId: group.result_group_id,
    label: group.label,
    targetFormat: group.target_format,
    jobId: group.job_id,
    state: group.state,
    artifactIds,
    warnings,
    deliverable,
    download: deliverable
      ? tryDownloadTarget(() => resultGroupDownloadTarget(group, { warnings }))
      : null,
    ordinal,
  };
}

function buildJobView(
  job: JobSummary,
  detail: TaskDetail,
  graph: LineageGraph,
): JobResultView {
  const hasDeliverable = jobHasDeliverable(job, detail);
  const artifactIds = [
    ...(job.result_artifact_ids ?? []),
    ...(job.result_artifact_id === null || job.result_artifact_id === undefined
      ? []
      : [job.result_artifact_id]),
  ].filter((artifactId, index, all) => all.indexOf(artifactId) === index);

  const inputLabels = [...(job.input_refs ?? [])]
    .sort((left, right) => left.ordinal - right.ordinal)
    .map((input) => graph.nodeById[input.id]?.label ?? '（来源不在当前任务）');

  return {
    jobId: job.job_id,
    jobType: job.job_type,
    status: job.status,
    goal: job.goal,
    warnings: (job.warnings ?? []).map(withoutWarningWording),
    blockedReason: job.blocked_reason ?? null,
    deliveryState: jobDeliveryState(job, hasDeliverable),
    hasDeliverable,
    artifactIds,
    dependsOn: [...(job.depends_on ?? [])],
    targetFormat: job.target_format ?? null,
    inputLabels,
  };
}

function readValidationEntries(detail: TaskDetail): ValidationEntry[] {
  return (detail.recent_events ?? [])
    .filter((event) => event.type === 'validation.finished')
    .map((event) => ({
      eventId: event.event_id,
      message: withoutWarningWording(event.message),
      severity: event.severity,
      createdAt: event.created_at,
    }));
}

/** 主入口：一次算出整个结果区需要的数据，组件只负责渲染。 */
export function buildTaskResultModel(detail: TaskDetail): TaskResultModel {
  const graph = buildLineage(detail);
  const artifacts = detail.artifacts ?? [];

  const views = artifacts.map((artifact, index) =>
    buildArtifactView(artifact, graph, index),
  );

  const results = views.filter((view) => view.deliveryClass === 'result');
  const intermediates = views.filter((view) => view.deliveryClass === 'intermediate');
  const pending = views.filter(
    (view) => view.deliveryClass === 'working' || view.deliveryClass === 'internal',
  );

  const jobs = (detail.jobs ?? []).map((job) => buildJobView(job, detail, graph));
  const groups = (detail.result_groups ?? [])
    .map((group, index) => buildGroupView(group, graph, index))
    .sort((left, right) => left.ordinal - right.ordinal);

  const blockedJobs = jobs.filter((job) => job.deliveryState === 'blocked');
  const failedJobs = jobs.filter((job) => job.deliveryState === 'failed');

  const warnings: ResultWarning[] = [];
  jobs.forEach((job) => {
    job.warnings.forEach((message) =>
      warnings.push({ message, source: 'job', jobId: job.jobId }),
    );
    if (job.deliveryState === 'blocked' && job.blockedReason !== null) {
      warnings.push({
        message: `Job 被阻塞：${job.blockedReason}`,
        source: 'job',
        jobId: job.jobId,
      });
    }
  });
  views.forEach((view) => {
    if (view.state !== 'published') {
      artifactWarnings({
        artifact_id: view.artifactId,
        format: view.format,
        kind: view.kind,
        state: view.state,
        sha256: view.sha256,
        size_bytes: view.sizeBytes,
        job_id: view.jobId,
        published_at: view.publishedAt,
      }).forEach((message) =>
        warnings.push({ message, source: 'artifact', jobId: view.jobId }),
      );
    }
  });

  const hasDeliverable =
    results.some((view) => view.deliverable) ||
    intermediates.some((view) => view.deliverable) ||
    groups.some((group) => group.deliverable);

  const originals: LineageStep[] = (detail.uploaded_files ?? []).map((upload) => ({
    nodeId: upload.upload_id,
    label: upload.original_name,
    format: upload.format,
    jobId: null,
    jobType: null,
    deliverable: false,
  }));

  return {
    taskId: detail.task_id,
    title: detail.title,
    status: detail.status,
    createdAt: detail.created_at,
    updatedAt: detail.updated_at,
    aggregate: readAggregate(detail.aggregate),
    results,
    intermediates,
    pending,
    groups,
    jobs,
    blockedJobs,
    failedJobs,
    warnings,
    validation: readValidationEntries(detail),
    hasDeliverable,
    archive: hasDeliverable
      ? tryDownloadTarget(() =>
          taskArchiveTarget(detail.task_id, {
            warnings: warnings.map((warning) => warning.message),
          }),
        )
      : null,
    originals,
    graph,
  };
}

/**
 * 「原稿 / 结果」切换用的候选列表：结果侧是已发布可预览产物，原稿侧是上传原件。
 * 返回的顺序稳定，便于在右栏做前后切换。
 */
export function previewCandidates(model: TaskResultModel): {
  results: ResultArtifactView[];
  originals: LineageStep[];
} {
  return {
    results: [...model.results, ...model.intermediates].filter(
      (view) => view.state === 'published',
    ),
    originals: model.originals,
  };
}
