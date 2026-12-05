import type { QueryClient } from '@tanstack/react-query';

import { EventCursor } from '../api/eventAdapter';
import { getTaskDetail } from '../api/client';
import type {
  ExecutionEvent,
  TaskDetail,
  TaskStatus,
  TaskSummary,
} from '../api/types';

export const TASK_EVENT_QUERY_KEYS = {
  detail: (taskId: string) => ['task', taskId] as const,
  taskData: (taskId: string) => ['task', taskId] as const,
  list: ['tasks'] as const,
  timeline: (taskId: string) => ['task-events', taskId] as const,
  artifacts: (taskId: string) => ['artifacts', taskId] as const,
  previews: (taskId: string) => ['previews', taskId] as const,
  templateInspection: (taskId: string, inspectionId: string) =>
    ['template-inspection', taskId, inspectionId] as const,
};

export type TaskEventConsumption =
  | 'accepted'
  | 'duplicate'
  | 'out-of-order'
  | 'heartbeat'
  | 'finished'
  | 'foreign-task';

export type TaskDetailRecovery = 'applied' | 'superseded';

interface TaskEventControllerOptions {
  loadTaskDetail?: (taskId: string) => Promise<TaskDetail>;
}

interface TaskListCache {
  pages: {
    items: TaskSummary[];
  }[];
}

function taskStatusForEvent(
  event: ExecutionEvent,
): TaskStatus | undefined {
  switch (event.type) {
    case 'task.queued':
      return 'queued';
    case 'task.started':
      return 'running';
    case 'clarification.required':
      return 'awaiting_clarification';
    case 'task.finished':
      return event.data.task_status;
    default:
      return undefined;
  }
}

function patchTaskDetail(
  detail: TaskDetail,
  event: ExecutionEvent,
): TaskDetail {
  const nextStatus = taskStatusForEvent(event);
  const jobs = detail.jobs?.map((job) => {
    if (event.job_id !== job.job_id) return job;

    if (event.type === 'job.status') {
      return {
        ...job,
        status: event.data.status,
        dependency_state: event.data.dependency_state,
      };
    }
    if (event.type === 'job.waiting') {
      return {
        ...job,
        status: 'waiting_dependency' as const,
        dependency_state: 'waiting' as const,
      };
    }
    if (event.type === 'job.blocked') {
      return {
        ...job,
        status: 'blocked' as const,
        dependency_state: 'blocked' as const,
        blocked_reason: event.data.blocked_reason,
      };
    }
    return job;
  });

  return {
    ...detail,
    status: nextStatus ?? detail.status,
    jobs,
    updated_at: event.timestamp,
  };
}

function mergeTimelineEvent(
  events: ExecutionEvent[],
  event: ExecutionEvent,
): ExecutionEvent[] {
  if (events.some((item) => item.seq === event.seq)) return events;
  return [...events, event].sort((left, right) => left.seq - right.seq);
}

function isOlderThan(event: ExecutionEvent, timestamp: string): boolean {
  return isTimestampOlder(event.timestamp, timestamp);
}

function isTimestampOlder(candidate: string, current: string): boolean {
  const candidateTime = Date.parse(candidate);
  const currentTime = Date.parse(current);
  return Number.isFinite(candidateTime)
    && Number.isFinite(currentTime)
    && candidateTime < currentTime;
}

export class TaskEventController {
  private readonly cursor = new EventCursor();
  private readonly loadTaskDetail: (taskId: string) => Promise<TaskDetail>;
  private recoveryGeneration = 0;

  constructor(
    private readonly queryClient: QueryClient,
    private readonly taskId: string,
    options: TaskEventControllerOptions = {},
  ) {
    this.loadTaskDetail = options.loadTaskDetail ?? getTaskDetail;
  }

  get cursorValue(): number {
    return this.cursor.value;
  }

