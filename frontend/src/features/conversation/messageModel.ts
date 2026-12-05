import type {
  ExecutionEvent,
  Schemas,
  TaskDetail,
  TurnStatus,
} from '../../lib/api/types';
import { withoutWarningWording } from '../../lib/text/neutralize';
import { getTaskStatusMeta } from '../tasks/taskStatus';
import { getJobStatusMeta } from '../jobs/jobStatus';

type JobSummary = Schemas['JobSummary'];

export type NoticeTone = 'normal' | 'muted' | 'success' | 'warning' | 'danger';

export interface ConversationNotice {
  id: string;
  text: string;
  tone: NoticeTone;
  timestamp: string;
}

export interface ConversationMessage {
  id: string;
  role: 'assistant' | 'system_notice';
  content: string;
  timestamp: string;
}

export interface TurnMessageGroup {
  turnId: string;
  sequence: number;
  instruction: string;
  statusLabel: string;
  createdAt: string;
  notices: ConversationNotice[];
  messages: ConversationMessage[];
}

export interface ConversationModel {
  groups: TurnMessageGroup[];
  taskNotices: ConversationNotice[];
  taskMessages: ConversationMessage[];
}

const TURN_STATUS_LABELS: Record<TurnStatus, string> = {
  queued: '已排队',
  planning: '正在生成计划',
  awaiting_clarification: '等待补充信息',
  running: '正在执行',
  waiting_dependency: '等待前置步骤',
  validating: '正在验证',
  repairing: '正在修复',
  succeeded: '已完成',
  partial_success: '部分成功',
  warning: '已完成',
  failed: '失败',
  interrupted: '已中断',
  cancelled: '已取消',
};

const TOOL_STEP_LABELS: Record<string, string> = {
  'text.read': '读取文本',
  'text.decode': '识别文件编码',
  'csv.profile': '分析表格结构',
  'csv.read': '读取表格数据',
  'markdown.read': '解析 Markdown 结构',
  'image.probe': '检查图片信息',
};

const CONVERSION_RESULT_LABELS = {
  succeeded: '完成',
  warning: '完成',
  failed: '失败',
} as const;

const VALIDATION_RESULT_LABELS = {
  passed: '通过',
  warning: '通过',
  failed: '未通过',
} as const;

const TEMPLATE_STATUS_LABELS = {
  succeeded: '通过',
  warning: '通过',
  blocked: '缺少必需标记',
  failed: '失败',
} as const;

function noticeToneForJobStatus(
  status: JobSummary['status'],
): NoticeTone {
  const tone = getJobStatusMeta(status).tone;
  if (tone === 'danger') return 'danger';
  if (tone === 'warning') return 'warning';
  if (tone === 'success') return 'success';
  if (tone === 'active') return 'normal';
  return 'muted';
}

export function getTurnStatusLabel(status: TurnStatus): string {
  return TURN_STATUS_LABELS[status];
}

function jobGoal(
  jobId: string | null,
  jobsById: Map<string, JobSummary>,
): string {
  if (!jobId) return '当前步骤';
  return jobsById.get(jobId)?.goal ?? '当前步骤';
}

/**
 * 把瘦事件翻译成用户可读的进度消息。
 * 只使用契约里的状态与计数，不展示模型原始推理或内部函数名。
 */
