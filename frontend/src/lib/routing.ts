const TASK_PATH = /^\/tasks\/([0-9a-f-]{36})\/?$/i;

export function readTaskIdFromPath(pathname: string): string | null {
  const matched = TASK_PATH.exec(pathname);
  return matched ? matched[1] : null;
}

export function taskPath(id: string | null): string {
  return id && !id.startsWith('local-')
    ? `/tasks/${encodeURIComponent(id)}`
    : '/tasks';
}
