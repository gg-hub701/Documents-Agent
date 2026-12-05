// @vitest-environment jsdom

import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import App from '../../App';
import { queryClient } from '../../app/queryClient';
import { useShellStore } from '../../app/shellStore';
import type { TaskDetail, TaskSummary } from '../../lib/api/types';

const createdAt = '2026-11-28T08:00:00Z';

const activeTask: TaskSummary = {
  task_id: '11111111-1111-1111-1111-111111111111',
  title: '进行中的合同任务',
  status: 'running',
  created_at: createdAt,
  updated_at: '2026-11-28T08:05:00Z',
};

const finishedTask: TaskSummary = {
  task_id: '22222222-2222-2222-2222-222222222222',
  title: '已完成的数据整理',
  status: 'succeeded',
  created_at: createdAt,
  updated_at: '2026-11-28T08:06:00Z',
};

function taskDetail(
  overrides: Partial<TaskDetail> = {},
): TaskDetail {
  return {
    task_id: '33333333-3333-3333-3333-333333333333',
    title: '新建测试任务',
    status: 'queued',
    current_turn_id: '44444444-4444-4444-4444-444444444444',
    aggregate: {},
    turns: [],
    jobs: [],
    uploaded_files: [],
    artifacts: [],
    result_groups: [],
    recent_events: [],
    created_at: createdAt,
    updated_at: createdAt,
    started_at: null,
    finished_at: null,
    ...overrides,
  } as TaskDetail;
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function renderApp(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <App />
    </MemoryRouter>,
  );
}

function triggerFile(file: File) {
  const input = Array.from(
    document.querySelectorAll<HTMLInputElement>(
      'input[type="file"][multiple][hidden]',
    ),
  ).at(-1);
  if (!input) throw new Error('file input not found');
  Object.defineProperty(input, 'files', {
    configurable: true,
    value: [file],
  });
  input.dispatchEvent(new Event('change', { bubbles: true }));
}

beforeEach(() => {
  queryClient.clear();
  useShellStore.setState({
    activeView: 'conversation',
    taskFilter: 'all',
  });
  Object.defineProperty(window, 'matchMedia', {
    configurable: true,
    value: vi.fn().mockImplementation((query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })),
  });
});

afterEach(() => {
  cleanup();
  queryClient.clear();
  vi.unstubAllGlobals();
});

