import { taskEventsUrl } from '../../api/client';

export const TASK_EVENT_TYPES = [
  'task.queued',
  'task.started',
  'plan.created',
  'clarification.required',
  'job.waiting',
  'job.status',
  'job.blocked',
  'tool.started',
  'tool.finished',
  'validation.finished',
  'artifact.ready',
  'turn.finished',
  'task.finished',
] as const;

export interface TaskEventStreamHandlers {
  onEvent: (type: (typeof TASK_EVENT_TYPES)[number], event: Event) => void;
  onOpen: () => void;
  onError: () => void;
}

export function createTaskEventStream(
  taskId: string,
  handlers: TaskEventStreamHandlers,
): EventSource {
  const source = new EventSource(taskEventsUrl(taskId));
  for (const type of TASK_EVENT_TYPES) {
    source.addEventListener(type, (event) => handlers.onEvent(type, event));
  }
  source.onopen = () => handlers.onOpen();
  source.onerror = () => handlers.onError();
  return source;
}