  async rewindAndRecover(): Promise<TaskDetailRecovery> {
    this.cursor.rewind();
    return this.restoreTaskDetail();
  }

  async recoverTaskDetail(): Promise<TaskDetailRecovery> {
    return this.restoreTaskDetail();
  }

  async consume(event: ExecutionEvent): Promise<TaskEventConsumption> {
    if (event.task_id !== this.taskId) return 'foreign-task';

    const disposition = this.cursor.inspect(event);
    if (disposition === 'heartbeat') return 'heartbeat';
    if (disposition === 'duplicate') return 'duplicate';
    if (disposition === 'out-of-order') {
      if (event.type === 'task.finished') {
        await this.recoverFinishedTask();
        return 'finished';
      }
      await this.restoreTaskDetail();
      return disposition;
    }

    this.recoveryGeneration += 1;
    this.updateTimeline(event);
    this.updateTaskCaches(event);

    if (event.type === 'task.finished') {
      await this.recoverFinishedTask();
      return 'finished';
    }

    await this.queryClient.invalidateQueries({
      queryKey: TASK_EVENT_QUERY_KEYS.detail(this.taskId),
      refetchType: 'active',
    });
    return 'accepted';
  }

  private updateTimeline(event: ExecutionEvent): void {
    this.queryClient.setQueryData<ExecutionEvent[]>(
      TASK_EVENT_QUERY_KEYS.timeline(this.taskId),
      (events = []) => mergeTimelineEvent(events, event),
    );
  }

  private updateTaskCaches(event: ExecutionEvent): void {
    this.queryClient.setQueryData<TaskDetail>(
      TASK_EVENT_QUERY_KEYS.detail(this.taskId),
      (detail) =>
        detail && (
          isOlderThan(event, detail.updated_at)
            ? detail
            : patchTaskDetail(detail, event)
        ),
    );

    const nextStatus = taskStatusForEvent(event);
    if (!nextStatus) return;

    this.queryClient.setQueriesData<TaskListCache>(
      { queryKey: TASK_EVENT_QUERY_KEYS.list },
      (cache) =>
        cache && {
          ...cache,
          pages: cache.pages.map((page) => ({
            ...page,
            items: page.items.map((task) =>
              task.task_id === this.taskId
                && !isOlderThan(event, task.updated_at)
                ? {
                    ...task,
                    status: nextStatus,
                    updated_at: event.timestamp,
                  }
                : task,
            ),
          })),
        },
    );
  }

  private async recoverFinishedTask(): Promise<void> {
    let recoveryError: unknown;
    try {
      await this.restoreTaskDetail();
    } catch (error) {
      recoveryError = error;
    }

    await Promise.all([
      this.queryClient.invalidateQueries({
        queryKey: TASK_EVENT_QUERY_KEYS.taskData(this.taskId),
        refetchType: 'none',
      }),
      this.queryClient.invalidateQueries({
        queryKey: TASK_EVENT_QUERY_KEYS.list,
      }),
      this.queryClient.invalidateQueries({
        queryKey: TASK_EVENT_QUERY_KEYS.artifacts(this.taskId),
        refetchType: 'active',
      }),
      this.queryClient.invalidateQueries({
        queryKey: TASK_EVENT_QUERY_KEYS.previews(this.taskId),
        refetchType: 'active',
      }),
    ]);

    if (recoveryError !== undefined) throw recoveryError;
  }

  private async restoreTaskDetail(): Promise<TaskDetailRecovery> {
    const generation = ++this.recoveryGeneration;
    await this.queryClient.cancelQueries({
      queryKey: TASK_EVENT_QUERY_KEYS.detail(this.taskId),
      exact: true,
    });
    const detail = await this.loadTaskDetail(this.taskId);
    if (generation !== this.recoveryGeneration) return 'superseded';
    this.queryClient.setQueryData(
      TASK_EVENT_QUERY_KEYS.detail(this.taskId),
      detail,
    );
    return 'applied';
  }
}
