import { describe, expect, it } from 'vitest';

import { readTaskIdFromPath, taskPath } from './routing';

const TASK_ID = '4d7f0c4c-39ca-47da-8c49-f17d5a0f6618';

describe('task routing', () => {
  it('reads task ids from real task paths', () => {
    expect(readTaskIdFromPath(`/tasks/${TASK_ID}`)).toBe(TASK_ID);
    expect(readTaskIdFromPath(`/tasks/${TASK_ID}/`)).toBe(TASK_ID);
    expect(readTaskIdFromPath('/tasks')).toBeNull();
  });

  it('writes real tasks as paths and local drafts as the task root', () => {
    expect(taskPath(TASK_ID)).toBe(`/tasks/${TASK_ID}`);
    expect(taskPath('local-1')).toBe('/tasks');
    expect(taskPath(null)).toBe('/tasks');
  });
});
