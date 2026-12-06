// @vitest-environment jsdom

import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import type { Artifact, Job, UploadRecord } from '../types';
import { LineageChain } from './LineageChain';

afterEach(cleanup);

describe('LineageChain', () => {
  it('follows artifact inputs without attaching unrelated uploads', () => {
    const uploads: UploadRecord[] = [
      {
        upload_id: 'upload-a',
        file_id: 'file-a',
        original_name: 'A.docx',
        format: 'docx',
        size_bytes: 10,
        status: 'validated',
      },
      {
        upload_id: 'upload-b',
        file_id: 'file-b',
        original_name: 'B.docx',
        format: 'docx',
        size_bytes: 10,
        status: 'validated',
      },
    ];
    const jobs: Job[] = [
      {
        job_id: 'job-edit',
        job_type: 'edit',
        goal: '编辑 A',
        status: 'succeeded',
        depends_on: [],
        dependency_state: 'ready',
        input_refs: [{ kind: 'upload', role: 'source_file', id: 'file-a' }],
        result_artifact_ids: ['artifact-edit'],
        tools: [],
        validations: [],
      },
      {
        job_id: 'job-convert',
        job_type: 'convert',
        goal: '转换为 PDF',
        status: 'succeeded',
        depends_on: ['job-edit'],
        dependency_state: 'ready',
        input_refs: [
          { kind: 'artifact', role: 'conversion_input', id: 'artifact-edit' },
        ],
        result_artifact_ids: ['artifact-final'],
        tools: [],
        validations: [],
      },
    ];
    const artifact: Artifact = {
      artifact_id: 'artifact-final',
      job_id: 'job-convert',
      label: 'A.pdf',
      format: 'pdf',
      size_bytes: 10,
      kind: 'result',
      state: 'published',
      sha256: 'hash',
    };

    render(
      <LineageChain
        artifact={artifact}
        job={jobs[1]}
        jobs={jobs}
        uploads={uploads}
      />,
    );

    expect(screen.getByText('A.docx')).toBeTruthy();
    expect(screen.queryByText('B.docx')).toBeNull();
  });
});
