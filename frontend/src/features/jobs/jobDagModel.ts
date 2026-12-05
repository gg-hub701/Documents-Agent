import { withoutWarningWording } from '../../lib/text/neutralize';
import type {
  ExecutionEvent,
  JobStatus,
  Schemas,
} from '../../lib/api/types';

type JobSummary = Schemas['JobSummary'];

export interface JobToolStepView {
  id: string;
  toolName: string;
  label: string;
  status: 'running' | 'succeeded' | 'warning' | 'failed';
  startedAt: string | null;
  finishedAt: string | null;
  durationMs: number | null;
}

export interface JobDependencyView {
  jobId: string;
  label: string;
  status: JobStatus | null;
  released: boolean;
  unknown: boolean;
}

export interface JobDagNode {
  jobId: string;
  goal: string;
  jobType: JobSummary['job_type'];
  rawStatus: JobStatus;
  effectiveStatus: JobStatus;
  dependencyState: JobSummary['dependency_state'];
  targetFormat: JobSummary['target_format'];
  depth: number;
  dependencies: JobDependencyView[];
  dependenciesReady: boolean;
  blockedReason: string | null;
  blockedAt: string | null;
  waitingAt: string | null;
  repairRounds: number;
  lastRepairAt: string | null;
  warnings: string[];
  warningAt: string | null;
  tools: JobToolStepView[];
}

export interface JobDagSummary {
  total: number;
  completed: number;
  active: number;
  waiting: number;
  executing: number;
  blocked: number;
  failed: number;
  interrupted: number;
  warning: number;
  partialSuccess: boolean;
}

export interface JobDagModel {
  nodes: JobDagNode[];
  summary: JobDagSummary;
}

export interface BuildJobDagModelOptions {
  jobs: JobSummary[];
  events?: ExecutionEvent[];
  publishedArtifactIds?: Iterable<string>;
  publishedGroupIds?: Iterable<string>;
}

const TERMINAL_RELEASED_STATUSES = new Set<JobStatus>([
  'succeeded',
  'warning',
]);
const FAILED_DEPENDENCY_STATUSES = new Set<JobStatus>([
  'failed',
  'blocked',
  'interrupted',
]);
const ACTIVE_STATUSES = new Set<JobStatus>([
  'planned',
  'waiting_dependency',
  'analyzing',
  'profiling_template',
  'converting',
  'generating',
  'modifying',
  'validating',
  'repairing',
]);

const TOOL_LABELS: Record<string, string> = {
  'document.read': '读取文档',
  'text.read': '读取文本',
  'text.decode': '识别文件编码',
  'csv.profile': '分析表格结构',
  'csv.read': '读取表格数据',
  'markdown.read': '解析 Markdown 结构',
  'image.probe': '检查图片信息',
};

export function toolStepLabel(toolName: string): string {
  return TOOL_LABELS[toolName] ?? '文档处理步骤';
}

export function jobOutputIds(job: JobSummary): string[] {
  const ids = [
    ...(job.result_artifact_ids ?? []),
    ...(job.result_artifact_id ? [job.result_artifact_id] : []),
  ];
  return ids.filter((id, index) => ids.indexOf(id) === index);
}

export function buildJobDagModel({
  jobs,
  events = [],
  publishedArtifactIds = [],
  publishedGroupIds = [],
}: BuildJobDagModelOptions): JobDagModel {
  const jobsById = new Map(jobs.map((job) => [job.job_id, job]));
  const publishedArtifacts = new Set(publishedArtifactIds);
  const publishedGroups = new Set(publishedGroupIds);
  const eventsByJob = groupEventsByJob(events);
  const indexById = new Map(
    jobs.map((job, index) => [job.job_id, index]),
  );

  const releasedCache = new Map<string, boolean>();
  const released = (jobId: string): boolean => {
    const cached = releasedCache.get(jobId);
    if (cached !== undefined) return cached;
    const job = jobsById.get(jobId);
    if (!job) return false;
    let value = false;
    if (TERMINAL_RELEASED_STATUSES.has(job.status)) {
      const outputs = jobOutputIds(job);
      if (outputs.length > 0) {
        value = outputs.every((id) => publishedArtifacts.has(id));
      } else if (job.result_group_id) {
        value = publishedGroups.has(job.result_group_id);
      } else {
        value = job.job_type === 'read';
      }
    }
    releasedCache.set(jobId, value);
    return value;
  };

  const depthCache = new Map<string, number>();
  const depthOf = (jobId: string, visiting = new Set<string>()): number => {
    const cached = depthCache.get(jobId);
    if (cached !== undefined) return cached;
    if (visiting.has(jobId)) return 0;
    visiting.add(jobId);
    const job = jobsById.get(jobId);
    const dependencies = (job?.depends_on ?? []).filter((id) =>
      jobsById.has(id),
    );
    const depth =
      dependencies.length === 0
        ? 0
        : 1 +
          Math.max(
            ...dependencies.map((dependencyId) =>
              depthOf(dependencyId, new Set(visiting)),
            ),
          );
    depthCache.set(jobId, depth);
    return depth;
  };

  const nodes = jobs
    .map((job): JobDagNode => {
      const jobEvents = eventsByJob.get(job.job_id) ?? [];
      const dependencies = (job.depends_on ?? []).map((id) => {
        const dependency = jobsById.get(id);
        if (!dependency) {
          return {
            jobId: id,
            label: '未知前驱',
            status: null,
            released: false,
            unknown: true,
          };
        }
        return {
          jobId: id,
          label: dependency.goal,
          status: dependency.status,
          released: released(id),
          unknown: false,
        };
      });
      const dependenciesReady =
        dependencies.every((dependency) => dependency.released);
      const failedDependency = dependencies.find((dependency) =>
        dependency.status !== null &&
        FAILED_DEPENDENCY_STATUSES.has(dependency.status),
      );
      const hasDependencies = (job.depends_on ?? []).length > 0;
      const blockedReason =
        job.blocked_reason ??
        (failedDependency
          ? `必要前驱「${failedDependency.label}」未发布`
          : null);

      let effectiveStatus = job.status;
      if (
        job.status === 'blocked' ||
        job.dependency_state === 'blocked' ||
        failedDependency
      ) {
        effectiveStatus = 'blocked';
      } else if (
        (job.dependency_state === 'waiting' ||
          (hasDependencies && !dependenciesReady)) &&
        ACTIVE_STATUSES.has(job.status)
      ) {
        effectiveStatus = 'waiting_dependency';
      }

      const repairState = repairDetails(job, jobEvents);
      const warningAt = latestWarningAt(jobEvents);
      return {
        jobId: job.job_id,
        goal: job.goal,
        jobType: job.job_type,
        rawStatus: job.status,
        effectiveStatus,
        dependencyState: job.dependency_state,
        targetFormat: job.target_format,
        depth: depthOf(job.job_id),
        dependencies,
        dependenciesReady,
        blockedReason,
        blockedAt: latestEventAt(jobEvents, 'job.blocked'),
        waitingAt: firstEventAt(jobEvents, 'job.waiting'),
        repairRounds: repairState.rounds,
        lastRepairAt: repairState.lastAt,
        warnings: (job.warnings ?? []).map(withoutWarningWording),
        warningAt,
        tools: toolSteps(job.job_id, jobEvents),
      };
    })
    .sort((left, right) => {
      const byDepth = left.depth - right.depth;
      if (byDepth !== 0) return byDepth;
      return (
        (indexById.get(left.jobId) ?? 0) -
        (indexById.get(right.jobId) ?? 0)
      );
    });

  const count = (status: JobStatus): number =>
    nodes.filter((node) => node.effectiveStatus === status).length;
  const completed = count('succeeded') + count('warning');
  const blocked = count('blocked');
  const failed = count('failed');
  const interrupted = count('interrupted');
  const waiting =
    count('planned') + count('waiting_dependency');
  const active = nodes.filter((node) =>
    ACTIVE_STATUSES.has(node.effectiveStatus),
  ).length;

  return {
    nodes,
    summary: {
      total: nodes.length,
      completed,
      active,
      waiting,
      executing: Math.max(0, active - waiting),
      blocked,
      failed,
      interrupted,
      warning: count('warning'),
      partialSuccess:
        completed > 0 && blocked + failed + interrupted > 0,
    },
  };
}

