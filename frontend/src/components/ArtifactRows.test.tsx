// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { Artifact } from '../types';
import { ArtifactRows } from './ArtifactRows';

const app = vi.hoisted(() => ({
  state: {
    rightOpen: true,
    selectedArtifactId: 'upload-preview',
    previewUploadId: 'upload-preview',
  },
  active: null,
  actions: {
    setUi: vi.fn(),
    toast: vi.fn(),
  },
}));

vi.mock('../store/useAppStore', () => ({
  useApp: () => app,
}));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe('ArtifactRows', () => {
  it('clears an original-file preview when opening a deliverable', () => {
    const artifact: Artifact = {
      artifact_id: 'artifact-1',
      job_id: 'job-1',
      label: 'report.pdf',
      format: 'pdf',
      size_bytes: 128,
      kind: 'result',
      state: 'published',
      sha256: 'abc',
    };

    render(<ArtifactRows artifacts={[artifact]} />);
    fireEvent.click(screen.getByTitle('预览 report.pdf'));

    expect(app.actions.setUi).toHaveBeenCalledWith(
      expect.objectContaining({
        rightOpen: true,
        selectedArtifactId: 'artifact-1',
        previewUploadId: null,
      }),
    );
  });

  it('humanizes parameterized warning codes in the row flag', () => {
    const artifact: Artifact = {
      artifact_id: 'artifact-2',
      job_id: 'job-1',
      label: 'scan.pdf',
      format: 'pdf',
      size_bytes: 128,
      kind: 'result',
      state: 'published',
      sha256: 'abc',
      warning: 'NO_TEXT_PAGE:2',
    };

    render(<ArtifactRows artifacts={[artifact]} />);

    expect(screen.getByTitle('页面中没有可提取的文本（第 2 页）')).toBeTruthy();
  });
});