export function describeExecutionEvent(
  event: ExecutionEvent,
  jobsById: Map<string, JobSummary>,
): { text: string; tone: NoticeTone } | null {
  switch (event.type) {
    case 'task.queued':
      return { text: '任务已进入执行队列', tone: 'muted' };
    case 'task.started':
      return { text: '任务开始执行', tone: 'normal' };
    case 'plan.created':
      return {
        text: `已生成执行计划，共 ${event.data.job_count} 个步骤`,
        tone: 'normal',
      };
    case 'clarification.required':
      return {
        text: `需要补充信息：${event.data.question}`,
        tone: 'warning',
      };
    case 'job.waiting':
      return {
        text: `步骤「${jobGoal(event.job_id, jobsById)}」等待前置步骤完成`,
        tone: 'muted',
      };
    case 'job.status': {
      const meta = getJobStatusMeta(event.data.status);
      return {
        text: `步骤「${jobGoal(event.job_id, jobsById)}」${meta.label}`,
        tone: noticeToneForJobStatus(event.data.status),
      };
    }
    case 'job.blocked':
      return {
        text: `步骤「${jobGoal(event.job_id, jobsById)}」被阻塞：${event.data.blocked_reason}`,
        tone: 'danger',
      };
    case 'template.diagnosed':
      return {
        text: `模板诊断${TEMPLATE_STATUS_LABELS[event.data.status]}`,
        tone: event.data.status === 'succeeded' ? 'success' : 'warning',
      };
    case 'conversion.started':
      return {
        text: `${event.data.source_format.toUpperCase()} → ${event.data.target_format.toUpperCase()} 转换开始`,
        tone: 'normal',
      };
    case 'conversion.finished':
      return {
        text: `${event.data.source_format.toUpperCase()} → ${event.data.target_format.toUpperCase()} 转换${CONVERSION_RESULT_LABELS[event.data.status]}`,
        tone: event.data.status === 'failed' ? 'danger' : 'success',
      };
    case 'tool.started':
      return {
        text: `正在执行：${TOOL_STEP_LABELS[event.data.tool_name] ?? '文档处理步骤'}`,
        tone: 'normal',
      };
    case 'tool.finished':
      return {
        text: `处理步骤${CONVERSION_RESULT_LABELS[event.data.status]}，用时 ${event.data.duration_ms} 毫秒`,
        tone: event.data.status === 'failed' ? 'danger' : 'success',
      };
    case 'validation.finished':
      return {
        text: `验证${VALIDATION_RESULT_LABELS[event.data.status]}`,
        tone: event.data.status === 'failed' ? 'danger' : 'success',
      };
    case 'artifact.ready':
      return { text: '结果产物已生成', tone: 'success' };
    case 'turn.finished':
      return {
        text: `本轮${getTurnStatusLabel(event.data.turn_status)}`,
        tone: event.data.turn_status === 'failed' ? 'danger' : 'normal',
      };
    case 'task.finished': {
      const meta = getTaskStatusMeta(event.data.task_status);
      return {
        text: `任务${meta.label}`,
        tone:
          meta.tone === 'danger'
            ? 'danger'
            : meta.tone === 'warning'
              ? 'warning'
              : meta.tone === 'success'
                ? 'success'
                : 'normal',
      };
    }
    case 'heartbeat':
      return null;
  }
}

function dedupeEvents(events: ExecutionEvent[]): ExecutionEvent[] {
  const seen = new Set<number>();
  return events
    .filter((event) => {
      if (seen.has(event.seq)) return false;
      seen.add(event.seq);
      return true;
    })
    .sort((left, right) => left.seq - right.seq);
}

/** 把任务详情与已缓存的执行事件整理成「轮次 + 进度消息」模型 */
export function buildConversationModel(
  detail: TaskDetail,
  events: ExecutionEvent[],
): ConversationModel {
  const jobsById = new Map<string, JobSummary>(
    (detail.jobs ?? []).map((job) => [job.job_id, job]),
  );
  const turns = [...(detail.turns ?? [])].sort(
    (left, right) => left.sequence - right.sequence,
  );

  const groups: TurnMessageGroup[] = turns.map((turn) => ({
    turnId: turn.turn_id,
    sequence: turn.sequence,
    instruction: turn.instruction,
    statusLabel: getTurnStatusLabel(turn.status),
    createdAt: turn.created_at,
    notices: [],
    messages: [],
  }));

  const taskNotices: ConversationNotice[] = [];
  const taskMessages: ConversationMessage[] = [];

  for (const message of detail.messages ?? []) {
    if (message.role === 'user') continue;
    const visibleMessage: ConversationMessage = {
      id: `message-${message.message_id}`,
      role: message.role,
      content: withoutWarningWording(message.content),
      timestamp: message.created_at,
    };
    const group = groups.find((item) => item.turnId === message.turn_id);
    if (group) group.messages.push(visibleMessage);
    else taskMessages.push(visibleMessage);
  }

  for (const event of dedupeEvents(events)) {
    const described = describeExecutionEvent(event, jobsById);
    if (!described) continue;
    const notice: ConversationNotice = {
      id: `event-${event.seq}`,
      text: withoutWarningWording(described.text),
      tone: described.tone,
      timestamp: event.timestamp,
    };
    const group = event.turn_id
      ? groups.find((item) => item.turnId === event.turn_id)
      : undefined;
    if (group) group.notices.push(notice);
    else if (groups.length > 0 && !event.turn_id) {
      groups[groups.length - 1]!.notices.push(notice);
    } else {
      taskNotices.push(notice);
    }
  }

  return { groups, taskNotices, taskMessages };
}
