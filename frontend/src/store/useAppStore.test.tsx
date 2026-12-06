// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { TaskDetailDto } from '../api/client';
import { AppProvider, useApp } from './useAppStore';

const api = vi.hoisted(() => ({
  listTasks: vi.fn(),
  getTask: vi.fn(),
}));

vi.mock('../api/client', () => ({
  ApiError: class ApiError extends Error {},
  answerClarification: vi.fn(),
  cancelClarification: vi.fn(),
  createTask: vi.fn(),
  createTurn: vi.fn(),
  deleteTask: vi.fn(),
  getTask: api.getTask,
  listTasks: api.listTasks,
  uploadFile: vi.fn(),
}));

vi.mock('../lib/sse/liveTaskStream', () => ({
  createTaskEventStream: vi.fn(() => ({ close: vi.fn() })),
}));

function detail(): TaskDetailDto {
  return {
    task_id: 'task-2',
    title: '任务二',
    status: 'succeeded',
    created_at: '2026-12-06T00:00:00Z',
    updated_at: '2026-12-06T00:01:00Z',
    current_turn_id: null,
    aggregate: {},
    turns: [],
    messages: [],
    jobs: [],
    uploaded_files: [],
    artifacts: [],
    result_groups: [],
    recent_events: [],
    pending_clarification: null,
    started_at: null,
    finished_at: null,
  };
}

function Probe() {
  const { state, actions } = useApp();
  return (
    <>
      <span data-testid="preview-upload">{state.previewUploadId ?? 'none'}</span>
      <button onClick={() => actions.setUi({ previewUploadId: 'upload-old' })}>
        设置原件预览
      </button>
      <button onClick={() => actions.selectSession('task-2')}>切换任务</button>
    </>
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  api.listTasks.mockResolvedValue({
    items: [],
    next_cursor: null,
    has_more: false,
  });
  api.getTask.mockResolvedValue(detail());
});

afterEach(cleanup);

describe('AppProvider task selection', () => {
  it('clears the previous original preview when selecting another task', async () => {
    render(
      <AppProvider>
        <Probe />
      </AppProvider>,
    );
    await waitFor(() => expect(api.listTasks).toHaveBeenCalled());

    fireEvent.click(screen.getByRole('button', { name: '设置原件预览' }));
    expect(screen.getByTestId('preview-upload').textContent).toBe('upload-old');

    fireEvent.click(screen.getByRole('button', { name: '切换任务' }));
    await waitFor(() => {
      expect(screen.getByTestId('preview-upload').textContent).toBe('none');
    });
  });
});
