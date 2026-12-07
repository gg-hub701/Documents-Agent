// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { TaskDetailDto } from '../api/client';
import { AppProvider, useApp } from './useAppStore';

const api = vi.hoisted(() => ({
  listTasks: vi.fn(),
  getTask: vi.fn(),
  createTurn: vi.fn(),
}));

vi.mock('../api/client', () => ({
  ApiError: class ApiError extends Error {},
  answerClarification: vi.fn(),
  cancelClarification: vi.fn(),
  createTask: vi.fn(),
  createTurn: api.createTurn,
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

function continuationDetail(): TaskDetailDto {
  return {
    ...detail(),
    artifacts: [
      {
        artifact_id: 'old',
        job_id: 'job-0',
        kind: 'result',
        format: 'xlsx',
        sha256: 'sha-old',
        size_bytes: 150,
        state: 'published',
        published_at: '2026-12-06T00:01:30Z',
      },
      {
        artifact_id: 'staged',
        job_id: 'job-1',
        kind: 'result',
        format: 'xlsx',
        sha256: 'sha-staged',
        size_bytes: 100,
        state: 'staged',
        published_at: null,
      },
      {
        artifact_id: 'latest',
        job_id: 'job-1',
        kind: 'result',
        format: 'xlsx',
        sha256: 'sha-latest',
        size_bytes: 200,
        state: 'published',
        published_at: '2026-12-06T00:02:00Z',
      },
    ],
    uploaded_files: [
      {
        file_id: 'file-1',
        upload_id: 'upload-1',
        original_name: 'orders.csv',
        format: 'csv',
        size_bytes: 2048,
        sha256: 'sha-file',
        candidate_roles: [
          { role: 'data_source', confidence: 0.9, evidence: ['csv'] },
        ],
        selected_role: 'data_source',
      },
    ],
    messages: [
      {
        message_id: 'message-1',
        turn_id: 'turn-1',
        role: 'user',
        content: '第一轮',
        created_at: '2026-12-06T00:00:00Z',
      },
    ],
    turns: [
      {
        turn_id: 'turn-1',
        sequence: 1,
        instruction: '第一轮',
        task_kinds: [],
        status: 'succeeded',
        created_at: '2026-12-06T00:00:00Z',
        started_at: null,
        finished_at: '2026-12-06T00:01:00Z',
      },
    ],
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
      <button onClick={() => actions.setUi({ draft: '继续处理' })}>设置指令</button>
      <button onClick={() => void actions.sendMessage('继续处理')}>发送后续</button>
      <button onClick={() => actions.setUi({ streaming: false })}>结束执行</button>
      <button onClick={() => actions.setUi({ selectedArtifactId: 'old' })}>选择旧产物</button>
      <button
        onClick={() =>
          actions.setContinuationBase({ kind: 'uploaded_file', id: 'file-1' })
        }
      >
        使用原件
      </button>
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

describe('AppProvider continuation baseline', () => {
  it('sends the latest published artifact by default', async () => {
    api.getTask.mockResolvedValue(continuationDetail());
    api.createTurn.mockResolvedValue(continuationDetail());
    render(
      <AppProvider>
        <Probe />
      </AppProvider>,
    );

    fireEvent.click(screen.getByRole('button', { name: '切换任务' }));
    await waitFor(() => expect(api.getTask).toHaveBeenCalledWith('task-2'));
    fireEvent.click(screen.getByRole('button', { name: '发送后续' }));

    await waitFor(() => expect(api.createTurn).toHaveBeenCalledTimes(1));
    expect(api.createTurn).toHaveBeenCalledWith(
      'task-2',
      '继续处理',
      [{ kind: 'artifact', id: 'latest' }],
    );
  });

  it('honors an explicit original-file selection', async () => {
    api.getTask.mockResolvedValue(continuationDetail());
    api.createTurn.mockResolvedValue(continuationDetail());
    render(
      <AppProvider>
        <Probe />
      </AppProvider>,
    );

    fireEvent.click(screen.getByRole('button', { name: '切换任务' }));
    await waitFor(() => expect(api.getTask).toHaveBeenCalledWith('task-2'));
    fireEvent.click(screen.getByRole('button', { name: '使用原件' }));
    fireEvent.click(screen.getByRole('button', { name: '发送后续' }));

    await waitFor(() => expect(api.createTurn).toHaveBeenCalledTimes(1));
    expect(api.createTurn).toHaveBeenCalledWith(
      'task-2',
      '继续处理',
      [{ kind: 'uploaded_file', id: 'file-1' }],
    );

    fireEvent.click(screen.getByRole('button', { name: '结束执行' }));
    fireEvent.click(screen.getByRole('button', { name: '发送后续' }));
    await waitFor(() => expect(api.createTurn).toHaveBeenCalledTimes(2));
    expect(api.createTurn).toHaveBeenLastCalledWith(
      'task-2',
      '继续处理',
      [{ kind: 'artifact', id: 'latest' }],
    );
  });

  it('returns to the latest artifact after a selected artifact is processed', async () => {
    api.getTask.mockResolvedValue(continuationDetail());
    api.createTurn.mockResolvedValue(continuationDetail());
    render(
      <AppProvider>
        <Probe />
      </AppProvider>,
    );

    fireEvent.click(screen.getByRole('button', { name: '切换任务' }));
    await waitFor(() => expect(api.getTask).toHaveBeenCalledWith('task-2'));
    fireEvent.click(screen.getByRole('button', { name: '选择旧产物' }));
    fireEvent.click(screen.getByRole('button', { name: '发送后续' }));

    await waitFor(() => expect(api.createTurn).toHaveBeenCalledTimes(1));
    expect(api.createTurn).toHaveBeenCalledWith(
      'task-2',
      '继续处理',
      [{ kind: 'artifact', id: 'old' }],
    );

    fireEvent.click(screen.getByRole('button', { name: '结束执行' }));
    fireEvent.click(screen.getByRole('button', { name: '发送后续' }));
    await waitFor(() => expect(api.createTurn).toHaveBeenCalledTimes(2));
    expect(api.createTurn).toHaveBeenLastCalledWith(
      'task-2',
      '继续处理',
      [{ kind: 'artifact', id: 'latest' }],
    );
  });
});
