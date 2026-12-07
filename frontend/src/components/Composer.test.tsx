// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { Composer } from './Composer';

const app = vi.hoisted(() => ({
  state: {
    streaming: false,
    draft: '',
    continuationBase: null as { kind: 'artifact'; id: string } | null,
  },
  active: {
    id: 'task-1',
    status: 'succeeded',
    messages: [
      {
        id: 'user-1',
        role: 'user',
        content: '第一轮',
        created_at: '2026-12-06T00:00:00Z',
      },
    ],
    uploads: [
      {
        upload_id: 'upload-1',
        file_id: 'file-1',
        original_name: 'orders.csv',
        format: 'csv',
        size_bytes: 2048,
        status: 'validated',
      },
    ],
    artifacts: [
      {
        artifact_id: 'latest',
        job_id: 'job-1',
        label: '订单汇总.pdf',
        format: 'pdf',
        size_bytes: 1024,
        kind: 'result',
        state: 'published',
        sha256: 'sha-latest',
      },
    ],
  },
  actions: {
    setUi: vi.fn(),
    setContinuationBase: vi.fn(),
    sendMessage: vi.fn(),
    stopGeneration: vi.fn(),
    uploadFiles: vi.fn(),
    removeUpload: vi.fn(),
    setUploadRole: vi.fn(),
  },
}));

vi.mock('../store/useAppStore', () => ({
  useApp: () => app,
}));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe('Composer continuation baseline', () => {
  it('shows the default artifact and lets the user switch to the original', async () => {
    render(<Composer />);

    expect(screen.getByRole('button', { name: /基于：订单汇总\.pdf/ })).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: /基于：订单汇总\.pdf/ }));
    const menu = screen.getByRole('button', { name: /原件：orders\.csv/ }).closest('div');
    expect(menu?.className).toContain('composer-base-menu');
    expect(screen.getAllByText('PDF').length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole('button', { name: /原件：orders\.csv/ }));

    await waitFor(() =>
      expect(app.actions.setContinuationBase).toHaveBeenCalledWith({
        kind: 'uploaded_file',
        id: 'file-1',
      }),
    );
  });
});
