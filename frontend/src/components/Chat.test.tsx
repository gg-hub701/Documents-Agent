// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { Message } from '../types';
import { Chat } from './Chat';

const app = vi.hoisted(() => ({
  state: {
    streaming: false,
    draft: '',
  },
  active: {
    id: 'task-1',
    status: 'failed',
    messages: [] as Message[],
    uploads: [],
  },
  actions: {
    regenerate: vi.fn(),
    setUi: vi.fn(),
    toast: vi.fn(),
    stopGeneration: vi.fn(),
    sendMessage: vi.fn(),
    uploadFiles: vi.fn(),
    removeUpload: vi.fn(),
    setUploadRole: vi.fn(),
  },
}));

vi.mock('../store/useAppStore', () => ({
  useApp: () => app,
}));

vi.mock('./Composer', () => ({
  Composer: () => null,
}));

Object.defineProperty(HTMLElement.prototype, 'scrollTo', {
  configurable: true,
  value: vi.fn(),
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe('Chat failure actions', () => {
  it('offers retry when a failed turn has no answer or artifacts', () => {
    app.active.messages = [
      {
        id: 'assistant-1',
        role: 'assistant',
        content: '',
        created_at: '2026-12-06T00:00:00Z',
        jobs: [
          {
            job_id: 'job-1',
            job_type: 'convert',
            goal: '转换为 PDF',
            status: 'failed',
            depends_on: [],
            dependency_state: 'ready',
            tools: [],
            validations: [],
          },
        ],
      },
    ];

    render(<Chat />);
    fireEvent.click(screen.getByRole('button', { name: '重新生成' }));

    expect(app.actions.regenerate).toHaveBeenCalledTimes(1);
  });
});