describe('T14 task workspace', () => {
  it('lists tasks and filters finished tasks out of the active view', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        jsonResponse({
          items: [activeTask, finishedTask],
          next_cursor: null,
          has_more: false,
        }),
      ),
    );

    renderApp('/tasks');

    expect(await screen.findByText(activeTask.title)).toBeTruthy();
    expect(screen.getByText(finishedTask.title)).toBeTruthy();
    // 左侧任务列表不再展示任务状态
    expect(screen.queryByText('正在处理')).toBeNull();
    expect(screen.queryByText('已完成')).toBeNull();

    fireEvent.click(screen.getByRole('radio', { name: '已结束' }));

    await waitFor(() => {
      expect(screen.queryByText(activeTask.title)).toBeNull();
    });
    expect(screen.getByText(finishedTask.title)).toBeTruthy();
  });

  it('keeps the selected task in sync with the URL', async () => {
    const detail = taskDetail({
      task_id: activeTask.task_id,
      title: activeTask.title,
      status: activeTask.status,
    });
    const fetchMock = vi.fn(
      async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === `/api/v1/tasks/${activeTask.task_id}`) {
          return jsonResponse(detail);
        }
        return jsonResponse({
          items: [activeTask, finishedTask],
          next_cursor: null,
          has_more: false,
        });
      },
    );
    vi.stubGlobal('fetch', fetchMock);

    renderApp(`/tasks/${activeTask.task_id}`);

    expect(
      await screen.findByRole('heading', { name: activeTask.title }),
    ).toBeTruthy();
    const selectedLink = await screen.findByRole('link', {
      name: new RegExp(activeTask.title),
    });
    expect(selectedLink.getAttribute('aria-current')).toBe('page');
  });

  it('creates a task and navigates to its detail route', async () => {
    const created = taskDetail({ title: '合同审阅测试' });
    const fetchMock = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (init?.method === 'POST' && url === '/api/v1/tasks') {
          return jsonResponse(created, 202);
        }
        if (url === `/api/v1/tasks/${created.task_id}`) {
          return jsonResponse(created);
        }
        return jsonResponse({
          items: [],
          next_cursor: null,
          has_more: false,
        });
      },
    );
    vi.stubGlobal('fetch', fetchMock);

    renderApp('/tasks');

    fireEvent.click(
      await screen.findByRole('radio', { name: '已结束' }),
    );
    expect(useShellStore.getState().taskFilter).toBe('finished');
    fireEvent.click(
      await screen.findByRole('button', { name: '新建任务' }),
    );
    fireEvent.change(screen.getByLabelText('任务指令'), {
      target: { value: '请审阅这份合同' },
    });
    fireEvent.click(screen.getByRole('button', { name: '创建任务' }));

    expect(
      await screen.findByRole('heading', { name: created.title }),
    ).toBeTruthy();
    expect(useShellStore.getState().taskFilter).toBe('all');

    const postCall = fetchMock.mock.calls.find(
      ([, init]) => init?.method === 'POST',
    );
    expect(postCall).toBeTruthy();
    expect(postCall?.[1]?.headers).toMatchObject({
      'Idempotency-Key': expect.any(String),
    });
    expect(JSON.parse(String(postCall?.[1]?.body))).toEqual({
      instruction: '请审阅这份合同',
      upload_ids: [],
    });
  });

  it('reuses the same idempotency key when retrying an unchanged create request', async () => {
    const created = taskDetail({ title: '重试创建任务' });
    let createAttempts = 0;
    const fetchMock = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (init?.method === 'POST' && url === '/api/v1/tasks') {
          createAttempts += 1;
          if (createAttempts === 1) {
            return jsonResponse(
              {
                code: 'TOOL_FAILED',
                details: {},
                message: '任务创建暂时失败',
                request_id: '99999999-9999-9999-9999-999999999999',
              },
              500,
            );
          }
          return jsonResponse(created, 202);
        }
        if (url === `/api/v1/tasks/${created.task_id}`) {
          return jsonResponse(created);
        }
        return jsonResponse({
          items: [],
          next_cursor: null,
          has_more: false,
        });
      },
    );
    vi.stubGlobal('fetch', fetchMock);

    renderApp('/tasks');

    fireEvent.click(
      await screen.findByRole('button', { name: '新建任务' }),
    );
    fireEvent.change(screen.getByLabelText('任务指令'), {
      target: { value: '请重试创建' },
    });
    fireEvent.click(screen.getByRole('button', { name: '创建任务' }));

    expect(await screen.findByText('任务创建暂时失败')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '创建任务' }));

    expect(
      await screen.findByRole('heading', { name: created.title }),
    ).toBeTruthy();
    const postCalls = fetchMock.mock.calls.filter(
      ([, init]) => init?.method === 'POST',
    );
    expect(postCalls).toHaveLength(2);
    const firstHeaders = postCalls[0]?.[1]?.headers as Record<string, string>;
    const secondHeaders = postCalls[1]?.[1]?.headers as Record<string, string>;
    expect(firstHeaders['Idempotency-Key']).toBe(
      secondHeaders['Idempotency-Key'],
    );
  });

  it('includes validated upload ids when creating a task', async () => {
    const uploadId = '55555555-5555-5555-5555-555555555555';
    const created = taskDetail({ title: '上传后创建任务' });
    const fetchMock = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (init?.method === 'POST' && url === '/api/v1/uploads') {
          return jsonResponse({
            upload_id: uploadId,
            original_name: 'source.txt',
            format: 'txt',
            size_bytes: 5,
            sha256: 'abc',
            status: 'validated',
            preflight: {
              template_candidate: false,
              warnings: [],
            },
            expires_at: null,
          });
        }
        if (init?.method === 'POST' && url === '/api/v1/tasks') {
          return jsonResponse(created, 202);
        }
        if (url === `/api/v1/tasks/${created.task_id}`) {
          return jsonResponse(created);
        }
        return jsonResponse({
          items: [],
          next_cursor: null,
          has_more: false,
        });
      },
    );
    vi.stubGlobal('fetch', fetchMock);

    renderApp('/tasks');
    triggerFile(
      new File(['hello'], 'source.txt', { type: 'text/plain' }),
    );

    expect(await screen.findByText('source.txt')).toBeTruthy();
    expect(await screen.findByText('预检通过')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '新建任务' }));
    fireEvent.change(screen.getByLabelText('任务指令'), {
      target: { value: '读取上传文件' },
    });
    fireEvent.click(screen.getByRole('button', { name: '创建任务' }));

    expect(
      await screen.findByRole('heading', { name: created.title }),
    ).toBeTruthy();
    const postCall = fetchMock.mock.calls.find(
      ([input, init]) =>
        init?.method === 'POST' && String(input) === '/api/v1/tasks',
    );
    expect(JSON.parse(String(postCall?.[1]?.body))).toEqual({
      instruction: '读取上传文件',
      upload_ids: [uploadId],
    });
  });
});
