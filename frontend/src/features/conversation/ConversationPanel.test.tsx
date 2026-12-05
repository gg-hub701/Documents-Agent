// @vitest-environment jsdom

import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import App from '../../App';
import { queryClient } from '../../app/queryClient';
import { useShellStore } from '../../app/shellStore';
import { usePreviewStore } from '../preview/previewStore';
import type {
  ExecutionEvent,
  Schemas,
  TaskDetail,
  TaskSummary,
  TemplateInspectionDetail,
} from '../../lib/api/types';

type TurnSummary = Schemas['TurnSummary'];
type JobSummary = Schemas['JobSummary'];
type MessageSummary = Schemas['MessageSummary'];
type UploadedFileSummary = Schemas['UploadedFileSummary'];

const taskId = '33333333-3333-3333-3333-333333333333';
const turnId = '44444444-4444-4444-4444-444444444444';
const messageId = '88888888-8888-8888-8888-888888888888';
const uploadId = '99999999-9999-9999-9999-999999999999';
const fileId = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa';
const secondTurnId = '66666666-6666-6666-6666-666666666666';
const readJobId = '55555555-5555-5555-5555-555555555555';
const exportJobId = '77777777-7777-7777-7777-777777777777';
const createdAt = '2026-11-28T08:00:00Z';
const timelineKey = ['task-events', taskId] as const;

function turnSummary(
  overrides: Partial<TurnSummary> = {},
): TurnSummary {
  return {
    turn_id: turnId,
    sequence: 1,
    instruction: '请读取这份 TXT 文件的全部内容',
    task_kinds: ['read'],
    status: 'running',
    created_at: createdAt,
    started_at: createdAt,
    finished_at: null,
    ...overrides,
  };
}

function job(
  overrides: Partial<JobSummary> = {},
): JobSummary {
  return {
    job_id: readJobId,
    job_type: 'read',
    goal: '读取文本内容',
    status: 'succeeded',
    depends_on: [],
    input_refs: [],
    target_format: null,
    dependency_state: 'ready',
    result_artifact_id: null,
    result_group_id: null,
    result_artifact_ids: [],
    warnings: [],
    blocked_reason: null,
    ...overrides,
  };
}

function message(
  overrides: Partial<MessageSummary> = {},
): MessageSummary {
  return {
    message_id: messageId,
    turn_id: turnId,
    role: 'assistant',
    content: '读取结果：季度目标已达成。[notes.txt line:1-1]',
    created_at: createdAt,
    ...overrides,
  };
}

function uploadedFile(
  overrides: Partial<UploadedFileSummary> = {},
): UploadedFileSummary {
  return {
    file_id: fileId,
    upload_id: uploadId,
    original_name: 'notes.txt',
    format: 'txt',
    size_bytes: 42,
    sha256: 'a'.repeat(64),
    ...overrides,
  };
}

function taskDetail(overrides: Partial<TaskDetail> = {}): TaskDetail {
  return {
    task_id: taskId,
    title: 'T23 对话测试',
    status: 'running',
    current_turn_id: turnId,
    aggregate: {},
    turns: [turnSummary()],
    messages: [],
    jobs: [
      job(),
      job({
        job_id: exportJobId,
        job_type: 'convert',
        goal: '导出为 PDF',
        status: 'waiting_dependency',
        dependency_state: 'waiting',
        depends_on: [readJobId],
        target_format: 'pdf',
      }),
    ],
    uploaded_files: [],
    artifacts: [],
    result_groups: [],
    recent_events: [],
    created_at: createdAt,
    updated_at: createdAt,
    started_at: createdAt,
    finished_at: null,
    ...overrides,
  };
}

function completedTaskDetail(overrides: Partial<TaskDetail> = {}): TaskDetail {
  return taskDetail({
    status: 'succeeded',
    turns: [
      turnSummary({
        status: 'succeeded',
        finished_at: createdAt,
      }),
    ],
    finished_at: createdAt,
    ...overrides,
  });
}

