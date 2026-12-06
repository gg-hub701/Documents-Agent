/**
 * 后端 DTO ↔ 前端领域模型 的映射。
 * 领域模型（Session/Message/Job/Artifact）沿用第一版前端的形状，
 * 让所有展示组件保持不动，只替换数据来源。
 */
import type {
  Artifact,
  Clarification,
  FileFormat,
  Job,
  JobStatus,
  JobType,
  Message,
  Session,
  TaskStatus,
  UploadRecord,
} from '../../types';
import type {
  ArtifactDto,
  JobDto,
  TaskDetailDto,
  TaskSummaryDto,
  UploadedFileDto,
} from '../../api/client';

const JOB_TYPE_LABELS: Record<JobType, string> = {
  read: '读取与解析',
  edit: '编辑文档',
  convert: '格式转换',
  template_generate: '模板生成',
  generate_from_scratch: '从零生成',
  image_compose: '图片合成',
};

export function jobTypeLabel(type: JobType | string): string {
  return JOB_TYPE_LABELS[type as JobType] ?? String(type);
}

export function toJob(job: JobDto): Job {
  const warnings = job.warnings ?? [];
  return {
    job_id: job.job_id,
    job_type: job.job_type as JobType,
    goal: job.goal || jobTypeLabel(job.job_type),
    status: job.status as JobStatus,
    depends_on: job.depends_on ?? [],
    target_format: job.target_format ?? undefined,
    dependency_state: (job.dependency_state as Job['dependency_state']) ?? 'ready',
    result_artifact_id: job.result_artifact_id ?? undefined,
    result_group_id: job.result_group_id ?? undefined,
    result_artifact_ids: job.result_artifact_ids ?? [],
    input_refs: job.input_refs ?? [],
    warnings,
    tools: [],
    validations: warnings.map((message, index) => ({
      id: `${job.job_id}-warn-${index}`,
      validator: 'pipeline',
      label: message,
      status: 'warning' as const,
      summary: message,
    })),
    blocked_reason: job.blocked_reason ?? undefined,
  };
}

const GENERIC_LABEL = /产物$/;

function stripExtension(name: string): string {
  return name.replace(/\.[^.]+$/, '');
}

interface NamingContext {
  detail: TaskDetailDto;
  jobs: Map<string, JobDto>;
  uploads: UploadedFileDto[];
  artifacts: Map<string, ArtifactDto>;
  labels: Map<string, string>;
}

function buildNamingContext(detail: TaskDetailDto): NamingContext {
  return {
    detail,
    jobs: new Map((detail.jobs ?? []).map((job) => [job.job_id, job])),
    uploads: detail.uploaded_files ?? [],
    artifacts: new Map(
      (detail.artifacts ?? []).map((item) => [item.artifact_id, item]),
    ),
    labels: new Map(),
  };
}

/** 顺着 input_refs 往上找这份产物是从哪来的：上传原件优先，其次是上一轮的产物名字。 */
function sourceStem(artifact: ArtifactDto, ctx: NamingContext): string | null {
  const job = artifact.job_id ? ctx.jobs.get(artifact.job_id) : undefined;
  for (const ref of job?.input_refs ?? []) {
    const upload = ctx.uploads.find(
      (item) => item.file_id === ref.id || item.upload_id === ref.id,
    );
    if (upload?.original_name) return stripExtension(upload.original_name);
    const previous = ctx.labels.get(ref.id);
    if (previous) return stripExtension(previous);
  }
  return null;
}

function uniqueName(base: string, extension: string, taken: Set<string>): string {
  let candidate = `${base}.${extension}`;
  let index = 2;
  while (taken.has(candidate)) {
    candidate = `${base}（${index}）.${extension}`;
    index += 1;
  }
  taken.add(candidate);
  return candidate;
}

function baseNameFor(artifact: ArtifactDto, ctx: NamingContext): string {
  const stem = sourceStem(artifact, ctx);
  const job = artifact.job_id ? ctx.jobs.get(artifact.job_id) : undefined;
  const group = (ctx.detail.result_groups ?? []).find((item) =>
    item.artifact_ids.includes(artifact.artifact_id),
  );

  if (artifact.kind === 'page_image') {
    return stem ? `${stem} 预览页` : '页面预览';
  }
  if (artifact.kind === 'intermediate') {
    return stem ? `${stem}（处理中）` : '中间文件';
  }
  if (job?.job_type === 'edit' && stem) return `${stem}（编辑副本）`;
  if (group?.label && !GENERIC_LABEL.test(group.label)) {
    return stripExtension(group.label);
  }
  if (stem) return stem;
  if (job?.goal) return job.goal.slice(0, 24);
  return `${String(artifact.format).toUpperCase()} 文件`;
}

/**
 * 一次算完整份任务的产物名：
 * 1. 每个产物优先沿用来源文件（多轮时顺着 input_refs 追上一轮产物名）；
 * 2. 同名时自动加「（2）」，保证每个交付物都能被区分。
 */
export function buildArtifactLabels(detail: TaskDetailDto): Map<string, string> {
  const ctx = buildNamingContext(detail);
  const ordered = [...(detail.artifacts ?? [])].sort((a, b) =>
    String(a.published_at ?? '').localeCompare(String(b.published_at ?? '')),
  );
  const taken = new Set<string>();
  for (const artifact of ordered) {
    const base = baseNameFor(artifact, ctx);
    const target = String(artifact.format).toLowerCase();
    ctx.labels.set(artifact.artifact_id, uniqueName(base, target, taken));
  }
  return ctx.labels;
}

