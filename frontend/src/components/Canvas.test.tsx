// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { Artifact, Job, UploadRecord } from '../types';
import { Canvas } from './Canvas';

const api = vi.hoisted(() => ({
  getPreview: vi.fn(),
  getPreviewPage: vi.fn(),
  getUploadPreview: vi.fn(),
  getUploadPreviewPage: vi.fn(),
}));

const selection = vi.hoisted(() => ({
  state: {
    rightOpen: true,
    selectedArtifactId: null as string | null,
    previewUploadId: 'upload-1' as string | null,
    previewPage: 1,
  },
  active: {
    id: 'task-1',
    uploads: [
      {
        upload_id: 'upload-1',
        file_id: 'file-1',
        original_name: 'source.png',
        format: 'png',
        size_bytes: 32,
        status: 'validated',
      },
    ] as UploadRecord[],
    artifacts: [] as Artifact[],
    jobs: [] as Job[],
  },
  actions: {
    setUi: vi.fn(),
    toast: vi.fn(),
  },
}));

vi.mock('../store/useAppStore', () => ({
  useApp: () => selection,
}));

vi.mock('../api/client', () => ({
  getPreview: api.getPreview,
  getPreviewPage: api.getPreviewPage,
  getUploadPreview: api.getUploadPreview,
  getUploadPreviewPage: api.getUploadPreviewPage,
  resultGroupDownloadUrl: (id: string) => `/result-groups/${id}`,
  taskArchiveUrl: (id: string) => `/tasks/${id}/archive`,
}));

beforeEach(() => {
  vi.clearAllMocks();
  selection.state.selectedArtifactId = null;
  selection.state.previewUploadId = 'upload-1';
  selection.active.uploads = [
    {
      upload_id: 'upload-1',
      file_id: 'file-1',
      original_name: 'source.png',
      format: 'png',
      size_bytes: 32,
      status: 'validated',
    },
  ];
  selection.active.artifacts = [];
  api.getUploadPreview.mockResolvedValue({
    artifact_id: 'upload-1',
    kind: 'image',
    content_sha256: 'hash',
    page_count: 1,
    pages: [],
    sheets: [],
    text_blocks: [],
    table: null,
    image: {
      thumbnail_url: '/preview.png',
      large_url: null,
      logical_width: 32,
      logical_height: 32,
    },
    warnings: [],
    conversion: null,
  });
});

afterEach(() => {
  cleanup();
});

describe('Canvas original previews', () => {
  it('renders an image without a published artifact', async () => {
    render(<Canvas />);

    const image = await waitFor(() => screen.getByRole('img'));
    expect(image.getAttribute('alt')).toBe('source.png');
  });
});

describe('Canvas table pagination', () => {
  it('uses the page size instead of the final page row count', async () => {
    const artifact: Artifact = {
      artifact_id: 'artifact-1',
      job_id: 'job-1',
      label: 'rows.xlsx',
      format: 'xlsx',
      size_bytes: 128,
      kind: 'result',
      state: 'published',
      sha256: 'hash',
    };
    selection.state.selectedArtifactId = artifact.artifact_id;
    selection.state.previewUploadId = null;
    selection.active.artifacts = [artifact];
    api.getPreview.mockResolvedValue({
      artifact_id: artifact.artifact_id,
      kind: 'table',
      content_sha256: 'hash',
      page_count: 3,
      pages: [],
      sheets: [],
      text_blocks: [],
      table: tablePage(1, 100),
      image: null,
      warnings: [],
      conversion: null,
    });
    api.getPreviewPage.mockImplementation(
      async (_artifactId: string, page: number) =>
        tablePage(page, page === 3 ? 1 : 100),
    );

    render(<Canvas />);

    await screen.findByText('1 / 3');
    fireEvent.click(screen.getByRole('button', { name: '下一页' }));
    await screen.findByText('2 / 3');
    fireEvent.click(screen.getByRole('button', { name: '下一页' }));

    await waitFor(() => {
      expect(screen.getByText('3 / 3')).toBeTruthy();
    });
  });
});

function tablePage(page: number, rowCount: number) {
  return {
    columns: [{ key: 'column_1', title: '值', type: 'text' }],
    rows: Array.from({ length: rowCount }, (_, index) => [`${page}-${index}`]),
    page,
    page_size: 100,
    total_rows: 201,
    next_cursor: page < 3 ? String(page + 1) : null,
    sheet_name: null,
    header_truncated: false,
  };
}