function taskSummary(): TaskSummary {
  return {
    task_id: taskId,
    title: 'T23 对话测试',
    status: 'running',
    created_at: createdAt,
    updated_at: createdAt,
  };
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function renderTask(
  detail: TaskDetail,
  inspection?: TemplateInspectionDetail,
) {
  const fetchMock = vi.fn(
    async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === `/api/v1/tasks/${taskId}`) {
        return jsonResponse(detail);
      }
      if (url.startsWith(`/api/v1/tasks/${taskId}/template-inspections/`)) {
        return inspection
          ? jsonResponse(inspection)
          : jsonResponse(
              { code: 'TEMPLATE_INSPECTION_NOT_FOUND' },
              404,
            );
      }
      return jsonResponse({
        items: [taskSummary()],
        next_cursor: null,
        has_more: false,
      });
    },
  );
  vi.stubGlobal('fetch', fetchMock);
  render(
    <MemoryRouter initialEntries={[`/tasks/${taskId}`]}>
      <App />
    </MemoryRouter>,
  );
  return fetchMock;
}

beforeEach(() => {
  queryClient.clear();
  useShellStore.setState({ activeView: 'conversation', taskFilter: 'all' });
  usePreviewStore.setState({
    view: 'result',
    selectedArtifactId: null,
    pageByArtifact: {},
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

describe('T23 conversation panel', () => {
  it('renders each turn as a user message and shows the minimal job timeline', async () => {
    renderTask(taskDetail());

    expect(
      await screen.findByText('请读取这份 TXT 文件的全部内容'),
    ).toBeTruthy();
    expect(screen.getAllByText('读取文本内容').length).toBeGreaterThan(0);
    expect(screen.getAllByText('导出为 PDF').length).toBeGreaterThan(0);
    expect(screen.getByText('1/2 已完成')).toBeTruthy();
    expect(screen.getByLabelText('步骤状态：已完成')).toBeTruthy();
    expect(screen.getByLabelText('步骤状态：等待前驱')).toBeTruthy();
    expect(screen.getByText('前驱完成后才会执行')).toBeTruthy();
  });

  it('keeps two modification rounds separately traceable', async () => {
    renderTask(
      taskDetail({
        status: 'partial_success',
        turns: [
          turnSummary({
            status: 'succeeded',
            finished_at: createdAt,
          }),
          turnSummary({
            turn_id: secondTurnId,
            sequence: 2,
            instruction: '继续把正文行距调整为 1.5 倍',
            task_kinds: ['edit'],
            status: 'warning',
            finished_at: createdAt,
          }),
        ],
      }),
    );

    expect(await screen.findByText('第 1 轮')).toBeTruthy();
    expect(screen.getByText('第 2 轮')).toBeTruthy();
    expect(
      screen.getByText('请读取这份 TXT 文件的全部内容'),
    ).toBeTruthy();
    expect(
      screen.getByText('继续把正文行距调整为 1.5 倍'),
    ).toBeTruthy();
    expect(
      within(screen.getByLabelText('第 1 轮')).getByText('已完成'),
    ).toBeTruthy();
    expect(
      within(screen.getByLabelText('第 2 轮')).getByText(
        '已完成（有警告）',
      ),
    ).toBeTruthy();
  });

  it('focuses the current working copy in the result panel', async () => {
    const artifactId = 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb';
    renderTask(
      completedTaskDetail({
        artifacts: [
          {
            artifact_id: artifactId,
            job_id: readJobId,
            kind: 'result',
            format: 'txt',
            sha256: 'a'.repeat(64),
            size_bytes: 42,
            state: 'published',
            published_at: createdAt,
          },
        ],
      }),
    );

    fireEvent.click(
      await screen.findByRole('button', { name: /查看结果/ }),
    );

    expect(usePreviewStore.getState().selectedArtifactId).toBe(
      artifactId,
    );
    expect(usePreviewStore.getState().view).toBe('result');
  });

  it('switches to a clean result view for group-only deliverables', async () => {
    const groupId = 'cccccccc-cccc-4ccc-8ccc-cccccccccccc';
    usePreviewStore.setState({
      view: 'original',
      selectedArtifactId: 'dddddddd-dddd-4ddd-8ddd-dddddddddddd',
    });
    renderTask(
      completedTaskDetail({
        artifacts: [],
        result_groups: [
          {
            result_group_id: groupId,
            job_id: readJobId,
            target_format: 'png',
            label: '页面图片',
            artifact_ids: [
              'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee',
            ],
            state: 'published',
          },
        ],
        jobs: [
          job({
            result_artifact_id: null,
            result_group_id: groupId,
            result_artifact_ids: [
              'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee',
            ],
          }),
        ],
      }),
    );

    fireEvent.click(
      await screen.findByRole('button', { name: /查看结果/ }),
    );

    expect(usePreviewStore.getState().selectedArtifactId).toBeNull();
    expect(usePreviewStore.getState().view).toBe('result');
  });

  it('renders the assistant read answer with source locators', async () => {
    renderTask(
      taskDetail({
        messages: [message()],
      }),
    );

    expect(
      await screen.findByText(
        '读取结果：季度目标已达成。[notes.txt line:1-1]',
      ),
    ).toBeTruthy();
  });

  it('renders进度消息 from cached SSE events for the current turn', async () => {
    const events: ExecutionEvent[] = [
      {
        seq: 1,
        task_id: taskId,
        turn_id: turnId,
        job_id: null,
        timestamp: '2026-11-28T08:00:01Z',
        type: 'plan.created',
        data: { job_count: 2 },
      },
      {
        seq: 2,
        task_id: taskId,
        turn_id: turnId,
        job_id: readJobId,
        timestamp: '2026-11-28T08:00:02Z',
        type: 'job.status',
        data: { status: 'analyzing', dependency_state: 'ready' },
      },
      {
        seq: 3,
        task_id: taskId,
        turn_id: turnId,
        job_id: exportJobId,
        timestamp: '2026-11-28T08:00:03Z',
        type: 'job.blocked',
        data: { blocked_reason: '缺少可转换的读取产物' },
      },
    ];
    queryClient.setQueryData(timelineKey, events);

    renderTask(taskDetail());

    expect(await screen.findByText('已生成执行计划，共 2 个步骤')).toBeTruthy();
    expect(screen.getByText('步骤「读取文本内容」正在读取')).toBeTruthy();
    expect(
      screen.getByText('步骤「导出为 PDF」被阻塞：缺少可转换的读取产物'),
    ).toBeTruthy();
  });

  it('renders task template diagnostics from the production conversation path', async () => {
    const inspectionId = '12121212-1212-1212-1212-121212121212';
    const inspection: TemplateInspectionDetail = {
      inspection_id: inspectionId,
      task_id: taskId,
      status: 'blocked',
      diagnostics: [
        {
          code: 'TEMPLATE_MARKER_UNCLOSED',
          severity: 'error',
          message: '模板控制块未闭合',
          locator: { part: 'body', paragraph_index: 2 },
          suggestion: '补齐闭合标记',
          blocks_generation: true,
        },
      ],
      required_fields: ['name'],
      mappings: [],
      data_sources: [],
    };
    queryClient.setQueryData<ExecutionEvent[]>(timelineKey, [
      {
        type: 'template.diagnosed',
        seq: 12,
        task_id: taskId,
        turn_id: turnId,
        job_id: null,
        timestamp: createdAt,
        data: {
          inspection_id: inspectionId,
          status: 'blocked',
        },
      },
    ]);
    const fetchMock = renderTask(taskDetail(), inspection);

    expect(await screen.findByText('TEMPLATE_MARKER_UNCLOSED')).toBeTruthy();
    expect(fetchMock).toHaveBeenCalledWith(
      `/api/v1/tasks/${taskId}/template-inspections/${inspectionId}`,
      expect.objectContaining({ credentials: 'same-origin' }),
    );
  });

  it('submits a follow-up instruction as a new turn with an idempotency key', async () => {
    const created = taskDetail({
      turns: [
        turnSummary(),
        turnSummary({
          turn_id: secondTurnId,
          sequence: 2,
          instruction: '再把结果导出为 PDF',
          task_kinds: ['convert'],
          status: 'queued',
        }),
      ],
    });
    const fetchMock = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (
          init?.method === 'POST' &&
          url === `/api/v1/tasks/${taskId}/turns`
        ) {
          return jsonResponse(created, 202);
        }
        if (url === `/api/v1/tasks/${taskId}`) {
          return jsonResponse(completedTaskDetail());
        }
        return jsonResponse({
          items: [taskSummary()],
          next_cursor: null,
          has_more: false,
        });
      },
    );
    vi.stubGlobal('fetch', fetchMock);

    render(
      <MemoryRouter initialEntries={[`/tasks/${taskId}`]}>
        <App />
      </MemoryRouter>,
    );

    const textarea = await screen.findByLabelText('继续输入指令');
    fireEvent.change(textarea, { target: { value: '再把结果导出为 PDF' } });
    fireEvent.click(screen.getByRole('button', { name: /发送指令/ }));

    expect(
      await screen.findByText('再把结果导出为 PDF'),
    ).toBeTruthy();

    const postCall = fetchMock.mock.calls.find(
      ([input, init]) =>
        init?.method === 'POST' && String(input) === `/api/v1/tasks/${taskId}/turns`,
    );
    expect(postCall).toBeTruthy();
    expect(postCall?.[1]?.headers).toMatchObject({
      'Idempotency-Key': expect.any(String),
    });
    expect(JSON.parse(String(postCall?.[1]?.body))).toEqual({
      instruction: '再把结果导出为 PDF',
      base_refs: [],
    });
    expect(
      (screen.getByLabelText('继续输入指令') as HTMLTextAreaElement).value,
    ).toBe('');
  });

  it('reuses the same idempotency key when the instruction submit is retried', async () => {
    let attempts = 0;
    const created = taskDetail();
    const fetchMock = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (
          init?.method === 'POST' &&
          url === `/api/v1/tasks/${taskId}/turns`
        ) {
          attempts += 1;
          if (attempts === 1) {
            return jsonResponse(
              {
                code: 'TOOL_FAILED',
                details: {},
                message: '轮次创建暂时失败',
                request_id: '99999999-9999-9999-9999-999999999999',
              },
              500,
            );
          }
          return jsonResponse(created, 202);
        }
        if (url === `/api/v1/tasks/${taskId}`) {
          return jsonResponse(completedTaskDetail());
        }
        return jsonResponse({
          items: [taskSummary()],
          next_cursor: null,
          has_more: false,
        });
      },
    );
    vi.stubGlobal('fetch', fetchMock);

    render(
      <MemoryRouter initialEntries={[`/tasks/${taskId}`]}>
        <App />
      </MemoryRouter>,
    );

    const textarea = await screen.findByLabelText('继续输入指令');
    fireEvent.change(textarea, { target: { value: '继续处理附件' } });
    fireEvent.click(screen.getByRole('button', { name: /发送指令/ }));

    expect(await screen.findByText('轮次创建暂时失败')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /发送指令/ }));

    await waitFor(() => {
      expect(screen.queryByText('轮次创建暂时失败')).toBeNull();
    });
    const postCalls = fetchMock.mock.calls.filter(
      ([input, init]) =>
        init?.method === 'POST' && String(input) === `/api/v1/tasks/${taskId}/turns`,
    );
    expect(postCalls).toHaveLength(2);
    const firstKey = (postCalls[0]?.[1]?.headers as Record<string, string>)[
      'Idempotency-Key'
    ];
    const secondKey = (postCalls[1]?.[1]?.headers as Record<string, string>)[
      'Idempotency-Key'
    ];
    expect(firstKey).toBe(secondKey);
  });

  it('keeps the instruction dock outside the scrolling message area', async () => {
    renderTask(taskDetail());

    const scroller = await screen.findByTestId('conversation-scroller');
    const dock = screen.getByLabelText('继续输入指令').closest(
      '.conversation__dock',
    );
    expect(dock).toBeTruthy();
    expect(scroller.contains(dock)).toBe(false);
    expect(dock?.parentElement?.classList.contains('conversation')).toBe(true);
  });

  it('refreshes job status when the task detail cache is patched by an event', async () => {
    renderTask(taskDetail());

    await screen.findAllByText('导出为 PDF');
    queryClient.setQueryData(
      ['task', taskId],
      taskDetail({
        jobs: [
          job(),
          job({
            job_id: exportJobId,
            job_type: 'convert',
            goal: '导出为 PDF',
            status: 'modifying',
            dependency_state: 'ready',
            depends_on: [readJobId],
            target_format: 'pdf',
          }),
        ],
      }),
    );

    await waitFor(() => {
      expect(screen.getByLabelText('步骤状态：正在修改')).toBeTruthy();
    });
  });

  it('blocks empty instructions and submits with Ctrl + Enter', async () => {
    const created = taskDetail({
      turns: [
        turnSummary(),
        turnSummary({
          turn_id: secondTurnId,
          sequence: 2,
          instruction: '补一份摘要',
          task_kinds: ['read'],
          status: 'queued',
        }),
      ],
    });
    const fetchMock = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (
          init?.method === 'POST' &&
          url === `/api/v1/tasks/${taskId}/turns`
        ) {
          return jsonResponse(created, 202);
        }
        if (url === `/api/v1/tasks/${taskId}`) {
          return jsonResponse(completedTaskDetail());
        }
        return jsonResponse({
          items: [taskSummary()],
          next_cursor: null,
          has_more: false,
        });
      },
    );
    vi.stubGlobal('fetch', fetchMock);

    render(
      <MemoryRouter initialEntries={[`/tasks/${taskId}`]}>
        <App />
      </MemoryRouter>,
    );

    const textarea = await screen.findByLabelText('继续输入指令');
    fireEvent.keyDown(textarea, { key: 'Enter', ctrlKey: true });
    expect(
      fetchMock.mock.calls.filter(([, init]) => init?.method === 'POST'),
    ).toHaveLength(0);

    fireEvent.change(textarea, { target: { value: '补一份摘要' } });
    fireEvent.keyDown(textarea, { key: 'Enter', ctrlKey: true });

    expect(await screen.findByText('补一份摘要')).toBeTruthy();
    expect(
      fetchMock.mock.calls.filter(
        ([input, init]) =>
          init?.method === 'POST' &&
          String(input) === `/api/v1/tasks/${taskId}/turns`,
      ),
    ).toHaveLength(1);
  });

  it('keeps follow-up submission disabled while the current turn is running', async () => {
    renderTask(taskDetail());

    const textarea = await screen.findByLabelText('继续输入指令');
    fireEvent.change(textarea, { target: { value: '补充下一步要求' } });

    const button = screen.getByRole('button', { name: /发送指令/ });
    expect((button as HTMLButtonElement).disabled).toBe(true);
    expect(
      screen.getByText('当前轮次完成后才可继续发送指令'),
    ).toBeTruthy();
  });

  it('keeps the baseline composer disabled while the current turn is running', async () => {
    renderTask(
      taskDetail({
        uploaded_files: [uploadedFile()],
      }),
    );

    const textarea = await screen.findByLabelText('修改指令');
    fireEvent.change(textarea, { target: { value: '调整 README' } });
    fireEvent.click(screen.getByRole('checkbox', { name: /notes.txt/ }));

    const button = screen.getByRole('button', { name: '提交修改' });
    expect((button as HTMLButtonElement).disabled).toBe(true);
    expect(
      screen.getByText('当前轮次完成后才可继续发送指令'),
    ).toBeTruthy();
  });

  it('allows a read-only follow-up without selecting a baseline', async () => {
    const created = completedTaskDetail({
      turns: [
        turnSummary({ status: 'succeeded', finished_at: createdAt }),
        turnSummary({
          turn_id: secondTurnId,
          sequence: 2,
          instruction: '总结这份文件的三个要点',
          task_kinds: ['read'],
          status: 'queued',
        }),
      ],
    });
    const fetchMock = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (
          init?.method === 'POST' &&
          url === `/api/v1/tasks/${taskId}/turns`
        ) {
          return jsonResponse(created, 202);
        }
        if (url === `/api/v1/tasks/${taskId}`) {
          return jsonResponse(
            completedTaskDetail({ uploaded_files: [uploadedFile()] }),
          );
        }
        return jsonResponse({
          items: [taskSummary()],
          next_cursor: null,
          has_more: false,
        });
      },
    );
    vi.stubGlobal('fetch', fetchMock);

    render(
      <MemoryRouter initialEntries={[`/tasks/${taskId}`]}>
        <App />
      </MemoryRouter>,
    );

    fireEvent.click(await screen.findByRole('radio', { name: '读取/分析' }));
    const textarea = await screen.findByLabelText('继续输入指令');
    fireEvent.change(textarea, {
      target: { value: '总结这份文件的三个要点' },
    });
    fireEvent.click(screen.getByRole('button', { name: /发送指令/ }));

    await waitFor(() => {
      expect(
        fetchMock.mock.calls.filter(
          ([input, init]) =>
            init?.method === 'POST' &&
            String(input) === `/api/v1/tasks/${taskId}/turns`,
        ),
      ).toHaveLength(1);
    });
    const postCall = fetchMock.mock.calls.find(
      ([input, init]) =>
        init?.method === 'POST' &&
        String(input) === `/api/v1/tasks/${taskId}/turns`,
    );
    expect(JSON.parse(String(postCall?.[1]?.body))).toEqual({
      instruction: '总结这份文件的三个要点',
      base_refs: [],
    });
  });
});