export function toArtifact(
  artifact: ArtifactDto,
  detail: TaskDetailDto,
  labels?: Map<string, string>,
): Artifact {
  const state = artifact.state as Artifact['state'];
  return {
    artifact_id: artifact.artifact_id,
    job_id: artifact.job_id ?? '',
    label:
      labels?.get(artifact.artifact_id) ??
      buildArtifactLabels(detail).get(artifact.artifact_id) ??
      artifact.format.toUpperCase(),
    format: artifact.format as FileFormat,
    size_bytes: artifact.size_bytes,
    kind: artifact.kind as Artifact['kind'],
    state,
    sha256: artifact.sha256,
    warning:
      state === 'staged'
        ? '该文件仍是暂存状态，验证并发布前不可交付'
        : state === 'failed'
          ? '该文件生成失败，没有可交付内容'
          : state === 'deleted'
            ? '该文件已被删除'
            : undefined,
    result_group_id: detail.result_groups?.find((item) =>
      item.artifact_ids.includes(artifact.artifact_id),
    )?.result_group_id,
  };
}

export function toUpload(record: UploadedFileDto): UploadRecord {
  return {
    upload_id: record.upload_id,
    file_id: record.file_id,
    original_name: record.original_name,
    format: record.format,
    size_bytes: record.size_bytes,
    status: 'validated',
    role: (record.selected_role as UploadRecord['role']) ?? 'pending',
    role_evidence: record.candidate_roles?.[0]?.evidence?.join('；'),
  };
}

function buildMessages(detail: TaskDetailDto, artifacts: Artifact[], jobs: Job[]): Message[] {
  const byTurn = new Map<string, Message[]>();
  for (const message of detail.messages ?? []) {
    const bucket = byTurn.get(message.turn_id) ?? [];
    bucket.push({
      id: message.message_id,
      role: message.role,
      content: message.content,
      created_at: message.created_at,
    });
    byTurn.set(message.turn_id, bucket);
  }

  const turns = [...(detail.turns ?? [])].sort((a, b) => a.sequence - b.sequence);
  const messages: Message[] = [];

  turns.forEach((turn, index) => {
    const turnMessages = byTurn.get(turn.turn_id) ?? [];
    const userMessages = turnMessages.filter((item) => item.role === 'user');
    const assistantMessages = turnMessages.filter((item) => item.role !== 'user');

    if (userMessages.length > 0) {
      const withUploads =
        index === 0 && detail.uploaded_files.length > 0
          ? userMessages.map((item, position) =>
              position === 0
                ? { ...item, attachments: detail.uploaded_files.map(toUpload) }
                : item,
            )
          : userMessages;
      messages.push(...withUploads);
    } else if (turn.instruction) {
      messages.push({
        id: `turn-${turn.turn_id}`,
        role: 'user',
        content: turn.instruction,
        created_at: turn.created_at,
        attachments:
          index === 0 && detail.uploaded_files.length > 0
            ? detail.uploaded_files.map(toUpload)
            : undefined,
      });
    }

    const isLast = index === turns.length - 1;
    const attachmentText = assistantMessages.map((item) => item.content).join('\n\n');
    messages.push({
      id: `assistant-${turn.turn_id}`,
      role: 'assistant',
      content: attachmentText,
      created_at: turn.finished_at ?? turn.started_at ?? turn.created_at,
      attachments: isLast ? undefined : undefined,
      jobs: isLast ? jobs : undefined,
      artifacts: isLast ? artifacts : undefined,
    });
  });

  if (turns.length === 0) {
    for (const message of detail.messages ?? []) {
      messages.push({
        id: message.message_id,
        role: message.role,
        content: message.content,
        created_at: message.created_at,
      });
    }
  }

  const pending = detail.pending_clarification;
  if (pending && detail.status === 'awaiting_clarification') {
    const clarification: Clarification = {
      id: pending.clarification_id,
      question: pending.question,
      status: pending.status === 'expired' ? 'cancelled' : pending.status,
      suggested_answers: (pending.options ?? []).map((option) => ({
        label: option.label,
        value: option.value,
        rationale: option.rationale ?? '',
        recommended: option.recommended,
      })),
    };
    const last = messages[messages.length - 1];
    if (last && last.role === 'assistant') {
      last.clarification = clarification;
    } else {
      messages.push({
        id: `assistant-${pending.clarification_id}`,
        role: 'assistant',
        content: '',
        created_at: detail.updated_at,
        clarification,
      });
    }
  }

  return messages;
}

export function toSession(detail: TaskDetailDto): Session {
  const labels = buildArtifactLabels(detail);
  const artifacts = (detail.artifacts ?? []).map((item) =>
    toArtifact(item, detail, labels),
  );
  const jobs = (detail.jobs ?? []).map(toJob);
  return {
    id: detail.task_id,
    title: detail.title,
    status: detail.status as TaskStatus,
    created_at: detail.created_at,
    updated_at: detail.updated_at,
    messages: buildMessages(detail, artifacts, jobs),
    uploads: (detail.uploaded_files ?? []).map(toUpload),
    artifacts,
    jobs,
  };
}

export function toSessionStub(summary: TaskSummaryDto): Session {
  return {
    id: summary.task_id,
    title: summary.title,
    status: summary.status as TaskStatus,
    created_at: summary.created_at,
    updated_at: summary.updated_at,
    messages: [],
    uploads: [],
    artifacts: [],
    jobs: [],
  };
}

export function isActiveStatus(status: TaskStatus | string): boolean {
  return [
    'queued',
    'running',
    'waiting_dependency',
    'validating',
    'repairing',
    'awaiting_clarification',
  ].includes(String(status));
}