function groupEventsByJob(
  events: ExecutionEvent[],
): Map<string, ExecutionEvent[]> {
  const grouped = new Map<string, ExecutionEvent[]>();
  for (const event of [...events].sort((left, right) => left.seq - right.seq)) {
    if (event.job_id === null) continue;
    const current = grouped.get(event.job_id) ?? [];
    current.push(event);
    grouped.set(event.job_id, current);
  }
  return grouped;
}

function repairDetails(
  job: JobSummary,
  events: ExecutionEvent[],
): { rounds: number; lastAt: string | null } {
  let rounds = 0;
  let repairing = false;
  let lastAt: string | null = null;
  for (const event of events) {
    if (event.type !== 'job.status') continue;
    if (event.data.status === 'repairing' && !repairing) {
      rounds += 1;
      lastAt = event.timestamp;
    }
    repairing = event.data.status === 'repairing';
  }
  if (rounds === 0 && job.status === 'repairing') rounds = 1;
  return { rounds, lastAt };
}

function firstEventAt(
  events: ExecutionEvent[],
  type: ExecutionEvent['type'],
): string | null {
  return events.find((event) => event.type === type)?.timestamp ?? null;
}

function latestEventAt(
  events: ExecutionEvent[],
  type: ExecutionEvent['type'],
): string | null {
  return [...events]
    .reverse()
    .find((event) => event.type === type)?.timestamp ?? null;
}

function latestWarningAt(events: ExecutionEvent[]): string | null {
  for (const event of [...events].reverse()) {
    if (
      (event.type === 'job.status' && event.data.status === 'warning') ||
      (event.type === 'validation.finished' &&
        event.data.status === 'warning') ||
      (event.type === 'tool.finished' &&
        event.data.status === 'warning') ||
      (event.type === 'conversion.finished' &&
        event.data.status === 'warning') ||
      (event.type === 'template.diagnosed' &&
        event.data.status === 'warning')
    ) {
      return event.timestamp;
    }
  }
  return null;
}

function toolSteps(
  jobId: string,
  events: ExecutionEvent[],
): JobToolStepView[] {
  const tools: JobToolStepView[] = [];
  for (const event of events) {
    if (event.type === 'tool.started') {
      tools.push({
        id: `${jobId}-${event.seq}`,
        toolName: event.data.tool_name,
        label: toolStepLabel(event.data.tool_name),
        status: 'running',
        startedAt: event.timestamp,
        finishedAt: null,
        durationMs: null,
      });
      continue;
    }
    if (event.type !== 'tool.finished') continue;
    const running = [...tools]
      .reverse()
      .find(
        (tool) =>
          tool.toolName === event.data.tool_name &&
          tool.status === 'running',
      );
    if (running) {
      running.status = event.data.status;
      running.finishedAt = event.timestamp;
      running.durationMs = event.data.duration_ms;
    } else {
      tools.push({
        id: `${jobId}-${event.seq}`,
        toolName: event.data.tool_name,
        label: toolStepLabel(event.data.tool_name),
        status: event.data.status,
        startedAt: null,
        finishedAt: event.timestamp,
        durationMs: event.data.duration_ms,
      });
    }
  }
  return tools;
}
